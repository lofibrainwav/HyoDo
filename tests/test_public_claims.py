"""Run what the public texts say about 5.0.0.

Each check names the sentences that it runs. A sentence that is changed without its check
fails here, and so does a new sentence in the list of breaking changes that has no check.
Sentences about 4.24.3 are history, so this file does not run them.
"""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import typer.testing
import yaml
from test_independent_verifier import _plate, _repo

from hyodo.cli.main import app, collect_dashboard_evidence
from hyodo.host_adapters.codex_response import map_codex_permission_response
from hyodo.independent_verifier import observe_candidate, verify_exact_candidate
from hyodo.policy import PolicyDecision
from hyodo.policy_trust import grant_policy_trust

ROOT = Path(__file__).resolve().parents[1]
NOTES = "docs/releases/5.0.0.md"
CLAIMS: list[tuple[str, tuple[str, ...], Callable[..., None]]] = []
#: Advice, or a cause that a test cannot make.
NOT_RUN = {
    "Exit 0 means that the response was delivered, not that the action is allowed.",
    "If a script reads this exit code, read the `permission` field instead.",
    "Shadow mode never blocks, so do not use its exit code as a check.",
    "Move free text to another key.",
    "A `policy.decision` that is a list or an object also stopped 4.24.3.",
    "HyoDo does not judge the age of the evidence, so check its time yourself.",
    "The inspected Cursor 3.32.25 code treats exit 1 and exit 3 as a hook failure.",
    'Without `"failClosed": true`, a `DENY` or `ASK` could therefore let the action run.',
    "This was read from the code, not observed on a running host.",
    "It also accepts `ask` in `preToolUse` but does not enforce it.",
    "Other Cursor versions were not checked.",
    "See the [verification receipt](docs/research/HOST_WRAPPER_CONTRACT_2026-12-14.md) (#747).",
}
#: Sentences outside the list of breaking changes, and the test that runs each one. A name
#: without a file is a check in this file.
RUN_BY = {
    "This release adds coverage to `hyodo safe` for dangerous commands.": "safe_exit_codes",
    "Forms that 4.24.3 blocked stay blocked.": "test_safety_two_level.py::"
    "test_nothing_blocked_before_is_weaker_now",
    "New forms of `rm` and `git push` warn.": "safe_exit_codes",
    "`TRUNCATE TABLE` and `TRUNCATE ONLY` block, and so do some shorter forms.": "safe_exit_codes",
    "It also adds optional Eternity (Yeong) evidence beside the score, and artifact-bound results "
    "for the independent verifier.": "test_score_yeong_input.py::"
    "test_observed_evidence_is_reported_and_leaves_the_score_alone",
    "Two-level dangerous-command findings in `hyodo safe`: ALWAYS BLOCK (`high`, fails `--strict`) "
    "and WARN (`medium`, exit 0).": "safe_exit_codes",
    "`hyodo score --yeong-evidence FILE --subject-sha SHA` reports Eternity (Yeong) evidence beside "
    "the five-input score.": "test_score_yeong_input.py::"
    "test_observed_evidence_is_reported_and_leaves_the_score_alone",
    "This evidence does not change the score or its exit code.": "test_score_yeong_input.py::"
    "test_unobserved_yeong_does_not_change_the_five_input_result",
    "If the evidence file is missing, unreadable, or about another commit, Eternity is "
    "`UNOBSERVED`.": "test_score_yeong_input.py::test_unreadable_or_foreign_evidence_is_unobserved",
    "If one option is missing or the SHA is not a full commit or artifact SHA, the command exits 2 "
    "(#738).": "test_score_yeong_input.py::test_invalid_subject_sha_is_refused",
    "Optional artifact-bound check results for the independent verifier.": "test_verification_observations.py::test_real_process_result_is_bound_and_read_only",
    "A pass stays within `HOST_REPORTED` and does not prove that a check ran (#747).": "test_verification_observations.py::test_real_process_result_is_bound_and_read_only",
    "The optional `mutation` extra now pins mutmut 3.10.0 instead of 3.8.1.": "other_fixes",
    "An invalid policy file is `UNOBSERVED` also if it is not UTF-8, and an invalid display config "
    "is ignored.": "test_damaged_local_files.py::"
    "test_a_damaged_display_config_does_not_change_the_decision",
    "Any other unexpected error in `hyodo policy check` and `hyodo event record` exits 2, or 0 with "
    "`--shadow`.": "test_damaged_local_files.py::test_an_unexpected_error_in_a_hook_command_blocks",
    "`hyodo connect pre-commit` follows the list indentation of the existing file.": "other_fixes",
    "`hyodo connect pre-commit` and `hyodo mcp config codex` keep Windows line ends (CRLF).": ""
    "other_fixes",
    "A ledger whose last row has no newline stays readable after the next append.": ""
    "test_json_input_failures.py::"
    "test_an_unfinished_row_survives_the_next_append_in_each_ledger",
    "The independent verifier does not run repository filter programs or the fsmonitor program "
    "when it observes a checkout (#747).": "test_independent_verifier.py::"
    "test_candidate_observation_never_runs_repository_fsmonitor",
}


def claim(doc: str, *sentences: str) -> Callable[[Callable[..., None]], Callable[..., None]]:
    def add(check: Callable[..., None]) -> Callable[..., None]:
        CLAIMS.append((doc, sentences, check))
        return check

    return add


def _flat(text: str) -> str:
    return " ".join(text.split())


def _hyodo(*args: object, stdin: str | None = None, **env: str) -> typer.testing.Result:
    result = typer.testing.CliRunner().invoke(app, [str(a) for a in args], input=stdin, env=env)
    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    return result


def _files(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def _write(path: Path, content: str | bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content if isinstance(content, bytes) else content.encode())
    return path


def _policy(root: Path, lines: str) -> Path:
    return _write(root / ".hyodo/policy.toml", f'schema = "hyodo.policy/v1"\n{lines}\n')


POLICIES = {
    "ALLOW": 'allowed_tools = ["Bash"]',
    "DENY": 'allowed_tools = ["Read"]',
    "ASK": 'ask_tools = ["Bash"]',
    "UNOBSERVED": None,
}
BEFORE = {"cursor": "preToolUse", "codex": "PreToolUse", "claude-code": "PreToolUse"}


def _payload(host: str, root: Path, **changes: Any) -> str:
    body = {
        "session_id": "s",
        "conversation_id": "s",
        "tool_use_id": "t",
        "hook_event_name": BEFORE[host],
        "tool_name": "Bash",
        "tool_input": {"command": "printf safe"},
        "cwd": str(root),
    }
    return json.dumps({**body, **changes})


def _check(host: str, root: Path, *extra: str, stdin: str | None = None, **env: str) -> Any:
    args = ["policy", "check", "--stdin", "--hook", host, "--root", root, "--json", *extra]
    return _hyodo(*args, stdin=_payload(host, root) if stdin is None else stdin, **env)


def _roots(base: Path) -> dict[str, Path]:
    for decision, lines in POLICIES.items():
        (base / decision).mkdir()
        if lines:
            _policy(base / decision, lines)
    return {decision: base / decision for decision in POLICIES}


EVENT = {
    "schema_version": "hyodo.agent-event/v1",
    "event_id": "e",
    "run_id": "r",
    "ts": "2026-01-01T00:00:00Z",
    "kind": "tool_call",
    "actor": "agent",
    "step_index": 0,
    "tool": {"name": "Bash"},
}


@claim(
    NOTES,
    "`hyodo policy check --stdin --hook cursor --native-response --json` now exits 0 when it "
    "writes a valid response, including a denial.",
    "Without `--native-response` and `--shadow`, the exit code for each decision is unchanged.",
    "An `ASK` decision is now `deny` instead of `ask` in Cursor `preToolUse` native responses.",
)
def cursor_native_exit_codes(tmp_path: Path) -> None:
    plain = {"ALLOW": 0, "DENY": 1, "UNOBSERVED": 2, "ASK": 3}
    for decision, root in _roots(tmp_path).items():
        native = _check("cursor", root, "--native-response")
        assert native.exit_code == 0
        wanted = "allow" if decision == "ALLOW" else "deny"
        assert json.loads(native.stdout)["permission"] == wanted
        assert _check("cursor", root).exit_code == plain[decision]


@claim(
    NOTES,
    "With `hyodo policy check --native-response --shadow`, the Cursor and Codex responses now "
    "contain only messages.",
    "A script that reads `permission` or `hookSpecificOutput` in shadow mode finds no such field.",
)
def native_shadow_is_a_message(tmp_path: Path) -> None:
    keys = {"cursor": {"user_message", "agent_message"}, "codex": {"systemMessage"}}
    for root in _roots(tmp_path).values():
        for host, wanted in keys.items():
            result = _check(host, root, "--native-response", "--shadow")
            assert result.exit_code == 0
            assert set(json.loads(result.stdout)) == wanted


@claim(
    NOTES,
    "With `--shadow`, `hyodo policy check` and `hyodo event record --policy` now exit 0 also when "
    "the input is missing, unreadable, or invalid.",
    "The same applies to a wrong `HYODO_AUDIENCE` value and to an event ledger that has "
    "unreadable lines, where no row is added.",
    "An unsupported option still exits 2, and so does `hyodo event record --shadow` without "
    "`--policy`.",
)
def shadow_exit_codes(tmp_path: Path) -> None:
    policy = _policy(tmp_path, 'allowed_tools = ["Bash"]\nmax_steps = 9')
    good = _write(tmp_path / "good.json", json.dumps(EVENT))
    record = ["event", "record", "--root", tmp_path, "--policy", policy, "--shadow"]
    check = ["policy", "check", "--root", tmp_path, "--shadow"]
    for command in (record, check):
        assert _hyodo(*command).exit_code == 0  # no input
        assert _hyodo(*command, "--file", tmp_path / "missing.json").exit_code == 0
        assert _hyodo(*command, "--file", tmp_path).exit_code == 0
        assert _hyodo(*command, "--stdin", stdin="{").exit_code == 0
        assert _hyodo(*command, "--stdin", stdin="{}").exit_code == 0
        assert _hyodo(*command, "--file", good, HYODO_AUDIENCE="enginer").exit_code == 0
        assert _hyodo(*command, "--file", good, "--no-such-option").exit_code == 2
    ledger = _write(tmp_path / ".hyodo/agent-events.jsonl", "{\n")
    for command in (record, check):
        assert _hyodo(*command, "--file", good).exit_code == 0
        assert ledger.read_text() == "{\n"
    assert _hyodo("event", "record", "--file", good, "--shadow").exit_code == 2


@claim(
    NOTES,
    "`hyodo policy check --native-response` now exits 2 with a reason for an event that cannot "
    "carry a permission, such as a post-action event.",
)
def post_action_events(tmp_path: Path) -> None:
    _policy(tmp_path, 'allowed_tools = ["Bash"]')
    for host, name in (("cursor", "postToolUse"), ("codex", "PostToolUse")):
        stdin = _payload(host, tmp_path, hook_event_name=name)
        result = _check(host, tmp_path, "--native-response", stdin=stdin)
        assert result.exit_code == 2
        assert result.stderr.strip()


@claim(
    NOTES,
    "`hyodo policy check` and `hyodo event` now report input that they cannot parse or use, and "
    "exit 2 outside shadow mode.",
    "Examples are JSON that is nested too deeply, an integer that is too long, an invalid Unicode "
    "character, and, without `--root`, a working directory that is not a valid path.",
    "`NaN` and `Infinity`, which JSON does not have, are refused in the same way.",
    "So is a number that is too big for a float, such as `1e400`, although JSON allows it.",
    "The reason code is then `number_too_big`.",
    "`hyodo admission record` already refused them, and now gives another reason.",
)
def unusable_input(tmp_path: Path) -> None:
    _policy(tmp_path, 'allowed_tools = ["Bash"]')
    good = _payload("claude-code", tmp_path)
    bad = ["[" * 100_000, '{"a": ' + "9" * 5000 + "}", '{"a": "\\ud800"}']
    bad += [good[:-1] + f', "x": {value}}}' for value in ("NaN", "Infinity", "-Infinity", "1e400")]
    for text in bad:
        path = _write(tmp_path / "input.json", text)
        for command in (["policy", "check"], ["event", "validate"], ["event", "record"]):
            result = _hyodo(*command, "--file", path, "--json")
            assert result.exit_code == 2, (command, text[:60])
            reason = "number_too_big" if "1e400" in text else "invalid_json"
            assert f'"{reason}"' in result.stdout
        for host in BEFORE:
            native = [] if host == "claude-code" else ["--native-response"]
            assert _check(host, tmp_path, *native, stdin=text).exit_code == 2, (host, text[:60])
        if text not in bad[:3]:
            result = _hyodo("admission", "record", "--stdin", "--json", stdin=text)
            reason = "a number is too big for a float" if "1e400" in text else "is not a JSON value"
            said = reason in result.stdout
            assert (result.exit_code, said) == (2, True)
    assert _check("claude-code", tmp_path).exit_code == 0
    stdin = _payload("claude-code", tmp_path, cwd="a\0b")
    result = _hyodo("policy", "check", "--stdin", "--hook", "claude-code", stdin=stdin)
    assert result.exit_code == 2
    assert result.stderr.strip() or result.stdout.strip()


@claim(
    NOTES,
    "It is now a validation error: `hyodo policy check` exits 2, and the `hyodo event` commands "
    "still exit 1.",
    "A validation error that 4.24.3 already reported keeps its exit code outside shadow mode.",
)
def validation_errors(tmp_path: Path) -> None:
    for change in ({"policy": {"decision": []}}, {"policy": {"decision": {}}}, {"kind": "other"}):
        path = _write(tmp_path / "event.json", json.dumps({**EVENT, **change}))
        assert _hyodo("policy", "check", "--file", path, "--root", tmp_path).exit_code == 2
        assert _hyodo("event", "validate", "--file", path).exit_code == 1
        assert _hyodo("event", "record", "--file", path, "--root", tmp_path).exit_code == 1


@claim(
    NOTES,
    "A line in `.hyodo/agent-events.jsonl` that cannot be read, or that has no valid `run_id`, "
    "now makes the step count unknown.",
    "With `max_steps`, the decision is then `UNOBSERVED`, unless `allowed_tools` or "
    "`blocked_path_globs` denies the action.",
    "Rules that come after the step count, such as those for web methods, are then not reached.",
    "At trust level 2 and higher, so is the decision for an action that needs `ASK` at level 1.",
    "If each line is still a JSON object, `hyodo event record --policy` adds its row with this "
    "decision and exits 2.",
    "In shadow mode it exits 0 and gives the reason on stderr.",
)
def damaged_ledger(tmp_path: Path) -> None:
    path = _write(tmp_path / "event.json", json.dumps(EVENT))
    ledger = tmp_path / ".hyodo/agent-events.jsonl"
    _policy(tmp_path, 'allowed_tools = ["Read"]\nmax_steps = 5')
    _write(ledger, "{\n")
    check = ["policy", "check", "--file", path, "--root", tmp_path]
    assert _hyodo(*check).exit_code == 1
    _policy(tmp_path, 'blocked_path_globs = ["secret*"]\nmax_steps = 5')
    tool = {**EVENT["tool"], "paths": ["secret.txt"]}
    _write(path, json.dumps({**EVENT, "tool": tool}))
    assert _hyodo(*check).exit_code == 1
    web = "[web]\nallow_non_get = false"
    tool = {"name": "WebFetch", "method": "POST", "urls": [{"domain": "example.com"}]}
    _write(path, json.dumps({**EVENT, "tool": tool}))
    for limit, code in (("", 1), ("max_steps = 5\n", 2)):
        _policy(tmp_path, f"{limit}{web}")
        assert _hyodo(*check).exit_code == code
    _write(path, json.dumps(EVENT))
    for lines in (
        'allowed_tools = ["Bash"]\nmax_steps = 5',
        'ask_tools = ["Bash"]\n[trust]\nmax_level = 2',
    ):
        policy = _policy(tmp_path, lines)
        if "trust" in lines:
            grant_policy_trust(tmp_path, 2, by="test")
        ledger.unlink(missing_ok=True)
        assert _hyodo("policy", "check", "--file", path, "--root", tmp_path).exit_code == 0
        for line in ("{", '{"run_id": 1}', "{}"):
            _write(ledger, line + "\n")
            result = _hyodo("policy", "check", "--file", path, "--root", tmp_path, "--json")
            assert result.exit_code == 2, (lines, line)
            assert json.loads(result.stdout)["decision"] == "UNOBSERVED"
        record = ["event", "record", "--file", path, "--root", tmp_path, "--policy", policy]
        for extra, code in (([], 2), (["--shadow"], 0)):
            _write(ledger, "{}\n")
            result = _hyodo(*record, *extra)
            assert result.exit_code == code
            assert result.stderr.strip() or not extra
            row = json.loads(ledger.read_text().splitlines()[1])
            assert row["policy"]["decision"] == "UNOBSERVED"


@claim(
    NOTES,
    "`map_codex_permission_response` now raises `ValueError` if `updated_input` is given for a "
    "decision other than `ALLOW`.",
)
def codex_changed_input(tmp_path: Path) -> None:
    for decision in ("DENY", "ASK", "UNOBSERVED", "ALLOW"):
        made = PolicyDecision(decision=decision, rule_id=None, reason="r")
        args = {"event_name": "PreToolUse", "updated_input": {"a": 1}}
        if decision == "ALLOW":
            assert map_codex_permission_response(made, **args)  # type: ignore[arg-type]
            continue
        with pytest.raises(ValueError, match="updated_input"):
            map_codex_permission_response(made, **args)  # type: ignore[arg-type]


@claim(
    NOTES,
    "The independent verifier now reports the worktree as `UNOBSERVED` if a tracked file uses an "
    "executable Git filter, such as Git LFS, or if the repository has a submodule.",
    "A staged change is still reported as dirty.",
    "The independent verifier now reads the `verification` key of its evidence in a defined "
    "format and never returns `PASS` for any other value.",
    "The same applies if the input contains `verification_summary`, which is for output only.",
)
def independent_verifier(tmp_path: Path) -> None:
    def git(root: Path, *args: str) -> str:
        run = subprocess.run(["git", "-C", root, *args], check=True, capture_output=True, text=True)
        return run.stdout.strip()

    for name in ("plain", "filter", "submodule"):
        root = tmp_path / name
        _repo(root)
        if name == "filter":
            git(root, "config", "filter.lfs.clean", "cat")
            _write(root / ".git/info/attributes", "x filter=lfs\n")
        if name == "submodule":
            sha = git(root, "rev-parse", "HEAD")
            git(root, "update-index", "--add", "--cacheinfo", f"160000,{sha},sub")
            git(root, "commit", "-qm", "sub")
        wanted = "CLEAN" if name == "plain" else "UNOBSERVED"
        assert observe_candidate(root)["worktree"] == wanted, name
        sha = git(root, "rev-parse", "HEAD")
        for evidence, passes in (
            ({"note": "x"}, True),
            ({"verification": "text"}, False),
            ({"verification": []}, False),
            ({"verification_summary": {}}, False),
        ):
            verdict = verify_exact_candidate(
                root=root,
                expected_artifact_sha=sha,
                verifier_nameplate=_plate(exact_artifact_sha=sha),
                evidence=evidence,
            )["verdict"]
            assert (verdict == "PASS") is (passes and name == "plain"), (name, evidence)
        _write(root / "new", "x")
        git(root, "add", "new")
        assert observe_candidate(root)["worktree"] == "DIRTY", name


@claim(
    NOTES,
    "`hyodo safe --strict` can now exit 1 on SQL that 4.24.3 did not report, such as "
    "`TRUNCATE TABLE users;`.",
    "For `rm` and `git push`, it blocks exactly what 4.24.3 blocked.",
    'Other forms that can be dangerous, such as `git push -f origin main` and `rm -rf "$HOME"`, '
    "are now a warning, and `--strict` exits 0.",
    "The new findings also count in `hyodo score --from-check` and in the dashboard evidence.",
    "The same files can therefore get a lower score and a higher risk.",
)
@claim(
    "docs/SAFE_RULES.md",
    "Every form that is new in 5.0.0 is WARN, whatever its target is.",
    "This includes a build directory such as `$HOME/app/node_modules`.",
    "`rm -rf build $HOME` has no finding, and neither has `rm -r -f /`, because the force flag is "
    "not directly after `rm`.",
    "- `git push` with `-f` (also in a group such as `-fu`), a `+refspec`, a quoted force flag or "
    "`--mirror`, on any branch, including `main`.",
    '- Other spellings of the command itself, such as a quoted `"rm"`, an alias, a line '
    "continuation, or `git -C dir push`.",
)
@claim(
    "SECURITY.md",
    "With `hyodo safe --strict`, a high-severity finding returns a non-zero exit code.",
    "In both modes, a missing target or a file that cannot be read exits `2`, because the scan is "
    "incomplete.",
)
def safe_exit_codes(tmp_path: Path) -> None:
    blocked = ["TRUNCATE TABLE users;", "rm -rf ~/x", "git push --force-with-lease origin x"]
    blocked += ["rm -rf /", "git push --force", "git reset --hard", "DROP TABLE users;"]
    blocked += ["chmod 777 x", "DROP DATABASE x;", "DROP SCHEMA x;"]
    warned = ["git push -f origin main", 'git push -f origin "main"', "git push -f origin $B"]
    warned += [
        "git push -fu origin x",
        "git push origin +x",
        'git push "--force"',
        "git push --mirror",
    ]
    warned += ['rm -rf "$HOME"', "rm -rf $HOME >/dev/null", "rm -rf $HOME/app/node_modules $HOME"]
    warned += ["rm -rf -- /", "rm -rf --no-preserve-root /", "rm -rf '/'"]
    passed = ["rm -rf build $HOME", "rm -r -f /", '"rm" -rf /', "git -C d push -f", "rm \\\n-rf /"]
    for text in blocked + warned + passed:
        path = _write(tmp_path / "x.sh", text + "\n")
        assert _hyodo("safe", path).exit_code == 0
        result = _hyodo("safe", "--strict", "--json", path)
        assert result.exit_code == (1 if text in blocked else 0), text
        levels = [
            row["severity"]
            for row in json.loads(result.stdout)["findings"]
            if row["category"] == "dangerous_command"
        ]
        assert levels == (["high"] if text in blocked else ["medium"] if text in warned else []), (
            text
        )
    for text, code in (
        ("truncate table x;", 1),
        ("truncate only x;", 1),
        ("TRUNCATE x;", 1),
        ("TRUNCATE a.b CASCADE;", 1),
        ("truncate x;", 0),
        ('TRUNCATE "x";', 0),
        ("TRUNCATE \u00e9t\u00e9;", 0),
        ("TRUNCATE x, y;", 0),
        ("TRUNCATE /* c */ TABLE x;", 0),
    ):
        assert _hyodo("safe", "--strict", _write(tmp_path / "x.sql", text)).exit_code == code, text
    seen = []
    for text in ("select 1;", "TRUNCATE x;"):
        root = tmp_path / f"score{len(seen)}"
        _repo(root)
        _write(root / "x.sql", text)
        subprocess.run(["git", "-C", root, "add", "x.sql"], check=True)
        others = ["-t", "0.9", "-b", "0.9", "-i", "0.9", "-c", "0.9"]
        score = _hyodo("score", "--from-check", "--root", root, "--json", *others)
        risk = collect_dashboard_evidence(root)["safety"]["risk_score"]
        seen.append((json.loads(score.stdout)["derivation"]["goodness"]["value"], risk))
    assert seen[0][0] > seen[1][0]
    assert seen[0][1] < seen[1][1]
    closed = _write(tmp_path / "closed.sh", "x\n")
    closed.chmod(0)
    for mode in ([], ["--strict"]):
        assert _hyodo("safe", *mode, tmp_path / "missing").exit_code == 2
        if os.name == "posix" and os.geteuid() != 0:
            assert _hyodo("safe", *mode, closed).exit_code == 2


BAD_JSON = ["{", "[]", '{"a": NaN}', '{"a": 1, "a": 2}', '{"a": 1e400}', '{"a": {"b": 1, "b": 1}}']


@claim(
    NOTES,
    "`hyodo connect` with a target, `hyodo mcp config` and `hyodo skills ingest` now exit 2 "
    "before they write anything if an existing JSON or TOML file that they would change cannot be "
    "read or parsed.",
    "A preview exits 2 too.",
    "If the policy does not allow the ingest, `hyodo skills ingest` does not read its manifest, "
    "and records the decision as before.",
    "For `connect` and `mcp config`, a JSON file with `NaN`, with a number that is too big for a "
    "float, or with the same key twice in one object, is refused too.",
    "This is not a check of the event ledger: a damaged line there does not stop "
    "`hyodo skills ingest` unless the policy needs a step count.",
    "The policy file is only checked for readable text, and `connect` does not check YAML syntax "
    "in workflow files.",
    "A write that fails later, for example on a full disk, can still leave some files written.",
)
@claim(
    "docs/CONNECT.md",
    "This covers text that cannot be read, and JSON that cannot be parsed, has the wrong type, has "
    "the same key twice in one object, or has a value that JSON does not define, such as `NaN`.",
    "A number that is too big for a float is refused too.",
)
@claim(
    "docs/SKILLS.md",
    "If `ingest` would change a `manifest.json` that cannot be read, it exits 2 and writes nothing.",
    "A decision that does not proceed (`DENY`, `UNOBSERVED`, or `ASK` without `--yes`) is recorded "
    "first and keeps its exit code, whatever the manifest holds.",
)
@claim(
    "docs/ONBOARDING.md",
    "2 for an unknown host, for `chatgpt` (`UNOBSERVED`), and when the existing file cannot be "
    "read, parsed or merged; nothing is written then.",
    "Print-only exits 2 in the same cases, because it shows the merged result.",
)
def files_that_cannot_be_changed(tmp_path: Path) -> None:
    connect = ["connect", "claude-code", "--root", tmp_path]
    config = ["mcp", "config", "claude-code", "--root", tmp_path]
    for name, command in ((".claude/settings.json", connect), (".mcp.json", config)):
        for text in [*BAD_JSON, b"\xff"]:
            path = _write(tmp_path / name, text)
            before = _files(tmp_path)
            for extra in ([], ["--write", "--yes"] if command is connect else ["--write"]):
                assert _hyodo(*command, *extra).exit_code == 2, (name, text, extra)
            assert _files(tmp_path) == before
            path.unlink()
    for host in ("other", "chatgpt"):
        for extra in ([], ["--write"]):
            assert _hyodo("mcp", "config", host, "--root", tmp_path, *extra).exit_code == 2
    toml = _write(tmp_path / "home/.codex/config.toml", "[broken")
    for extra in ([], ["--write"]):
        args = ["mcp", "config", "codex", "--root", tmp_path, *extra]
        assert _hyodo(*args, HOME=str(tmp_path / "home")).exit_code == 2
    assert toml.read_text() == "[broken"

    skill = _write(tmp_path / "SKILL.md", "# TDD\n## Rules\n- require file: app.py\n")
    ingest = ["skills", "ingest", skill, "--root", tmp_path, "--yes", "--json"]
    manifest = _write(tmp_path / ".hyodo/skills/manifest.json", "{")
    before = _files(tmp_path)
    assert _hyodo(*ingest).exit_code == 2
    assert _files(tmp_path) == before
    ledger = tmp_path / ".hyodo/agent-events.jsonl"
    for lines, extra, code, decision in (
        ('allowed_tools = ["Bash"]', ["--yes"], 1, "DENY"),
        ("", [], 3, "ASK"),
        ("max_steps = 5", ["--yes"], 2, "UNOBSERVED"),
    ):
        _write(ledger, "{}\n" if decision == "UNOBSERVED" else "")
        _policy(tmp_path, lines)
        result = _hyodo("skills", "ingest", skill, "--root", tmp_path, "--json", *extra)
        assert (result.exit_code, manifest.read_text()) == (code, "{")
        rows = [json.loads(line) for line in ledger.read_text().splitlines()]
        assert rows[-1]["policy"]["decision"] == decision
    (tmp_path / ".hyodo/policy.toml").unlink()
    manifest.unlink()
    ledger = _write(tmp_path / ".hyodo/agent-events.jsonl", "{\n")
    assert _hyodo(*ingest).exit_code == 0
    manifest.unlink()
    _write(ledger, "{\n")
    _policy(tmp_path, "max_steps = 5")
    assert _hyodo(*ingest).exit_code != 0
    assert not manifest.exists()

    fresh = tmp_path / "fresh"
    _write(fresh / ".hyodo/policy.toml", "not TOML [")
    assert _hyodo("connect", "claude-code", "--root", fresh, "--write", "--yes").exit_code == 0
    _write(fresh / ".github/workflows/hyodo.yml", "not: [YAML")
    assert _hyodo("connect", "github-actions", "--root", fresh, "--write", "--yes").exit_code == 0

    late = tmp_path / "late"
    _write(late / ".hyodo", "a file where a folder must be")
    write = Path.write_bytes

    def full_disk(path: Path, data: bytes) -> int:
        if path.name == "policy.toml":
            raise OSError(28, "No space left on device")
        return write(path, data)

    (late / ".hyodo").unlink()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Path, "write_bytes", full_disk)
        assert _hyodo("connect", "claude-code", "--root", late, "--write", "--yes").exit_code == 2
    assert (late / ".claude/settings.json").exists()


@claim(
    NOTES,
    "`hyodo connect pre-commit` now reads `.pre-commit-config.yaml` with PyYAML, before and after "
    "the change, and exits 2 if anything except the one HyoDo entry would differ.",
    "It also exits 2 for a file that is not valid YAML, for a file that the YAML loader refuses or "
    "in which it would not find the HyoDo entry, and for a layout that it cannot extend, such as "
    "`repos: []`.",
    "The only invalid file that it repairs is one where 4.24.3 wrote its own entry with the wrong "
    "indent.",
    "If the entry between the HyoDo markers was edited or is not alone, it exits 2;",
    "The `rev` line is still rewritten, so a comment on that line is removed.",
    "`PyYAML` is a new runtime dependency.",
)
@claim(
    "docs/CONNECT.md",
    "It must be one block mapping, and `repos` must be a block list, empty, or absent; `repos: []` "
    "and more than 100 nested levels are refused.",
    "If anything except the one HyoDo entry would differ, nothing is written.",
    "It is also loaded, as `pre-commit` does, and nothing is written if the loader refuses it, as "
    "for an undefined alias, or does not find the HyoDo entry in `repos`, as when a later key has "
    "the same meaning.",
    "Comments, layout and line ends are outside this check, and stay because the rest of the text "
    "is copied.",
    "An entry that 4.24.3 wrote with the wrong indent is repaired; any other invalid YAML is "
    "refused.",
    "If the file has HyoDo markers, they must be around exactly the entry that HyoDo wrote; only "
    "its indent and the plain version in `rev` can differ.",
    "The `rev` line itself is rewritten: a comment on it is removed.",
)
def precommit_file(tmp_path: Path) -> None:
    path = tmp_path / ".pre-commit-config.yaml"
    write = ["connect", "pre-commit", "--root", tmp_path, "--write", "--yes"]
    accepted = [
        "# mine\nrepos:   # list\n- repo: local\n  hooks: []\n",
        "repos:\n",
        "exclude: &q\n  'a\n  b'\n",
        "exclude: >\n  a\n\n  # not a comment\n",
        "a: " + "[" * 99 + "]" * 99 + "\n",
        "".join(" " * n + "a:\n" for n in range(100)),
    ]
    for text in accepted:
        _write(path, text)
        old = yaml.safe_load(text)
        assert _hyodo(*write).exit_code == 0, text
        new = yaml.safe_load(path.read_text())
        assert new["repos"].pop(0)["hooks"] == [{"id": "hyodo-check"}]
        assert (new.pop("repos"), new) == (old.pop("repos", None) or [], old)
        block = re.compile(r"(?s)(?:repos:\n)? *# hyodo:connect:begin.*connect:end\n")
        assert block.sub("", path.read_text(), count=1) == text or text.startswith("repos:\n")
        marked = path.read_text()
        for edited, code in (
            (marked.replace("id: hyodo-check", "id: other"), 2),
            (marked.replace("  # hyodo:connect:end", "  - repo: x\n  # hyodo:connect:end"), 2),
            (re.sub(r"(rev: )\S+", r"\1v1  # pinned", marked), 0),
        ):
            _write(path, edited)
            assert _hyodo(*write).exit_code == code, edited
            assert path.read_text() == (marked if code == 0 else edited)
    windows = b"# mine\r\nrepos:\r\n- repo: local\r\n  hooks: []\r\n"
    _write(path, windows)
    assert _hyodo(*write).exit_code == 0
    crlf = path.read_bytes()
    assert (crlf.count(b"\r\n"), crlf.count(b"\n")) == (10, 10)
    assert crlf.startswith(b"# mine\r\nrepos:\r\n")
    assert crlf.endswith(windows[17:])
    assert _hyodo("connect", "--status", "--root", tmp_path).exit_code == 0
    assert _hyodo(*write).exit_code == 0
    assert path.read_bytes() == crlf
    marked = "repos:\n  # hyodo:connect:begin\n  - repo: https://github.com/lofibrainwav/HyoDo\n"
    marked += "    rev: v4.24.3\n    hooks:\n      - id: hyodo-check\n  # hyodo:connect:end\n"
    _write(path, marked + "- repo: local\n  hooks: []\n")
    with pytest.raises(yaml.YAMLError):
        yaml.safe_load(path.read_text())
    assert _hyodo(*write).exit_code == 0
    assert len(yaml.safe_load(path.read_text())["repos"]) == 2
    refused = [
        "repos:\n- repo: *missing\n  hooks: []\n",
        "a: !unknown b\nrepos:\n",
        "repos:\n" + marked.partition("\n")[2].replace("v4.24.3", "v4.24.3 # \x07"),
        marked.replace("v4.24.3", "v4.24.3 # \x07") + "- repo: local\n  hooks: []\n",
        "a: !!int ''\nrepos:\n",
        "repos:\n- repo: local\n  hooks: []\n!!str repos:\n- repo: meta\n  hooks: []\n",
        "? [a]\n: b\nrepos:\n",
        "a0: &a0 {"
        + ", ".join(f"k{n}: 1" for n in range(200))
        + "}\n"
        + "".join(
            f"a{n}: &a{n} {{<<: [" + ", ".join([f"*a{n - 1}"] * 50) + "]}\n" for n in range(1, 6)
        ),
    ]
    refused += [
        "repos: []\n",
        "a: 'b\n",
        "- a\n",
        "{repos: []}\n",
        "a: |\n  b",
        "a: 1\n---\nb: 1\n",
    ]
    refused += ["a: " + "[" * 100 + "]" * 100 + "\n", "a: " + "[" * 100_000, "- " * 200 + "a\n"]
    refused += ["".join(" " * n + "a:\n" for n in range(101))]
    for text in refused:
        _write(path, text)
        for command in (write, write[:-2]):  # and each one ends soon
            assert _hyodo(*command).exit_code == 2, text
        assert path.read_text() == text
    dependencies = (ROOT / "pyproject.toml").read_text().split("[project.optional-dep")[0]
    assert '"PyYAML>=' in dependencies


@claim(
    NOTES,
    "A local file or folder that a command cannot use no longer causes an uncaught error.",
    "Examples are invalid UTF-8 and a folder without read permission.",
    "A command that stops for this now gives a reason and exits with its own error code.",
    "That is 2 in most commands and 1 in `hyodo inspect --remote-inventory` and "
    "`hyodo eye verify`.",
    "A command that can go on without the file gives its usual result and exit code.",
    "The reason is on stdout where the command already reports errors there, such as "
    "`hyodo connect --json` and `hyodo inspect`, and otherwise on stderr.",
)
def damaged_local_files(tmp_path: Path) -> None:
    bad = _write(tmp_path / "bad.json", b"\xff")
    result = _hyodo("inspect", tmp_path, "--root", tmp_path, "--remote-inventory", bad)
    assert (result.exit_code, bool(result.stdout.strip())) == (1, True)
    _write(tmp_path / ".hyodo/agent-events.jsonl", b"\xff\n")
    result = _hyodo("eye", "verify", "--against", "e", "--root", tmp_path)
    assert (result.exit_code, bool(result.output.strip())) == (1, True)
    _write(tmp_path / ".claude/settings.json", b"\xff")
    result = _hyodo("connect", "claude-code", "--root", tmp_path, "--json")
    assert (result.exit_code, bool(result.stdout.strip())) == (2, True)
    _write(tmp_path / ".hyodo/policy.toml", b"\xff")
    result = _check("claude-code", tmp_path)
    assert (result.exit_code, bool(result.stderr.strip())) == (2, True)
    for tool, code in (("Bash", 0), ("Read", 1)):  # neither needs the damaged event ledger
        _policy(tmp_path, f'allowed_tools = ["{tool}"]')
        assert _check("claude-code", tmp_path).exit_code == (0 if code == 0 else 2)
        event = _write(tmp_path / "event.json", json.dumps(EVENT))
        assert _hyodo("policy", "check", "--file", event, "--root", tmp_path).exit_code == code


CODEX_BLOCK = "# hyodo:mcp:begin"


@claim(
    NOTES,
    "`hyodo mcp config codex --write` now exits 2 if the file already has a `hyodo` server that "
    "HyoDo did not write, or if the entry between the HyoDo markers was edited.",
)
@claim(
    NOTES,
    "`hyodo connect --write` and `hyodo mcp config --write` now make a new backup each time "
    "before they change an existing file.",
    "If the backup cannot be made, for example in a read-only folder, the command exits 2 and does "
    "not change the file.",
    "An earlier backup is never replaced.",
    "If `.bak` exists, the new backup is `.bak.1`, then `.bak.2`.",
    "Only the owner can read a new backup on macOS and Linux; on Windows, and on a disk without access rules such as exFAT, the system decides.",
)
@claim(
    "docs/ONBOARDING.md",
    "An earlier backup is never replaced: if `.bak` exists, the new one is `.bak.1`, then "
    "`.bak.2`.",
    "Each time before `--write` changes an existing file, it makes a new `.bak` alongside it.",
    "A JSON `hyodo` entry that was edited is replaced after such a backup.",
    "An edited entry in the `codex` file is refused instead.",
    "Running `--write` again with no other change makes no further edits.",
)
def mcp_config_backups(tmp_path: Path) -> None:
    home = tmp_path / "home"
    codex = ["mcp", "config", "codex", "--root", tmp_path, "--write"]
    path = _write(home / ".codex/config.toml", '[mcp_servers.hyodo]\ncommand = "mine"\n')
    assert _hyodo(*codex, HOME=str(home)).exit_code == 2
    assert "mine" in path.read_text()
    path.unlink()
    assert _hyodo(*codex, HOME=str(home)).exit_code == 0
    edited = path.read_text().replace('"stdio"', '"other"')
    _write(path, edited)
    assert _hyodo(*codex, HOME=str(home)).exit_code == 2
    assert path.read_text() == edited

    path, backup = tmp_path / ".mcp.json", tmp_path / ".mcp.json.bak"
    first = '{"mcpServers": {"other": {"command": "x"}}}'
    _write(path, first)
    config = ["mcp", "config", "claude-code", "--write", "--root"]
    assert _hyodo(*config, tmp_path).exit_code == 0
    assert backup.read_text() == first
    backup.unlink()
    written = path.read_text()
    assert _hyodo(*config, tmp_path).exit_code == 0
    assert (path.read_text(), backup.exists()) == (written, False)
    moved = written.replace(str(tmp_path.resolve()), "/another/root")
    _write(path, moved)
    assert _hyodo(*config, tmp_path).exit_code == 0
    assert (path.read_text(), backup.read_text()) == (written, moved)
    backup.unlink()
    edited = written.replace('"command": "hyodo"', '"command": "/my/hyodo"')
    assert edited != written
    _write(path, edited)
    assert _hyodo(*config, tmp_path).exit_code == 0
    assert (path.read_text(), backup.read_text()) == (written, edited)

    hook = tmp_path / ".claude/settings.json"
    connect = ["connect", "claude-code", "--write", "--yes", "--root", tmp_path]
    for changed, command in ((path, [*config, tmp_path]), (hook, connect)):
        saved = _write(changed.with_name(changed.name + ".bak"), "an earlier backup")
        for number, text in ((1, '{"n": 1}'), (2, '{"n": 2}'), (3, '{"n": 1}')):
            _write(changed, text)
            (tmp_path / ".hyodo/connect.json").unlink(missing_ok=True)
            assert _hyodo(*command).exit_code == 0
            assert saved.read_text() == "an earlier backup"
            made = saved.with_name(f"{saved.name}.{number}")
            assert (made.read_text(), made.stat().st_mode & 0o777) == (text, 0o600)
        assert not saved.with_name(f"{saved.name}.4").exists()
        if os.name == "posix" and os.geteuid() != 0:
            text = _write(changed, '{"n": 4}').read_text()
            changed.parent.chmod(0o555)
            assert _hyodo(*command).exit_code == 2
            changed.parent.chmod(0o755)
            assert changed.read_text() == text


@claim(
    "docs/CONNECT.md",
    "Each time before `--write` changes an existing file, it makes a new `.bak` alongside it.",
    "Only the owner can read the backup on macOS and Linux; on Windows, and on a disk without access rules such as exFAT, the system decides.",
    "The earlier file is kept as a backup.",
    "An earlier backup is never replaced or used again: if `.bak` exists, the new one is `.bak.1`, "
    "then `.bak.2`.",
    "Everything HyoDo does not own in that file (other hooks, other pre-commit repos, other keys) "
    "keeps its value.",
    "If another hook is in the same group as the HyoDo hook, it stays there with its matcher, and "
    "the HyoDo hook moves to its own group.",
    "Every copy of it is replaced by one new hook for all tools, so a changed matcher or timeout is "
    "lost.",
    "If the command has other options, such as `--root /other`, HyoDo did not write it: `connect "
    "claude-code` exits 2 and changes nothing.",
    "A command that starts in another way, such as a full path or a wrapper, counts as another hook.",
    "It stays, and also blocks in shadow mode if it did before.",
    "In a JSON file the keys are sorted and the layout is new.",
    "Running `--write` twice with no other change makes no further edits to these files; only the "
    "`written_at` time in `.hyodo/connect.json` changes.",
)
@claim(
    NOTES,
    "`hyodo connect claude-code` now keeps another hook that is in the same group as the HyoDo "
    "hook.",
    "The HyoDo hook then moves to its own group.",
    "All copies of the HyoDo hook are replaced by one.",
    "It exits 2 if the command of a HyoDo hook has other options than HyoDo writes, such as "
    "`--root /other`.",
)
def connect_writes(tmp_path: Path) -> None:
    shared = tmp_path / "shared"
    path = shared / ".claude/settings.json"
    write = ["connect", "claude-code", "--root", shared, "--write", "--yes"]
    assert _hyodo(*write).exit_code == 0
    made = json.loads(path.read_text())
    mine = {"type": "command", "command": "mine", "timeout": 3}
    for name in ("PreToolUse", "PostToolUse"):
        changed = json.loads(json.dumps(made))
        (group,) = changed["hooks"][name]
        group.update(matcher="Bash", hooks=[mine, {**group["hooks"][0], "timeout": 1}, mine])
        _write(path, json.dumps(changed))
        for _ in range(2):
            assert _hyodo(*write).exit_code == 0
            hooks = json.loads(path.read_text())["hooks"]
            assert hooks[name] == [{"matcher": "Bash", "hooks": [mine, mine]}, *made["hooks"][name]]
    pre = made["hooks"]["PreToolUse"][0]["hooks"][0]
    full = {**pre, "command": "/opt/bin/" + pre["command"]}
    groups = [{"matcher": "Bash", "hooks": [pre, full]}, {"matcher": "Write", "hooks": [pre]}]
    _write(path, json.dumps({"hooks": {"PreToolUse": groups}}))
    assert _hyodo(*write, "--shadow").exit_code == 0
    kept, own = json.loads(path.read_text())["hooks"]["PreToolUse"]
    assert kept == {"matcher": "Bash", "hooks": [full]}
    (hook,) = own["hooks"]
    assert (own["matcher"], hook["command"]) == ("*", pre["command"] + " --shadow")
    other = {**pre, "command": pre["command"] + " --root /other"}
    text = json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [pre, other]}]}})
    _write(path, text)
    before = _files(shared)
    assert _hyodo(*write).exit_code == 2
    assert _files(shared) == before

    flow = ["connect", "github-actions", "--root", shared, "--write", "--yes"]
    path = shared / ".github/workflows/hyodo.yml"
    assert _hyodo(*flow).exit_code == 0
    made = path.read_bytes()
    _write(path, made.replace(b"\n", b"\r\n") + b"\r\n")
    assert _hyodo(*flow).exit_code == 0
    windows = path.with_name("hyodo.yml.bak")
    assert windows.read_bytes() == made.replace(b"\n", b"\r\n") + b"\r\n"
    windows.unlink()
    for number, name in enumerate(("hyodo.yml.bak", "hyodo.yml.bak.1")):
        _write(path, f"edit: {number}\n")
        assert _hyodo(*flow).exit_code == 0
        assert path.with_name(name).read_text() == f"edit: {number}\n"

    text = '{"z": [1.5, null], "a": {"é": true}, "hooks": {"Stop": [{"hooks": []}]}}'
    path = _write(tmp_path / ".claude/settings.json", text)
    write = ["connect", "claude-code", "--root", tmp_path, "--write", "--yes"]
    assert _hyodo(*write).exit_code == 0
    assert (tmp_path / ".claude/settings.json.bak").read_text() == text
    old, new = json.loads(text), json.loads(path.read_text())
    assert {**new, "hooks": {"Stop": new["hooks"]["Stop"]}} == old
    assert list(new) == ["a", "hooks", "z"]
    before = _files(tmp_path)
    assert _hyodo(*write).exit_code == 0
    after = _files(tmp_path)
    record = ".hyodo/connect.json"
    states = [json.loads(files.pop(record)) for files in (before, after)]
    assert before == after
    times = [state["targets"]["claude-code"].pop("written_at") for state in states]
    assert states[0] == states[1]
    assert times[0] != times[1]


@claim(
    NOTES,
    "`hyodo inspect` now exits 1 if a `--remote-inventory` file is one of the two manifest files "
    "that it writes.",
    "It exits 2 if `.hyodo` or one of the two files is a symbolic link, or if one of the two is "
    "not a regular file or has a second name (a hard link).",
    "`hyodo inspect` no longer reads the two manifest files that it writes, so they are not in "
    "`files`, in the chunks or in `coverage`.",
    "A symbolic link to one of them is listed under `unreadable`.",
    "`hyodo inspect` now lists a folder that it cannot read, and a named pipe, socket or device, "
    "under `unreadable`, and counts it as expected in `coverage`.",
)
@claim(
    "docs/INSPECT.md",
    "It writes only its two manifest files under `.hyodo/`, and each run writes them again in "
    "place, so their access rules stay.",
    "It never reads them as input, also if they are inside the inspected directory, or if the "
    "disk has another name for them, in other case or another Unicode form.",
    "A link is judged by the folder that it reaches, not by how its text names that folder.",
    "If `.hyodo` or one of the two is a symbolic link, or one of the two is not a regular file or "
    "has a second name (a hard link), nothing is written and the exit is 2.",
    "Two runs with the same options over an unchanged tree produce identical manifests except "
    "`generated_at`.",
    "The two manifests that the runs write do not count as a change.",
    "- A symlink to one of the two manifests that this run writes is not followed. It is listed "
    "under `unreadable` with reason `symlink_to_manifest`.",
    "| A `--remote-inventory` file cannot be read, is malformed, has the wrong schema, or is one "
    "of the two manifests | 1 |",
    "| The `--report` value is not `md` or `json` | 1 |",
    "A folder that cannot be listed is one entry with reason `directory_read_error:<Error>`, "
    "because the files in it are unknown.",
    "A named pipe, a socket or a device is not opened and has the reason `not_a_regular_file`.",
    "and every entry whose name starts with `.git`, such as `.github` and `.gitignore`",
)
def inspect_files(tmp_path: Path) -> None:
    if os.name != "posix":
        pytest.skip("POSIX links, pipes and modes")
    names = ("folder-manifest.json", "chunks-manifest.json")
    for number, name in enumerate((*names, ".")):
        root = tmp_path / f"r{number}"
        _write(root / "a.txt", "a\n")
        own = root / ".hyodo" / name
        assert _hyodo("inspect", root, "--root", root).exit_code == 0
        if name != ".":
            args = ["inspect", root, "--root", root, "--remote-inventory", own]
            before = own.read_bytes()
            assert _hyodo(*args).exit_code == 1
            assert own.read_bytes() == before
            own.unlink()
            for kind in ("link", "folder", "second name"):
                target = _write(tmp_path / f"target{number}", "keep")
                if kind == "folder":
                    own.mkdir()
                else:
                    own.symlink_to(target) if kind == "link" else own.hardlink_to(target)
                before = _files(root)
                assert _hyodo("inspect", root, "--root", root).exit_code == 2
                assert _files(root) == before
                assert target.read_text() == "keep"
                own.rmdir() if kind == "folder" else own.unlink()
        else:
            (root / ".hyodo").rename(tmp_path / "moved")
            (root / ".hyodo").symlink_to(tmp_path / "moved")
            before = _files(tmp_path / "moved")
            assert _hyodo("inspect", root, "--root", root).exit_code == 2
            assert _files(tmp_path / "moved") == before

    root = tmp_path / "again"
    _write(root / "a.txt", "a\n")
    (root / "link").symlink_to(".hyodo/" + names[0])
    assert _hyodo("inspect", root, "--root", root, "--report", "other").exit_code == 1
    seen = []
    for number in range(3):
        assert _hyodo("inspect", root, "--root", root).exit_code == 0
        made = [json.loads((root / ".hyodo" / name).read_text()) for name in names]
        assert made[0].pop("generated_at")
        seen.append(made)
        for name in names if number == 0 else ():
            (root / ".hyodo" / name).chmod(0o600)
    assert seen[0] == seen[1] == seen[2]
    assert [row["path"] for row in seen[0][0]["files"]] == ["a.txt"]
    assert seen[0][0]["unreadable"] == [{"path": "link", "reason": "symlink_to_manifest"}]
    assert {(root / ".hyodo" / name).stat().st_mode & 0o777 for name in names} == {0o600}

    with tempfile.TemporaryDirectory(dir="/tmp" if sys.platform == "darwin" else None) as short:
        root = Path(short)  # a socket path must be short
        _write(root / "a.txt", "a\n")
        _write(root / ".gitignore", "x\n")
        _write(root / ".github/x.yml", "x\n")
        os.mkfifo(root / "pipe")
        try:
            with socket.socket(socket.AF_UNIX) as made:
                made.bind(str(root / "sock"))
        except PermissionError:
            os.mkfifo(root / "sock")  # a sandbox can refuse sockets
        _write(root / "closed/b.txt", "b\n")
        (root / "closed").chmod(0)
        try:
            assert _hyodo("inspect", root, "--root", root).exit_code == 0
        finally:
            (root / "closed").chmod(0o755)
        manifest = json.loads((root / ".hyodo" / names[0]).read_text())
        reasons = {row["path"]: row["reason"] for row in manifest["unreadable"]}
        wanted = {"pipe": "not_a_regular_file", "sock": "not_a_regular_file"}
        if os.geteuid() != 0:
            wanted["closed"] = "directory_read_error:PermissionError"
            assert manifest["coverage"] == [1, 4]
        assert reasons == wanted


@claim(
    NOTES,
    "`hyodo connect --status` now exits 2 if its own record cannot be read, is damaged or has an "
    "unsupported schema.",
)
def connect_status(tmp_path: Path) -> None:
    record = tmp_path / ".hyodo/connect.json"
    status = ["connect", "--status", "--root", tmp_path]
    for text in (b"\xff", "{", '{"targets": {}}', '{"schema_version": "other", "targets": {}}'):
        _write(record, text)
        assert _hyodo(*status).exit_code == 2, text
    record.unlink()
    record.mkdir()
    assert _hyodo(*status).exit_code == 2


def other_fixes(tmp_path: Path) -> None:
    assert '"mutmut==3.10.0"' in (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    path = _write(
        tmp_path / ".pre-commit-config.yaml", "repos:\n    - repo: local\n      hooks: []\n"
    )
    write = ["connect", "pre-commit", "--root", tmp_path, "--write", "--yes"]
    assert _hyodo(*write).exit_code == 0
    assert "\n    - repo: https://github.com/lofibrainwav/HyoDo\n" in path.read_text()
    config = _write(tmp_path / "home/.codex/config.toml", b"# mine\r\n[a]\r\nb = 1\r\n")
    codex = ["mcp", "config", "codex", "--root", tmp_path, "--write"]
    for file, command in ((config, codex), (path, write)):
        _write(file, file.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
        assert _hyodo(*command, HOME=str(tmp_path / "home")).exit_code == 0
        text = file.read_bytes()
        assert text.count(b"\r\n") == text.count(b"\n") > 3


def test_every_other_sentence_has_a_check() -> None:
    notes = (ROOT / NOTES).read_text(encoding="utf-8")
    log = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8").split("## [5.0.0]")[1]
    fixed = log.split("### Added")[1].split("### Evidence")[0]
    parts = [notes.split("## Intent")[1].split("This is a major release")[0]]
    parts += [part.split("\n### ")[0] for part in re.split(r"(?m)^- ", fixed)[1:]]
    found = {s for part in parts for s in re.split(r"(?<=[.]) (?=[A-Z`]|4\.24\.3 )", _flat(part))}
    found = {
        s for s in found if not s.startswith(("4.24.3 ", "See the [rule list]", "The [rule list]"))
    }
    assert found - set(RUN_BY) - NOT_RUN == set()
    assert set(RUN_BY) - found == set()
    for name in RUN_BY.values():
        file, _, test = name.rpartition("::")
        text = (Path(__file__).with_name(file) if file else Path(__file__)).read_text(
            encoding="utf-8"
        )
        assert f"\ndef {test}(" in text, name


def test_the_other_fixes(tmp_path: Path) -> None:
    other_fixes(tmp_path)


@pytest.mark.parametrize(
    "check", list(dict.fromkeys(c for _, _, c in CLAIMS)), ids=lambda c: c.__name__
)
def test_a_public_sentence_does_what_it_says(
    check: Callable[..., None], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("HYODO_AUDIENCE", raising=False)
    monkeypatch.chdir(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    for doc, sentences, claimed in CLAIMS:
        if claimed is check:
            text = _flat((ROOT / doc).read_text(encoding="utf-8"))
            assert [s for s in sentences if s not in text] == [], doc
    check(work)


def test_dependency_lists_name_every_runtime_dependency() -> None:
    listed = (ROOT / "pyproject.toml").read_text().split("\ndependencies = [")[1].split("\n]")[0]
    names = re.findall(r'(?m)^    "([A-Za-z]+)', listed)
    assert len(names) == 6
    for doc in ("SECURITY.md", "docs/SECURITY_SURFACE.md", "docs/PROVIDER_PROOF.md"):
        text = (ROOT / doc).read_text(encoding="utf-8")
        assert [name for name in names if name not in text] == [], doc


def test_every_breaking_change_has_a_check() -> None:
    text = (ROOT / NOTES).read_text(encoding="utf-8")
    listed = text.split("can affect existing automation:")[1].split("\nThe first change")[0]
    assert _flat(listed) in _flat((ROOT / "CHANGELOG.md").read_text(encoding="utf-8"))
    found: set[str] = set()
    for item in re.split(r"(?m)^- ", listed)[1:]:
        found.update(re.split(r"(?<=[.;]) (?=[A-Z`]|4\.24\.3 )", _flat(item)))
    found = {sentence for sentence in found if not sentence.startswith("4.24.3 ")}
    claimed = {s for doc, sentences, _ in CLAIMS if doc == NOTES for s in sentences}
    assert found - claimed - NOT_RUN == set()
    assert claimed - found == set()
