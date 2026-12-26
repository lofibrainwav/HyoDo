"""Input that Python cannot parse is UNOBSERVED, never an uncaught exception.

A crashed gate exits 1. A host can read that as a hook failure and run the
action, so each JSON reader on the gate path must handle every parse failure.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hyodo import events, merge_receipt
from hyodo.cli import main as cli

ROOT = Path(__file__).resolve().parents[1]
UNPARSEABLE = {
    "syntax": b"{",
    "nested_too_deeply": b"[" * 100_000,
    "integer_too_long": b'{"a": ' + b"9" * 5_000 + b"}",
    "not_utf8": b"\xff\xfe{",
    "lone_surrogate": b'{"a": "\\ud800"}',
}
SCORE = [
    "--truth",
    "0.9",
    "--goodness",
    "0.9",
    "--beauty",
    "0.9",
    "--benevolence",
    "0.9",
    "--hyo",
    "0.9",
]


@pytest.fixture(params=sorted(UNPARSEABLE))
def bad_file(request: pytest.FixtureRequest, tmp_path: Path) -> Path:
    path = tmp_path / "input.json"
    path.write_bytes(UNPARSEABLE[request.param])
    return path


def _run(*args: object):
    result = CliRunner().invoke(cli.app, [str(arg) for arg in args])
    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    return result


@pytest.mark.parametrize("hook", [None, "claude-code", "cursor", "codex"])
@pytest.mark.parametrize("shadow", [False, True])
def test_gate_commands_report_unparseable_input(
    bad_file: Path, tmp_path: Path, hook: str | None, shadow: bool
) -> None:
    policy = tmp_path / "policy.toml"
    options = ["--file", bad_file, "--root", tmp_path, "--json"]
    options += ["--hook", hook] if hook else []
    options += ["--shadow"] if shadow else []
    expected = 0 if shadow else 2

    assert _run("policy", "check", *options).exit_code == expected
    recorded = _run("event", "record", *options, "--policy", policy)
    assert recorded.exit_code == expected
    assert ("[SHADOW, not blocking]" in recorded.stderr) is shadow
    assert not (tmp_path / events.AGENT_EVENTS_RELATIVE_PATH).exists()


def test_event_validate_and_score_report_unparseable_input(bad_file: Path) -> None:
    assert _run("event", "validate", "--file", bad_file, "--json").exit_code == 2

    scored = _run("score", *SCORE, "--yeong-evidence", bad_file, "--subject-sha", "a" * 40)
    assert scored.exit_code == 0
    assert "UNOBSERVED" in scored.stdout


def test_invalid_event_is_not_blocking_in_shadow_mode(tmp_path: Path) -> None:
    path = tmp_path / "event.json"
    path.write_text("{}", encoding="utf-8")
    options = ["--file", path, "--root", tmp_path, "--policy", tmp_path / "policy.toml"]

    assert _run("event", "record", *options).exit_code == 1
    shadow = _run("event", "record", *options, "--shadow")
    assert shadow.exit_code == 0
    assert "[SHADOW, not blocking]" in shadow.stderr


@pytest.mark.parametrize("cwd", ["\x00", "a" * 70_000])
@pytest.mark.parametrize("hook", ["claude-code", "cursor", "codex"])
@pytest.mark.parametrize("shadow", [False, True])
def test_unusable_cwd_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cwd: str, hook: str, shadow: bool
) -> None:
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "event.json"
    payload = {
        "session_id": "s",
        "conversation_id": "s",
        "tool_use_id": "t",
        "hook_event_name": "preToolUse" if hook == "cursor" else "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": "ls"},
        "cwd": cwd,
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    options = ["--file", path, "--hook", hook, "--json", *(["--shadow"] if shadow else [])]

    assert _run("policy", "check", *options).exit_code == (0 if shadow else 2)
    recorded = _run("event", "record", *options, "--policy", tmp_path / "policy.toml")
    assert recorded.exit_code == (0 if shadow else 2)


def test_unresolved_edge_is_not_blocking_in_shadow_mode(tmp_path: Path) -> None:
    path = tmp_path / "event.json"
    payload = {
        "session_id": "s",
        "tool_use_id": "t",
        "hook_event_name": "PostToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": "ls"},
        "turn_id": "u",
        "cwd": str(tmp_path),
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    policy = tmp_path / "policy.toml"
    policy.write_text('schema = "hyodo.policy/v1"\nallowed_tools = ["Bash"]\n', encoding="utf-8")
    options = ["--file", path, "--root", tmp_path, "--hook", "codex", "--json"]
    options += ["--policy", policy]

    assert _run("event", "record", *options).exit_code == 1
    shadow = _run("event", "record", *options, "--shadow")
    assert shadow.exit_code == 0
    assert "[SHADOW, not blocking]" in shadow.stderr


@pytest.mark.parametrize("command", [("policy", "check"), ("event", "record")])
def test_unsupported_hook_exits_2_before_the_input_is_read(
    bad_file: Path, tmp_path: Path, command: tuple[str, str]
) -> None:
    options = ["--file", bad_file, "--root", tmp_path, "--hook", "other", "--shadow"]
    options += ["--policy", tmp_path / "policy.toml"] if command[0] == "event" else []

    assert _run(*command, *options).exit_code == 2


@pytest.mark.parametrize("kind", ["nested_too_deeply", "integer_too_long"])
def test_ledger_readers_survive_an_unparseable_line(tmp_path: Path, kind: str) -> None:
    line = UNPARSEABLE[kind].decode() + "\n"
    ledger = tmp_path / events.AGENT_EVENTS_RELATIVE_PATH
    ledger.parent.mkdir(parents=True)
    ledger.write_text(line + json.dumps({"run_id": "r"}) + "\n", encoding="utf-8")
    receipts = tmp_path / merge_receipt.MERGE_RECEIPTS_RELATIVE_PATH
    receipts.parent.mkdir(parents=True, exist_ok=True)
    receipts.write_text(line, encoding="utf-8")

    assert events.count_run_events(tmp_path, "r") is None
    assert events.read_agent_events(tmp_path) == ([{"run_id": "r"}], 1)
    assert merge_receipt.read_merge_receipts(tmp_path) == []
    assert not merge_receipt.merge_receipt_ledger_intact(tmp_path)


@pytest.mark.parametrize("line", ["{", "[]", "1"])
def test_damaged_event_ledger_cannot_free_a_step_budget(tmp_path: Path, line: str) -> None:
    ledger = tmp_path / events.AGENT_EVENTS_RELATIVE_PATH
    ledger.parent.mkdir(parents=True)
    policy = ledger.parent / "policy.toml"
    policy.write_text(
        'schema = "hyodo.policy/v1"\nallowed_tools = ["Bash"]\nmax_steps = 2\n', encoding="utf-8"
    )
    path = tmp_path / "event.json"
    payload = {
        "session_id": "r",
        "tool_use_id": "t",
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": "ls"},
        "cwd": str(tmp_path),
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    command = ["policy", "check", "--file", path, "--root", tmp_path, "--hook", "claude-code"]

    ledger.write_text('{"run_id": "r"}\n', encoding="utf-8")
    assert _run(*command).exit_code == 0
    ledger.write_text('{"run_id": "r"}\n' + line + "\n", encoding="utf-8")
    blocked = _run(*command, "--json")
    assert blocked.exit_code == 2
    assert json.loads(blocked.stdout)["decision"] == "UNOBSERVED"


def _receipt(request: int, **changes: object) -> dict[str, object]:
    return {
        "schema": merge_receipt.MERGE_RECEIPT_SCHEMA_VERSION,
        "receipt_kind": "single",
        "request": request,
        "head_sha": f"{request:040x}",
        "base_sha": "b" * 40,
        "lane": "code",
        "paths": [f"src/{request}.py"],
        "checks": [{"name": "ci", "run_id": 1, "conclusion": "success"}],
        "ts": "2026-01-01T00:00:00Z",
        "actor": sorted(merge_receipt.ACTORS)[0],
        **changes,
    }


@pytest.mark.parametrize("field", ["receipt_kind", "lane", "actor", "conclusion", "run_id"])
@pytest.mark.parametrize("value", [[], {}, "\u00b2", "9" * 5_000])
def test_merge_receipt_field_types_are_reported(tmp_path: Path, field: str, value: object) -> None:
    changes: dict[str, object] = {field: value}
    if field in ("conclusion", "run_id"):
        changes = {"checks": [{"name": "ci", "run_id": 1, "conclusion": "success", field: value}]}
    path = tmp_path / "receipt.json"
    path.write_text(json.dumps(_receipt(1, **changes)), encoding="utf-8")
    result = _run("merge-receipt", "validate", "--file", path, "--json")
    assert result.exit_code == 1
    assert json.loads(result.stdout)["ok"] is False

    path.write_text(json.dumps([_receipt(1, **changes), _receipt(2)]), encoding="utf-8")
    plan = _run("merge-receipt", "plan", "--file", path, "--json")
    assert plan.exit_code == 1
    assert json.loads(plan.stdout)["verdict"] == "serial"


@pytest.mark.parametrize("line", ["{", "[]", '{"receipt_id": "mr-1"}'])
def test_damaged_receipt_ledger_has_no_latest_receipt(tmp_path: Path, line: str) -> None:
    ledger = tmp_path / merge_receipt.MERGE_RECEIPTS_RELATIVE_PATH
    ledger.parent.mkdir(parents=True)
    rows = "".join(json.dumps(_receipt(n)) + "\n" for n in (1, 2))
    plan = ["merge-receipt", "plan", "--requests", "1,2", "--root", tmp_path, "--json"]
    verify = ["merge-receipt", "verify", "--request", "1", "--root", tmp_path, "--json"]
    verify += ["--head", f"{1:040x}"]

    ledger.write_text(rows, encoding="utf-8")
    assert (_run(*plan).exit_code, _run(*verify).exit_code) == (0, 0)
    ledger.write_text(rows + line + "\n", encoding="utf-8")
    planned = _run(*plan)
    assert (planned.exit_code, _run(*verify).exit_code) == (1, 2)
    assert json.loads(planned.stdout)["reason"] == "ledger_unobserved"


@pytest.mark.parametrize(
    ("command", "enforced", "shadow"),
    [
        (("policy", "check"), 2, 0),
        (("event", "record", "--policy", "policy.toml"), 2, 0),
        (("event", "validate"), 2, None),
        (("merge-receipt", "validate"), 2, None),
    ],
)
def test_undecodable_stdin_is_reported(
    tmp_path: Path, command: tuple[str, ...], enforced: int, shadow: int | None
) -> None:
    for option, expected in (([], enforced), (["--shadow"], shadow)):
        if expected is None:
            continue
        result = subprocess.run(
            [sys.executable, "-X", "utf8", "-m", "hyodo.cli.main", *command, "--stdin", *option],
            input=b"\xff\xfe{",
            capture_output=True,
            cwd=tmp_path,
            env={**os.environ, "PYTHONIOENCODING": "utf-8:strict", "PYTHONPATH": str(ROOT)},
            check=False,
        )
        assert result.returncode == expected, result.stderr
        assert b"Traceback" not in result.stderr
