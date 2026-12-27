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

from hyodo.cli.main import app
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
    "`NaN`, `Infinity` and a number that is too big for a float are not JSON values and are "
    "refused in the same way.",
    "`hyodo admission record` already refused them, and its reason now says that they are not JSON.",
)
def unusable_input(tmp_path: Path) -> None:
    _policy(tmp_path, 'allowed_tools = ["Bash"]')
    good = _payload("claude-code", tmp_path)
    bad = ["[" * 100_000, '{"a": ' + "9" * 5000 + "}", '{"a": "\\ud800"}']
    bad += [good[:-1] + f', "x": {value}}}' for value in ("NaN", "Infinity", "-Infinity", "1e999")]
    for text in bad:
        path = _write(tmp_path / "input.json", text)
        for command in (["policy", "check"], ["event", "validate"], ["event", "record"]):
            result = _hyodo(*command, "--file", path, "--json")
            assert result.exit_code == 2, (command, text[:60])
            assert "invalid_json" in result.stdout
        for host in BEFORE:
            native = [] if host == "claude-code" else ["--native-response"]
            assert _check(host, tmp_path, *native, stdin=text).exit_code == 2, (host, text[:60])
        if text not in bad[:3]:
            result = _hyodo("admission", "record", "--stdin", "--json", stdin=text)
            said = "not a JSON value" in result.stdout or "a number is too big" in result.stdout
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
    "With `max_steps`, the decision is then `UNOBSERVED`.",
    "At trust level 2 and higher, so is the decision for an action that needs `ASK` at level 1.",
    "If each line is still a JSON object, `hyodo event record --policy` adds its row with this "
    "decision and exits 2.",
    "In shadow mode it exits 0 and gives the reason on stderr.",
)
def damaged_ledger(tmp_path: Path) -> None:
    path = _write(tmp_path / "event.json", json.dumps(EVENT))
    ledger = tmp_path / ".hyodo/agent-events.jsonl"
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
    "`hyodo safe --strict` can now exit 1 on commands that 4.24.3 did not report, such as "
    '`git push -f origin main`, `rm -rf "$HOME"`, and `TRUNCATE TABLE`.',
    "Commands that 4.24.3 blocked are still blocked.",
    "A new form of `git push` or `rm` counts as high only when it is spelled plainly.",
    "With other quotes, a variable or an option that the scan does not know, it is a warning, and "
    "`--strict` exits 0.",
)
@claim(
    "SECURITY.md",
    "With `hyodo safe --strict`, a high-severity finding returns a non-zero exit code.",
    "In both modes, a missing target or a file that cannot be read exits `2`, because the scan is "
    "incomplete.",
)
def safe_exit_codes(tmp_path: Path) -> None:
    blocked = ["git push -f origin main", 'rm -rf "$HOME"', "TRUNCATE TABLE users;"]
    blocked += ["rm -rf /", "git push --force", "git reset --hard", "DROP TABLE users;"]
    blocked += ["chmod 777 x", "DROP DATABASE x;", "DROP SCHEMA x;"]
    warned = ['git push -f origin "main"', "git push -f origin $B", "git push -f -o x origin main"]
    warned += ["git push --new-option -f origin main", "rm -rf '$HOME'", 'rm -rf "$HOME"/"x"']
    for text in blocked + warned:
        path = _write(tmp_path / "x.sh", text + "\n")
        assert _hyodo("safe", path).exit_code == 0
        result = _hyodo("safe", "--strict", "--json", path)
        assert result.exit_code == (1 if text in blocked else 0), text
        levels = [
            row["severity"]
            for row in json.loads(result.stdout)["findings"]
            if row["category"] == "dangerous_command"
        ]
        assert levels == (["high"] if text in blocked else ["medium"]), text
    closed = _write(tmp_path / "closed.sh", "x\n")
    closed.chmod(0)
    for mode in ([], ["--strict"]):
        assert _hyodo("safe", *mode, tmp_path / "missing").exit_code == 2
        if os.name == "posix" and os.geteuid() != 0:
            assert _hyodo("safe", *mode, closed).exit_code == 2


BAD_JSON = ["{", "[]", '{"a": NaN}', '{"a": 1, "a": 2}', '{"a": 1e999}', '{"a": {"b": 1, "b": 1}}']


@claim(
    NOTES,
    "`hyodo connect` with a target, `hyodo mcp config` and `hyodo skills ingest` now exit 2 "
    "before they write anything if an existing JSON or TOML file that they would change cannot be "
    "read or parsed.",
    "A preview exits 2 too.",
    "For `connect` and `mcp config`, a JSON file with `NaN`, or with the same key twice in one "
    "object, is refused too.",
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
    assert _hyodo(*ingest).exit_code == 2
    assert manifest.read_text() == "{"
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
    write = Path.write_text

    def full_disk(path: Path, *args: Any, **kwargs: Any) -> int:
        if path.name == "policy.toml":
            raise OSError(28, "No space left on device")
        return write(path, *args, **kwargs)

    (late / ".hyodo").unlink()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Path, "write_text", full_disk)
        assert _hyodo("connect", "claude-code", "--root", late, "--write", "--yes").exit_code == 2
    assert (late / ".claude/settings.json").exists()


@claim(
    NOTES,
    "`hyodo connect pre-commit` now reads `.pre-commit-config.yaml` with PyYAML, before and after "
    "the change, and exits 2 if anything except the one HyoDo entry would differ.",
    "It also exits 2 for a file that is not valid YAML and for a layout that it cannot extend, "
    "such as `repos: []`.",
    "If the entry between the HyoDo markers was edited or is not alone, it exits 2;",
    "The `rev` line is still rewritten, so a comment on that line is removed.",
    "`PyYAML` is a new runtime dependency.",
)
@claim(
    "docs/CONNECT.md",
    "It must be one block mapping, and `repos` must be a block list, empty, or absent; `repos: []` "
    "and more than 100 nested levels are refused.",
    "If anything except the one HyoDo entry would differ, nothing is written.",
    "Comments and layout are outside this check, and stay because the rest of the text is copied.",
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
    refused = ["repos: []\n", "a: 'b\n", "- a\n", "{repos: []}\n", "a: |\n  b", "a: 1\n---\nb: 1\n"]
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
    "A command that can go on without the file can exit 0.",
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


CODEX_BLOCK = "# hyodo:mcp:begin"


@claim(
    NOTES,
    "`hyodo mcp config codex --write` now exits 2 if the file already has a `hyodo` server that "
    "HyoDo did not write, or if the entry between the HyoDo markers was edited.",
)
@claim(
    "docs/ONBOARDING.md",
    "An existing file gets a `.bak` alongside it when `--write` changes it and it has no `hyodo` "
    "entry yet.",
    "A JSON `hyodo` entry that is not as HyoDo wrote it is replaced after such a backup.",
    "An edited entry in the `codex` file is refused instead.",
    "While the entry is as HyoDo wrote it, a later write makes no backup.",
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
    _write(path, written.replace(str(tmp_path.resolve()), "/another/root"))
    assert _hyodo(*config, tmp_path).exit_code == 0
    assert not backup.exists()
    edited = written.replace('"command": "hyodo"', '"command": "/my/hyodo"')
    assert edited != written
    _write(path, edited)
    assert _hyodo(*config, tmp_path).exit_code == 0
    assert (path.read_text(), backup.read_text()) == (written, edited)


@claim(
    "docs/CONNECT.md",
    "Every file HyoDo did not create itself gets a `.bak` alongside it on its first write; "
    "everything HyoDo does not own in that file (other hooks, other pre-commit repos, other keys) "
    "keeps its value.",
    "In a JSON file the keys are sorted and the layout is new.",
    "Running `--write` twice with no other change makes no further edits to these files; only the "
    "`written_at` time in `.hyodo/connect.json` changes.",
)
def connect_writes(tmp_path: Path) -> None:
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
    "not a regular file.",
    "`hyodo inspect` now lists a folder that it cannot read, and a named pipe, socket or device, "
    "under `unreadable`, and counts it as expected in `coverage`.",
)
@claim(
    "docs/INSPECT.md",
    "If `.hyodo` or one of the two is a symbolic link, or one of the two is not a regular file, "
    "nothing is written and the exit is 2.",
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
            for kind in ("link", "folder"):
                target = _write(tmp_path / f"target{number}", "keep")
                own.symlink_to(target) if kind == "link" else own.mkdir()
                before = _files(root)
                assert _hyodo("inspect", root, "--root", root).exit_code == 2
                assert _files(root) == before
                assert target.read_text() == "keep"
                own.unlink() if kind == "link" else own.rmdir()
        else:
            (root / ".hyodo").rename(tmp_path / "moved")
            (root / ".hyodo").symlink_to(tmp_path / "moved")
            before = _files(tmp_path / "moved")
            assert _hyodo("inspect", root, "--root", root).exit_code == 2
            assert _files(tmp_path / "moved") == before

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
    assert (claimed | NOT_RUN) - found == set()
