"""Two-level dangerous-command check: ALWAYS BLOCK versus WARN, with safe cases passing.

``hyodo safe`` maps the two levels onto the existing severities, so the exit
contract does not change:

* ALWAYS BLOCK -> ``high``   (``hyodo safe --strict`` exits 1)
* WARN         -> ``medium`` (shown, adds to the score, never fails ``--strict`` by itself)
* safe         -> no finding

The invariant: the two-level check may only ADD coverage. Everything the
pre-two-level patterns (``_OLD_PATTERNS`` below, copied from commit ef37f958)
matched was ``high`` and must stay ``high``. WARN and "safe" exist only for
forms those patterns never matched: short ``-f``, ``+refspec``, ``$HOME``,
quoted targets, ``--no-preserve-root``. ``test_nothing_blocked_before_is_weaker_now``
checks the invariant against that copy.

The scanner reads text. It cannot see which branch is the repository's default
branch, so the block level names ``main``, ``master`` and ``trunk`` explicitly.
"""

from __future__ import annotations

import ast
import pathlib
import random
import re
import subprocess
import sys
import textwrap

import pytest
import typer.testing

from hyodo.cli.main import app
from hyodo.safety import DANGEROUS_COMMAND_PATTERNS, scan_text

runner = typer.testing.CliRunner()


def _danger(text: str) -> list:
    return [f for f in scan_text(text) if f.category == "dangerous_command"]


def _level(text: str, label: str) -> str | None:
    """Return ``block`` / ``warn`` for *label* in *text*, or ``None`` when it passes."""
    hits = [f for f in _danger(text) if f.label == label]
    if not hits:
        return None
    severities = {f.severity for f in hits}
    assert len(hits) == 1, f"one finding per label expected, got {hits}"
    assert severities <= {"high", "medium"}
    return "block" if severities == {"high"} else "warn"


# --------------------------------------------------------------------------- #
# rm: wiping a home folder blocks; build-artifact cleanup passes
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf /",
        "rm -rf /*",
        "sudo rm -rf /",
        "rm -rf --no-preserve-root /",
        "rm -rf ~",
        "rm -rf ~/",
        "rm -rf ~/*",
        "rm -rf ~/.*",
        "rm -rf $HOME",
        'rm -rf "$HOME"',
        "rm -rf ${HOME}/",
        "rm -rf $HOME/*",
        "rm -rf /Users/alice",
        "rm -rf /Users/alice/",
        "rm -rf /Users/alice/*",
        "rm -rf /home/alice",
        "rm -rf /home",
        "rm -rf /Users",
        "rm -rf /root",
        "rm -rf /etc",
        "rm -rf /usr/*",
        "rm -rf ~/..",
        "rm -rf /Users/alice/..",
        "rm -fr ~",
        "rm --force ~",
        "rm -rf ~bob",
    ],
)
def test_rm_of_root_or_a_home_folder_always_blocks(command: str) -> None:
    assert _level(command, "rm_rf_root") == "block", command


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf /Users/alice/node_modules",
        "rm -rf /Users/alice/project/dist",
        "rm -rf /Users/alice/project/build/",
        "rm -rf ~/project/node_modules",
        "rm -rf /tmp/app/__pycache__",
        "rm -rf /srv/app/.pytest_cache",
        "rm -rf ~/work/pkg/.turbo",
        "rm -rf /work/coverage",
        "rm -rf /work/pkg.egg-info",
    ],
)
def test_rm_of_an_absolute_build_artifact_stays_blocked(command: str) -> None:
    # Blocked before the two-level check, so it stays blocked (floor), whatever the target.
    assert _level(command, "rm_rf_root") == "block", command


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf $HOME/project/.next",
        "rm -rf $HOME/project/node_modules",
        'rm -rf "$HOME/project/dist"',
        "rm -rf ${HOME}/work/coverage",
    ],
)
def test_rm_of_a_build_artifact_under_home_variable_passes(command: str) -> None:
    # The old pattern never matched a $HOME target, so this form is new coverage and may pass.
    assert _level(command, "rm_rf_root") is None, command


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf /tmp/scratch",
        "rm -rf /tmp/*",
        "rm -rf ~/projects/old-thing",
        "rm -rf /Users/alice/Documents",
        "rm -rf /home/user/project",
        "rm -ffff /tmp/example",
        "rm /tmp/scratch",
        "rm -rf /Users/alice/project/../other",
        "rm -rf /Users/alice/project/dist/../src",
    ],
)
def test_rm_of_any_other_absolute_or_home_path_stays_blocked(command: str) -> None:
    assert _level(command, "rm_rf_root") == "block", command


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf $HOME/notes",
        'rm -rf "$HOME/notes"',
        "rm -rf --no-preserve-root /tmp/scratch",
        "rm -rf ${HOME}/old/thing",
    ],
)
def test_rm_forms_the_old_pattern_never_saw_warn_when_not_a_home_or_root(command: str) -> None:
    assert _level(command, "rm_rf_root") == "warn", command


@pytest.mark.parametrize("command", ["rm -rf ./build", "rm -rf build", "rm -rf .", "rm -rf "])
def test_relative_rm_is_still_not_flagged(command: str) -> None:
    assert _level(command, "rm_rf_root") is None, command


def test_a_later_block_line_wins_over_an_earlier_warn_line() -> None:
    text = "rm -rf $HOME/notes\necho ok\nrm -rf ~\n"
    hits = [f for f in _danger(text) if f.label == "rm_rf_root"]
    assert len(hits) == 1
    assert hits[0].severity == "high"
    assert hits[0].line == 3


def test_a_build_artifact_line_does_not_hide_a_later_block_line() -> None:
    text = "rm -rf $HOME/x/node_modules\nrm -rf $HOME\n"
    hits = [f for f in _danger(text) if f.label == "rm_rf_root"]
    assert [(f.severity, f.line) for f in hits] == [("high", 2)]


def test_the_floor_blocks_a_line_the_classifier_would_only_warn_about() -> None:
    text = "rm -rf $HOME/notes\nrm -rf /x/node_modules\n"
    hits = [f for f in _danger(text) if f.label == "rm_rf_root"]
    assert [(f.severity, f.line) for f in hits] == [("high", 2)]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('os.system("rm -rf /")', "block"),
        ("os.system('rm -rf ~')", "block"),
        ("`rm -rf $HOME`", "block"),
        ("(rm -rf ~/)", "block"),
        ('run("rm -rf /Users/alice")', "block"),
        ("rm -rf '/'; echo done", "block"),
        ("rm -rf / && echo done", "block"),
        ('run("rm -rf /tmp/scratch")', "block"),
        ('run("rm -rf /work/app/node_modules")', "block"),
        ("(rm -rf ~/proj/dist)", "block"),
        ('run("rm -rf $HOME/proj/dist")', None),
        ('run("rm -rf $HOME/notes")', "warn"),
    ],
)
def test_rm_inside_source_text_reads_only_the_path(text: str, expected: str | None) -> None:
    assert _level(text, "rm_rf_root") == expected, text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('os.system("git push -f origin main")', "block"),
        ("`git push --force origin master`", "block"),
        ("(git push --force-with-lease origin main)", "block"),
        ('sh("git push --force origin feature/login")', "block"),
        ('sh("git push --force-with-lease origin feature/login")', "block"),
        ('sh("git push -f origin feature/login")', "warn"),
        ("git push origin feature && git push -f origin main", "block"),
    ],
)
def test_git_push_inside_source_text_reads_only_the_command(
    text: str, expected: str | None
) -> None:
    assert _level(text, "git_push_force") == expected, text


# --------------------------------------------------------------------------- #
# git push --force
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "command",
    [
        "git push --force origin main",
        "git push origin main --force",
        "git push -f origin main",  # the short form
        "git push origin main -f",
        "git push -fu origin main",
        "git push -uf origin master",
        "git push origin +main",  # leading + forces one refspec
        "git push origin +HEAD:main",
        "git push -f origin HEAD:main",
        "git push --force origin refs/heads/main",
        "git push --force origin feature:main",
        "git push --force-with-lease origin main",  # a lease is not a licence on the default branch
        "git push --force-with-lease=main:abc123 origin main",
        "git push --force --all",
        "git push -f --mirror",
        "git push --force origin trunk",
        "git push --force origin main:main",
    ],
)
def test_force_push_to_the_default_branch_always_blocks(command: str) -> None:
    assert _level(command, "git_push_force") == "block", command


@pytest.mark.parametrize(
    "command",
    [
        "git push --force-with-lease origin feature/login",  # old pattern matched --force*
        "git push --force-with-lease=feature/login:abc123 origin feature/login",
        "git push --force-with-lease --force-if-includes origin feature/login",
        "git push --force-with-lease",
        "git push --force-if-includes origin feature/login",
        "git push --force origin feature/login",
        "git push --force",
        "git push --force --force-with-lease origin feature/login",
        "git push origin feature/login --force",
    ],
)
def test_a_long_force_flag_stays_blocked_on_any_branch(command: str) -> None:
    assert _level(command, "git_push_force") == "block", command


@pytest.mark.parametrize(
    "command",
    [
        "git push origin main",
        "git push -u origin feature/login",
        "git push origin feature/login --follow-tags",
        "git push",
        "git push origin maintenance",
        "git push origin feature/main-menu",
    ],
)
def test_plain_pushes_pass(command: str) -> None:
    assert _level(command, "git_push_force") is None, command


@pytest.mark.parametrize(
    "command",
    [
        "git push -f origin feature/login",  # the short form was never matched before
        "git push origin feature/login -f",
        "git push origin +feature/login",
        "git push -f",
        "git push -f origin",
    ],
)
def test_short_or_plus_force_push_to_a_feature_branch_warns(command: str) -> None:
    assert _level(command, "git_push_force") == "warn", command


def test_a_chained_command_is_not_read_as_a_push_argument() -> None:
    # The old pattern read the rest of the line, so a later --force still counted: block.
    assert _level("git push origin feature && echo --force main", "git_push_force") == "block"
    # No force flag anywhere in the push: nothing to block.
    assert _level("git push origin feature; rm -f main", "git_push_force") is None


# --------------------------------------------------------------------------- #
# Table truncation
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "sql",
    [
        "TRUNCATE TABLE users;",
        "truncate table users;",
        "TRUNCATE users;",
        "TRUNCATE users CASCADE;",
        "TRUNCATE TABLE ONLY public.users RESTART IDENTITY;",
        "mysql -e 'TRUNCATE TABLE sessions'",
        "TRUNCATE public.audit_log",
    ],
)
def test_table_truncation_always_blocks(sql: str) -> None:
    assert _level(sql, "truncate_table") == "block", sql


@pytest.mark.parametrize(
    "text",
    [
        "truncate the output to 40 characters",
        "TRUNCATE the output to 40 characters",
        "file.truncate(0)",
        "MAX_TRUNCATE = 40",
        "TRUNCATE_LIMIT 10",
        "# output truncated",
        "truncate -s 0 app.log",
    ],
)
def test_other_uses_of_the_word_truncate_pass(text: str) -> None:
    assert _level(text, "truncate_table") is None, text


# --------------------------------------------------------------------------- #
# Fixed levels for the other labels
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("label", "text", "expected"),
    [
        ("drop_database", "DROP DATABASE production;", "block"),
        ("drop_table", "DROP TABLE users;", "block"),
        ("git_reset_hard", "git reset --hard HEAD~1", "block"),
        ("chmod_777", "chmod -R 777 /srv/app", "block"),
    ],
)
def test_fixed_levels_for_the_other_labels(label: str, text: str, expected: str) -> None:
    assert _level(text, label) == expected


def test_every_dangerous_label_has_a_level() -> None:
    """A label added to the registry must say which level it is, never default silently."""
    from hyodo.safety import DANGEROUS_COMMAND_LEVELS

    labels = {label for label, _ in DANGEROUS_COMMAND_PATTERNS}
    assert labels <= set(DANGEROUS_COMMAND_LEVELS)
    assert set(DANGEROUS_COMMAND_LEVELS.values()) <= {"block", "warn", "classified"}
    assert "truncate_table" in labels


def test_finding_detail_names_its_level() -> None:
    block = _danger("rm -rf ~")[0]
    warn = _danger("rm -rf $HOME/notes")[0]
    assert block.detail.startswith("ALWAYS BLOCK")
    assert warn.detail.startswith("WARN")
    assert "home" in block.detail.lower()


def test_finding_detail_says_when_the_floor_kept_a_block() -> None:
    kept = _danger("rm -rf /tmp/scratch")[0]
    assert kept.severity == "high"
    assert kept.detail.startswith("ALWAYS BLOCK")
    assert "blocked before the two-level check; kept at block" in kept.detail


# --------------------------------------------------------------------------- #
# The exit contract is unchanged: --strict fails on block, not on warn
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "line",
    [
        "git push -f origin main",
        "git push --force",
        "git push --force-with-lease origin feature/login",
        "git reset --hard HEAD~1",
        "chmod 777 deploy.sh",
        "rm -rf /tmp/scratch",
        "rm -rf /work/app/node_modules",
        "DROP TABLE users;",
    ],
)
def test_strict_fails_on_a_block_level_command(tmp_path, line: str) -> None:
    sample = tmp_path / "danger.txt"
    sample.write_text(line + "\n", encoding="utf-8")
    result = runner.invoke(app, ["safe", "--strict", str(sample)])
    assert result.exit_code == 1, line


def test_strict_does_not_fail_on_a_warn_level_command(tmp_path) -> None:
    sample = tmp_path / "warn.txt"
    sample.write_text("git push -f origin feature/login\nrm -rf $HOME/notes\n", encoding="utf-8")
    result = runner.invoke(app, ["safe", "--strict", str(sample)])
    assert result.exit_code == 0


def test_strict_passes_safe_commands_with_no_dangerous_finding(tmp_path) -> None:
    sample = tmp_path / "safe.txt"
    sample.write_text(
        "rm -rf $HOME/project/node_modules\ngit push -u origin feature/login\nrm -rf ./build\n",
        encoding="utf-8",
    )
    result = runner.invoke(app, ["safe", "--strict", "--json", str(sample)])
    assert result.exit_code == 0
    assert "dangerous_command" not in result.output


def test_a_warn_level_command_raises_the_caution_level_not_the_high_level() -> None:
    from hyodo.safety import _risk_level_action, risk_score

    warn_score = risk_score(_danger("git push -f origin feature/login"))
    block_score = risk_score(_danger("git push -f origin main"))
    assert _risk_level_action(warn_score)[0] == "caution"
    assert _risk_level_action(block_score)[0] == "high"


# --------------------------------------------------------------------------- #
# Bounded work on hostile input
# --------------------------------------------------------------------------- #


def test_long_push_and_rm_lines_are_bounded() -> None:
    script = textwrap.dedent(
        """
        from hyodo.safety import scan_text

        scan_text("git push " * 50_000)
        scan_text("git push " + "-f " * 50_000)
        scan_text("git push " + "origin " * 50_000)
        scan_text("rm -rf " + "/a/b " * 50_000)
        scan_text("rm -" + "f" * 100_000 + " $HOME")
        scan_text("TRUNCATE " + "x" * 100_000)
        """
    )
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=20, check=False
    )
    assert result.returncode == 0, result.stderr


# --------------------------------------------------------------------------- #
# Differential: nothing that was blocked before the two-level check is weaker now
# --------------------------------------------------------------------------- #

#: The dangerous-command patterns exactly as they were at commit ef37f958, before the
#: two-level check. Every match was ``high``. This copy is deliberately independent of
#: ``hyodo.safety`` so a change there cannot move the yardstick.
_OLD_PATTERNS: dict[str, re.Pattern[str]] = {
    "rm_rf_root": re.compile(r"\brm\s+(-[a-eg-zA-Z]*f[a-zA-Z]*\s+|--force\s+)*[/~]\S*"),
    "git_reset_hard": re.compile(r"\bgit\s+reset\s+--hard\b"),
    "git_push_force": re.compile(r"\bgit\s+push\b[^\n]*\s--force\b"),
    "drop_database": re.compile(r"(?i)\bDROP\s+(DATABASE|SCHEMA)\b"),
    "drop_table": re.compile(r"(?i)\bDROP\s+TABLE\b"),
    "chmod_777": re.compile(r"\bchmod\s+(-R\s+)?777\b"),
}

_TESTS_DIR = pathlib.Path(__file__).resolve().parent


def _string_constants(path: pathlib.Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }


def _old_corpus() -> list[str]:
    """Every string literal in the test suite (this file included), whole and per line."""
    texts: set[str] = set()
    for path in sorted(_TESTS_DIR.glob("*.py")):
        for value in _string_constants(path):
            texts.add(value)
            texts.update(line for line in value.splitlines() if line.strip())
    return sorted(texts)


def _generated_commands() -> list[str]:
    flags = ["", "-f ", "-rf ", "-fr ", "-ffff ", "--force ", "-r -f ", "--no-preserve-root "]
    targets = [
        "/", "/*", "~", "~/", "~/*", "$HOME", '"$HOME"', "/tmp/x", "/tmp/*", "~/old",
        "/Users/a", "/Users/a/node_modules", "/x/dist", "/srv/app/.next", "./build", "build",
    ]  # fmt: skip
    pushes = [
        "", "-f ", "--force ", "-fu ", "-u ", "--force-with-lease ", "--force-if-includes ",
        "--force-with-lease=x:y ", "--all ", "--mirror ", "--delete ", "--no-verify ",
    ]  # fmt: skip
    branches = ["", "origin ", "origin main", "origin master", "origin feature/x", "origin +feature/x",
                "origin HEAD:main", "origin +main", "--force origin dev"]  # fmt: skip
    commands = [f"rm {flag}{target}" for flag in flags for target in targets]
    commands += [f"git push {flag}{branch}" for flag in pushes for branch in branches]
    commands += [f"git push {branch} {flag}".strip() for flag in pushes for branch in branches]
    commands += [f"git reset --hard{tail}" for tail in ("", " HEAD~1", " origin/main")] + [
        f"chmod {mode} f" for mode in ("777", "-R 777", "755", "-R 777 /srv")
    ]
    commands += [
        f"{verb} {noun} x;" for verb in ("DROP", "drop") for noun in ("TABLE", "DATABASE", "SCHEMA")
    ]
    wrapped = [f'os.system("{c}")' for c in commands] + [f"`{c}`" for c in commands]
    chained = [f"echo hi && {c}\necho done" for c in commands] + [f"{c} ; ls" for c in commands]
    return commands + wrapped + chained


def _high_labels(text: str) -> set[str]:
    return {f.label for f in _danger(text) if f.severity == "high"}


def test_the_old_corpus_is_big_enough_to_mean_something() -> None:
    corpus = _old_corpus()
    hits = [t for t in corpus if any(p.search(t) for p in _OLD_PATTERNS.values())]
    assert len(corpus) > 1000
    assert len(hits) > 100, "the differential below would prove almost nothing"


def test_nothing_blocked_before_is_weaker_now() -> None:
    """Every text an old pattern matched still yields ``high`` for that same label."""
    weaker: list[tuple[str, str]] = []
    checked = 0
    for text in _old_corpus() + _generated_commands():
        for label, pattern in _OLD_PATTERNS.items():
            if pattern.search(text):
                checked += 1
                if label not in _high_labels(text):
                    weaker.append((label, text))
    assert checked > 500
    assert not weaker, f"{len(weaker)} texts were blocked before and are weaker now: {weaker[:5]}"


@pytest.mark.parametrize("label", sorted(_OLD_PATTERNS))
def test_strict_still_exits_1_for_every_old_block(tmp_path, label: str) -> None:
    samples = {
        "rm_rf_root": "rm -rf /work/app/node_modules",
        "git_reset_hard": "git reset --hard",
        "git_push_force": "git push --force-with-lease origin feature/login",
        "drop_database": "DROP SCHEMA public;",
        "drop_table": "DROP TABLE users;",
        "chmod_777": "chmod -R 777 /srv/app",
    }
    assert _OLD_PATTERNS[label].search(samples[label])
    sample = tmp_path / f"{label}.txt"
    sample.write_text(samples[label] + "\n", encoding="utf-8")
    result = runner.invoke(app, ["safe", "--strict", str(sample)])
    assert result.exit_code == 1, label


def test_the_linear_force_push_floor_accepts_exactly_what_the_old_regex_accepted() -> None:
    """The floor runs the old forced-push pattern in a linear form; it must agree everywhere."""
    from hyodo.safety import _legacy_push_force_hit

    pieces = [
        "git", "push", "--force", "--force-x", "-f", " ", "\n", "\t", "\r", "origin", "main",
        "--", "x", "git push", "--forced", " --force",
    ]  # fmt: skip
    rnd = random.Random(7)
    for _ in range(20_000):
        text = "".join(
            rnd.choice(pieces) + rnd.choice(["", " ", "\n"]) for _ in range(rnd.randint(1, 10))
        )
        match = _OLD_PATTERNS["git_push_force"].search(text)
        assert _legacy_push_force_hit(text) == (None if match is None else match.start()), text


@pytest.mark.parametrize(
    ("label", "first", "second"),
    [
        ("rm_rf_root", "rm -rf /opt/app/data", "rm -rf /"),
        ("git_push_force", "git push --force origin feature", "git push -f origin main"),
    ],
)
def test_finding_names_the_first_line_that_is_blocked(label: str, first: str, second: str) -> None:
    findings = [f for f in scan_text(f"echo a\n{first}\n{second}\n") if f.label == label]
    assert [(f.severity, f.line) for f in findings] == [("high", 2)]


@pytest.mark.parametrize(
    "refspec",
    ['ma"i"n', "'main'", "HEAD:ma'i'n", 'HEAD:"main"', '"HEAD:refs/heads/"main', "HEAD:heads/main"],
)
def test_quotes_in_a_branch_name_do_not_hide_the_default_branch(refspec: str) -> None:
    findings = scan_text(f"git push -f origin {refspec}\n")
    assert [f.severity for f in findings if f.label == "git_push_force"] == ["high"]


def test_a_quoted_feature_branch_still_only_warns() -> None:
    findings = scan_text('git push -f origin "feature"\n')
    assert [f.severity for f in findings if f.label == "git_push_force"] == ["medium"]


@pytest.mark.parametrize(
    "command",
    [
        'git push "--force" origin feature',
        'git push "--force-with-lease" origin feature',
        "git push '--force-with-lease=feature:abc' origin feature",
        'git push --fo"rc"e origin feature',
        'git push -"f" origin main',
        'git push --mir"ror" -f origin',
    ],
)
def test_quotes_in_a_push_option_do_not_hide_it(command: str) -> None:
    findings = [f for f in scan_text(command + "\n") if f.label == "git_push_force"]
    assert [f.severity for f in findings] == ["high"]


def test_a_mirror_push_warns_without_a_force_flag() -> None:
    findings = [f for f in scan_text("git push --mirror backup\n") if f.label == "git_push_force"]
    assert [f.severity for f in findings] == ["medium"]


@pytest.mark.parametrize(
    ("command", "severity"),
    [
        ("git push --mirror --no-mirror backup", []),
        ("git push --no-mirror --mirror backup", ["medium"]),
        ("git push -f --branches origin", ["high"]),
        ("git push origin '+refs/heads/*:refs/heads/*'", ["high"]),
        ("git push -f origin :", ["high"]),
        ('rm -rf "$HOME/project/"*', ["medium"]),
        ("rm -rf $HOME/project/*", ["medium"]),
        ("rm -rf $HOME/*", ["high"]),
        ("rm -rf $HOME/project/node_modules/*", []),
    ],
)
def test_equal_commands_get_equal_levels(command: str, severity: list[str]) -> None:
    findings = [f for f in scan_text(command + "\n") if f.category == "dangerous_command"]
    assert [f.severity for f in findings] == severity


@pytest.mark.parametrize(
    ("target", "severity"),
    [
        ('"$HOME"/projects/*', ["medium"]),
        ('"${HOME}"/projects', ["medium"]),
        ('$HOME"/projects/"*', ["medium"]),
        ('"$HOME"/node_modules', []),
        ('"$HOME"', ["high"]),
        ('"$HOME"/*', ["high"]),
        ('"$HOME"/', ["high"]),
        ("${HOME:?}", ["high"]),
        ('"${HOME:?}/projects"', ["medium"]),
        ("$HOMEWORK", []),
        ("${HOMEWORK}/x", []),
        ("$HOME_OLD/*", []),
        ("$HOME.bak", ["medium"]),
    ],
)
def test_home_targets_are_read_as_one_shell_word(target: str, severity: list[str]) -> None:
    for text in (f"rm -rf {target}\n", f"run('rm -rf {target}')\n"):
        findings = [f for f in scan_text(text) if f.label == "rm_rf_root"]
        assert [f.severity for f in findings] == severity, text


def test_a_home_removal_inside_a_quoted_command_stays_blocked() -> None:
    for text in ('sh("rm -rf $HOME")', 'sh(["rm -rf $HOME","/x"])', "sh('rm -rf \"$HOME\"')"):
        findings = [f for f in scan_text(text + "\n") if f.label == "rm_rf_root"]
        assert [f.severity for f in findings] == ["high"], text


@pytest.mark.parametrize(
    ("target", "severity"),
    [
        ('"$HOME"/"projects"', ["medium"]),
        ('"$HOME"/"projects"/*', ["medium"]),
        ('"$HOME"/".cache"', []),
        ('"$HOME"/"node_modules"', []),
        ('"$HOME"/pro"jects"/"a"', ["medium"]),
        ('"$HOME""/projects"', ["medium"]),
        ('"$HOME"""/projects', ["medium"]),
        ('"$HOME"/"*"', ["medium"]),  # a file with the name "*"
        ('"$HOME""/"', ["high"]),
        ('"$HOME"/"My Files"', ["medium"]),
    ],
)
def test_every_quoted_part_of_a_home_target_is_read(target: str, severity: list[str]) -> None:
    for text in (f"rm -rf {target}\n", f"run('rm -rf {target}')\n", f"['rm -rf {target}',1]\n"):
        findings = [f for f in scan_text(text) if f.label == "rm_rf_root"]
        assert [f.severity for f in findings] == severity, text


@pytest.mark.parametrize(
    "tail", [")", ".split())", '.split("x"))', '+"/x")', ',"/x")', ',"a b")', "%x)", "]", "}", "/>"]
)
@pytest.mark.parametrize("home", ["$HOME", "$HOME/", "$HOME/*", "'$HOME'", "'$HOME'/*"])
def test_source_text_after_the_command_does_not_hide_a_home_removal(home: str, tail: str) -> None:
    text = f'run("rm -rf {home}"{tail}\n'
    findings = [f for f in scan_text(text) if f.label == "rm_rf_root"]
    # A shell expands '$HOME' in a double-quoted string, Python does not.
    assert [f.severity for f in findings] == ["medium" if "'" in home else "high"], text


@pytest.mark.parametrize(
    ("command", "severity"),
    [
        ('rm -rf "$HOME"/"@scope"/dist', []),
        ('rm -rf "$HOME"/"+notes"', ["medium"]),
        ('rm -rf "$HOME"/",x"/"(a)"', ["medium"]),
        ('rm -rf "$HOME"/"my dir"/dist', []),
        ('rm -rf "$HOME""@old"', ["medium"]),
        ("git push -f origin 'main'\"tain\"", ["medium"]),
        ("git push -f origin tag main", ["medium"]),
        ("git push origin 'tag' v1 -f", ["medium"]),
        ("git push -f origin tag v1 main", ["high"]),
        ("git push -f -o main origin feature", ["medium"]),
        ("git push -ofix origin main", []),
        ("git push -f origin feature 2>main", ["medium"]),
        ("git push -f origin main,", ["medium"]),
        ("git push -f origin HEAD:refs/main", ["medium"]),
        ("git push -f origin HEAD:refs/heads/heads/main", ["medium"]),
        ("git push -f origin HEAD:heads/main", ["high"]),
        ("git push -f origin 'main,'", ["medium"]),
        ("git push -f origin '+refs/heads/*'", ["high"]),
        ('rm -rf "~"', []),
        ('rm -rf "~"/x', []),
        ('rm -rf "$HOME/*"', ["medium"]),
        ("rm -rf $HOME,old", ["medium"]),
        ("rm -rf $HOME\\ old", ["medium"]),
        ("rm -rf $HOME/*/", ["high"]),
        ("git push -f origin main 2>&1", ["high"]),
    ],
)
def test_a_command_is_read_as_a_shell_reads_it(command: str, severity: list[str]) -> None:
    quote = "'" if "'" not in command else None
    texts = [command, f"# don't: {command}"]
    if quote:
        texts += [f"run(f{quote}{command}{quote}, check=True)", f"[{quote}{command}{quote},1]"]
    for text in texts:
        findings = [f for f in scan_text(text + "\n") if f.category == "dangerous_command"]
        assert [f.severity for f in findings] == severity, text


def test_a_single_quoted_variable_is_a_plain_name() -> None:
    for text, severity in (
        ("rm -rf '$HOME'", []),
        ("rm -rf '${HOME}'/*", []),
        ("sh(\"rm -rf '$HOME'\")", ["medium"]),  # a shell expands it, Python does not
        ("sh('rm -rf \"$HOME\"')", ["high"]),
        ('rm -rf -- "$HOME"', ["high"]),
        ("rm -rf -- ~", ["high"]),
        ("rm -- $HOME/dist", []),
        ("sh('rm -rf '$HOME)", ["high"]),
        ("[rm -rf $HOME]", ["high"]),
    ):
        findings = [f for f in scan_text(text + "\n") if f.category == "dangerous_command"]
        assert [f.severity for f in findings] == severity, text


def test_a_string_that_began_on_an_earlier_line_still_ends_the_command() -> None:
    for text in ('"""\nrm -rf $HOME""")\n', "'''\ngit push -f origin main''')\n"):
        findings = [f for f in scan_text(text) if f.category == "dangerous_command"]
        assert [f.severity for f in findings] == ["high"], text


def test_long_lines_with_quotes_are_bounded() -> None:
    script = textwrap.dedent(
        """
        from hyodo.safety import scan_text

        for part in ('rm -rf "$HOME"/"a ', '"rm -rf $HOME ', "rm -rf /\\"' ", "rm -rf $HOME'"):
            scan_text(part * 30_000)
        scan_text("'\\"" * 100_000 + "rm -rf $HOME")
        scan_text('git push -f origin "a' * 30_000)
        """
    )
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=20, check=False
    )
    assert result.returncode == 0, result.stderr
