"""Two-level dangerous-command check: ALWAYS BLOCK versus WARN, with safe cases passing.

``hyodo safe`` maps the two levels onto the existing severities, so the exit
contract does not change:

* ALWAYS BLOCK -> ``high``   (``hyodo safe --strict`` exits 1)
* WARN         -> ``medium`` (shown, adds to the score, never fails ``--strict``)
* safe         -> no finding

The scanner reads text. It cannot see which branch is the repository's default
branch, so the block level names ``main``, ``master`` and ``trunk`` explicitly.
"""

from __future__ import annotations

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
        "rm -rf $HOME/project/.next",
        "rm -rf /tmp/app/__pycache__",
        "rm -rf /srv/app/.pytest_cache",
        "rm -rf ~/work/pkg/.turbo",
        "rm -rf /work/coverage",
        "rm -rf /work/pkg.egg-info",
    ],
)
def test_rm_of_build_artifacts_passes(command: str) -> None:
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
        "rm -rf $HOME/notes",
        "rm -rf /Users/alice/project/../other",
        "rm -rf /Users/alice/project/dist/../src",
    ],
)
def test_rm_of_any_other_absolute_or_home_path_warns(command: str) -> None:
    assert _level(command, "rm_rf_root") == "warn", command


@pytest.mark.parametrize("command", ["rm -rf ./build", "rm -rf build", "rm -rf .", "rm -rf "])
def test_relative_rm_is_still_not_flagged(command: str) -> None:
    assert _level(command, "rm_rf_root") is None, command


def test_a_later_block_line_wins_over_an_earlier_warn_line() -> None:
    text = "rm -rf /tmp/scratch\necho ok\nrm -rf ~\n"
    hits = [f for f in _danger(text) if f.label == "rm_rf_root"]
    assert len(hits) == 1
    assert hits[0].severity == "high"
    assert hits[0].line == 3


def test_a_build_artifact_line_does_not_hide_a_later_block_line() -> None:
    text = "rm -rf /x/node_modules\nrm -rf $HOME\n"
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
        ('run("rm -rf /tmp/scratch")', "warn"),
        ('run("rm -rf /work/app/node_modules")', None),
        ("(rm -rf ~/proj/dist)", None),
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
        ('sh("git push --force origin feature/login")', "warn"),
        ('sh("git push --force-with-lease origin feature/login")', None),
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
        "git push --force-with-lease origin feature/login",
        "git push --force-with-lease=feature/login:abc123 origin feature/login",
        "git push --force-with-lease --force-if-includes origin feature/login",
        "git push --force-with-lease",
        "git push --force-if-includes origin feature/login",
        "git push origin main",
        "git push -u origin feature/login",
        "git push origin feature/login --follow-tags",
        "git push",
        "git push origin maintenance",
        "git push origin feature/main-menu",
    ],
)
def test_lease_and_plain_pushes_pass(command: str) -> None:
    assert _level(command, "git_push_force") is None, command


@pytest.mark.parametrize(
    "command",
    [
        "git push --force origin feature/login",
        "git push -f origin feature/login",
        "git push origin +feature/login",
        "git push --force",  # branch not named: cannot be shown to be safe
        "git push -f",
        "git push -f origin",
        "git push --force --force-with-lease origin feature/login",  # --force overrides the lease
    ],
)
def test_plain_force_push_to_a_feature_branch_warns(command: str) -> None:
    assert _level(command, "git_push_force") == "warn", command


def test_a_chained_command_is_not_read_as_a_push_argument() -> None:
    assert _level("git push origin feature && echo --force main", "git_push_force") is None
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
        ("git_reset_hard", "git reset --hard HEAD~1", "warn"),
        ("chmod_777", "chmod -R 777 /srv/app", "warn"),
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
    warn = _danger("rm -rf /tmp/scratch")[0]
    assert block.detail.startswith("ALWAYS BLOCK")
    assert warn.detail.startswith("WARN")
    assert "home" in block.detail.lower()


# --------------------------------------------------------------------------- #
# The exit contract is unchanged: --strict fails on block, not on warn
# --------------------------------------------------------------------------- #


def test_strict_fails_on_a_block_level_command(tmp_path) -> None:
    sample = tmp_path / "danger.txt"
    sample.write_text("git push -f origin main\n", encoding="utf-8")
    result = runner.invoke(app, ["safe", "--strict", str(sample)])
    assert result.exit_code == 1


def test_strict_does_not_fail_on_a_warn_level_command(tmp_path) -> None:
    sample = tmp_path / "warn.txt"
    sample.write_text("git push --force origin feature/login\n", encoding="utf-8")
    result = runner.invoke(app, ["safe", "--strict", str(sample)])
    assert result.exit_code == 0


def test_strict_passes_safe_commands_with_no_dangerous_finding(tmp_path) -> None:
    sample = tmp_path / "safe.txt"
    sample.write_text(
        "rm -rf /work/project/node_modules\n"
        "git push --force-with-lease origin feature/login\n"
        "rm -rf ./build\n",
        encoding="utf-8",
    )
    result = runner.invoke(app, ["safe", "--strict", "--json", str(sample)])
    assert result.exit_code == 0
    assert "dangerous_command" not in result.output


def test_a_warn_level_command_raises_the_caution_level_not_the_high_level() -> None:
    from hyodo.safety import _risk_level_action, risk_score

    warn_score = risk_score(_danger("git push --force origin feature/login"))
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
