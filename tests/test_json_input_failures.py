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

from hyodo import (
    access_ledger,
    admission_observation,
    continuity,
    events,
    friction,
    gates,
    graph_view,
    identity,
    mcp_config,
    merge_receipt,
    orchestration_observation,
    pillars,
    report,
    schema,
    six_lens_runtime,
    skills,
    user_state,
)
from hyodo.cli import main as cli
from hyodo.host_adapters import codex
from hyodo.json_input import append_json_row, parse_json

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


@pytest.mark.parametrize("line", ["{", "[]", "1", "{}", '{"run_id": 7}', '{"run_id": " "}'])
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


def _stored(receipt: dict[str, object]) -> str:
    ok, reasons, normalized = merge_receipt.validate_merge_receipt(receipt)
    assert ok, reasons
    return json.dumps(normalized, ensure_ascii=False)


@pytest.mark.parametrize("line", ["{", "[]", '{"receipt_id": "mr-1"}', json.dumps(_receipt(3))])
def test_damaged_receipt_ledger_has_no_latest_receipt(tmp_path: Path, line: str) -> None:
    ledger = tmp_path / merge_receipt.MERGE_RECEIPTS_RELATIVE_PATH
    ledger.parent.mkdir(parents=True)
    rows = "".join(_stored(_receipt(n)) + "\n" for n in (1, 2))
    plan = ["merge-receipt", "plan", "--requests", "1,2", "--root", tmp_path, "--json"]
    verify = ["merge-receipt", "verify", "--request", "1", "--root", tmp_path, "--json"]
    verify += ["--head", f"{1:040x}"]

    ledger.write_text(rows, encoding="utf-8")
    assert (_run(*plan).exit_code, _run(*verify).exit_code) == (0, 0)
    ledger.write_text(rows + line + "\n", encoding="utf-8")
    planned = _run(*plan)
    assert (planned.exit_code, _run(*verify).exit_code) == (1, 2)
    assert json.loads(planned.stdout)["reason"] == "ledger_unobserved"

    # Reading and writing agree: a ledger that names no latest receipt takes no new one.
    before = ledger.read_bytes()
    recorded = merge_receipt.append_merge_receipt(tmp_path, _receipt(4))
    assert recorded == (False, "ledger_unobserved")
    assert ledger.read_bytes() == before


def test_line_separator_characters_stay_inside_a_stored_row(tmp_path: Path) -> None:
    checks = [{"name": "ci\u2028\x85unit", "run_id": 1, "conclusion": "success"}]
    first = _receipt(1, checks=checks)
    assert merge_receipt.append_merge_receipt(tmp_path, first)[0]
    assert merge_receipt.append_merge_receipt(tmp_path, first)[0]
    assert merge_receipt.append_merge_receipt(tmp_path, _receipt(2))[0]
    assert len(merge_receipt.read_merge_receipts(tmp_path)) == 2

    event = {"event_id": "e\u2028", "run_id": "r"}
    assert events.append_agent_event(tmp_path, event)
    assert events.check_event_id(tmp_path, event) == events.EVENT_ID_DUPLICATE


def test_a_row_without_its_newline_does_not_swallow_the_next(tmp_path: Path) -> None:
    ledger = tmp_path / merge_receipt.MERGE_RECEIPTS_RELATIVE_PATH
    ledger.parent.mkdir(parents=True)
    ledger.write_text(_stored(_receipt(1)), encoding="utf-8")
    assert merge_receipt.append_merge_receipt(tmp_path, _receipt(2))[0]
    assert len(merge_receipt.read_merge_receipts(tmp_path)) == 2


@pytest.mark.parametrize("decision", [[], {}, [["ALLOW"]], 1, "allow"])
@pytest.mark.parametrize("shadow", [False, True])
def test_policy_decision_types_are_reported(tmp_path: Path, decision: object, shadow: bool) -> None:
    event = {
        "schema_version": events.AGENT_EVENT_SCHEMA_VERSION,
        "event_id": "e",
        "run_id": "r",
        "ts": "2026-01-01T00:00:00Z",
        "kind": "tool_call",
        "actor": "agent",
        "step_index": 0,
        "policy": {"decision": decision},
    }
    assert events.validate_event(event)[1] == ["invalid_field:policy.decision"]
    path = tmp_path / "event.json"
    path.write_text(json.dumps(event), encoding="utf-8")
    result = _run("policy", "check", "--file", path, *(["--shadow"] if shadow else []))
    assert (result.exit_code == 0) is shadow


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


@pytest.mark.parametrize("raw", UNPARSEABLE.values(), ids=UNPARSEABLE)
def test_every_file_reader_reports_unparseable_json(tmp_path: Path, raw: bytes) -> None:
    path = tmp_path / "input.json"
    path.write_bytes(raw)
    for relative in (
        access_ledger.ACCESS_LEDGER_PATH,
        orchestration_observation.ORCHESTRATION_OBSERVATIONS_RELATIVE_PATH,
        identity.CONNECT_RELATIVE_PATH,
        friction.FRICTION_STATE_RELATIVE_PATH,
        Path(".hyodo/history.jsonl"),
        Path(".hyodo/eval-runs.jsonl"),
    ):
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw + b"\n")

    assert access_ledger.read_access_log_result(tmp_path).state == "UNOBSERVED"
    assert continuity._read_access_entries(tmp_path) in (([], 1), (None, 0))
    assert orchestration_observation.read_orchestration_observations(tmp_path) == []
    assert identity._connect_identity(tmp_path)["state"] == "UNOBSERVED"
    assert friction.load_friction_state(tmp_path).state == "unobserved"
    assert pillars.collect_yeong_evidence(tmp_path) == {"sources": [], "metrics": {}}
    assert six_lens_runtime._last_history_entry(tmp_path) is None
    assert cli._latest_history_receipt(tmp_path) is None
    assert report._eval_summary(tmp_path) == ("Not measured", None)
    assert graph_view._read_json_object(path) is None
    assert gates.read_json(path) == (None, "invalid")
    assert user_state.read_json(path) == (None, "invalid")
    assert skills.parse_node_retrieval_file(path)[0] is None
    assert schema._load_json(path, kind="payload")[0] is None


@pytest.mark.parametrize("raw", UNPARSEABLE.values(), ids=UNPARSEABLE)
def test_parse_json_raises_one_error_type(raw: bytes) -> None:
    try:
        parse_json(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return
    pytest.fail("unparseable input was accepted")


def test_append_json_row_separates_an_unfinished_row(tmp_path: Path) -> None:
    path = tmp_path / "rows.jsonl"
    append_json_row(path, "1")
    append_json_row(path, "2")
    assert path.read_bytes() == b"1\n2\n"
    path.write_bytes(b"1")
    append_json_row(path, "2")
    assert path.read_bytes() == b"1\n2\n"


def _event(event_id: str, **extra: object) -> dict[str, object]:
    return {
        "schema_version": events.AGENT_EVENT_SCHEMA_VERSION,
        "event_id": event_id,
        "run_id": "r",
        "ts": "2026-01-01T00:00:00Z",
        "kind": "tool_call",
        "actor": "agent",
        "step_index": 0,
        **extra,
    }


def test_an_unfinished_row_survives_the_next_append_in_each_ledger(tmp_path: Path) -> None:
    def observation(number: int) -> dict[str, object]:
        return {
            "schema": orchestration_observation.ORCHESTRATION_OBSERVATION_SCHEMA_VERSION,
            "observation_id": f"o{number}",
            "run_id": "r",
            "event_id": "e",
            "ts": "2026-01-01T00:00:00Z",
            "node_id": "n",
            "execution": "serial",
            "state": "completed",
        }

    def admission(number: int) -> dict[str, object]:
        return {
            "schema": admission_observation.ADMISSION_OBSERVATION_SCHEMA_VERSION,
            "observation_id": f"a{number}",
            "decision_id": "d",
            "run_id": "r",
            "source": "s",
            "ts": "2026-01-01T00:00:00Z",
            "decision": "BLOCK",
            "observed": True,
            "admitted": False,
            "execution_attempted": False,
            "execution_observed": False,
        }

    writers = {
        events.AGENT_EVENTS_RELATIVE_PATH: lambda n: events.append_agent_event(
            tmp_path, _event(f"e{n}")
        ),
        orchestration_observation.ORCHESTRATION_OBSERVATIONS_RELATIVE_PATH: lambda n: (
            orchestration_observation.append_orchestration_observation(tmp_path, observation(n))
        ),
        admission_observation.ADMISSION_OBSERVATIONS_RELATIVE_PATH: lambda n: (
            admission_observation.append_admission_observation(tmp_path, admission(n))
        ),
    }
    for relative, write in writers.items():
        assert write(1)
        path = tmp_path / relative
        path.write_bytes(path.read_bytes().rstrip(b"\n"))
        assert write(2)
        rows = path.read_text(encoding="utf-8").split("\n")
        assert len([json.loads(row) for row in rows if row]) == 2, relative
    assert events.count_run_events(tmp_path, "r") == 2


def test_a_stored_receipt_with_a_null_id_is_not_intact(tmp_path: Path) -> None:
    ledger = tmp_path / merge_receipt.MERGE_RECEIPTS_RELATIVE_PATH
    ledger.parent.mkdir(parents=True)
    ledger.write_text(json.dumps({**_receipt(1), "receipt_id": None}) + "\n", encoding="utf-8")
    assert not merge_receipt.merge_receipt_ledger_intact(tmp_path)
    assert merge_receipt.append_merge_receipt(tmp_path, _receipt(2)) == (
        False,
        "ledger_unobserved",
    )


def test_codex_prompt_lookup_reports_a_stored_lone_surrogate(tmp_path: Path) -> None:
    ledger = tmp_path / events.AGENT_EVENTS_RELATIVE_PATH
    ledger.parent.mkdir(parents=True)
    event = _event("codex:UserPromptSubmit:r:t", kind="prompt", actor="human")
    ledger.write_text(json.dumps(event) + "\n", encoding="utf-8")
    assert codex._recorded_prompt_id(tmp_path, "r", "t") == event["event_id"]
    event["io"] = {"input_text": "\ud800"}
    ledger.write_text(json.dumps(event) + "\n", encoding="utf-8")
    assert codex._recorded_prompt_id(tmp_path, "r", "t") is None


UNREADABLE_FILES = {
    "syntax": b"{",
    "nested_too_deeply": b"[" * 200_000 + b"]" * 200_000,
    "integer_too_long": b'{"a": ' + b"9" * 5_000 + b"}",
    "not_utf8": b'{"a": "\xff"}',
    "not_an_object": b"[1]",
}


@pytest.mark.parametrize("content", UNREADABLE_FILES.values(), ids=UNREADABLE_FILES)
@pytest.mark.parametrize("write", [False, True])
@pytest.mark.parametrize("name", [".claude/settings.json", ".hyodo/connect.json"])
def test_connect_does_not_replace_a_file_it_cannot_read(
    tmp_path: Path, name: str, write: bool, content: bytes
) -> None:
    path = tmp_path / name
    path.parent.mkdir(parents=True)
    path.write_bytes(content)
    (tmp_path / ".hyodo").mkdir(exist_ok=True)
    (tmp_path / ".hyodo" / "policy.toml").write_text("schema_version = 1\n", encoding="utf-8")
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    args = ["connect", "claude-code", "--root", str(tmp_path), "--json"]
    result = CliRunner().invoke(cli.app, [*args, *(["--write", "--yes"] if write else [])])
    assert result.exit_code == 2, result.output
    assert json.loads(result.stdout)["status"] == "error"
    assert {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == before


@pytest.mark.parametrize("write", [False, True])
def test_connect_does_not_replace_a_policy_it_cannot_read(tmp_path: Path, write: bool) -> None:
    policy = tmp_path / ".hyodo" / "policy.toml"
    policy.parent.mkdir()
    policy.write_bytes(b"# \xff\nmax_steps = 1\n")
    args = ["connect", "claude-code", "--root", str(tmp_path), "--json"]
    result = CliRunner().invoke(cli.app, [*args, *(["--write", "--yes"] if write else [])])
    assert result.exit_code == 2, result.output
    assert policy.read_bytes() == b"# \xff\nmax_steps = 1\n"
    assert not (tmp_path / ".claude").exists()


@pytest.mark.parametrize(
    "content",
    [*UNREADABLE_FILES.values(), b"{}", b'{"targets": []}', b'{"targets": {"claude-code": {}}}'],
)
def test_connect_status_reports_a_damaged_record(tmp_path: Path, content: bytes) -> None:
    record = tmp_path / ".hyodo" / "connect.json"
    record.parent.mkdir()
    record.write_bytes(content)
    result = CliRunner().invoke(cli.app, ["connect", "--status", "--root", str(tmp_path), "--json"])
    assert result.exit_code == 2, result.output
    payload = json.loads(result.stdout)
    assert payload["drift"] is True
    assert payload["targets"][0]["reason"] == "unreadable"


def test_connect_status_reports_a_written_file_that_is_not_utf8(tmp_path: Path) -> None:
    args = ["connect", "claude-code", "--root", str(tmp_path), "--write", "--yes", "--json"]
    assert CliRunner().invoke(cli.app, args).exit_code == 0
    (tmp_path / ".claude" / "settings.json").write_bytes(b"\xff")
    result = CliRunner().invoke(cli.app, ["connect", "--status", "--root", str(tmp_path), "--json"])
    assert result.exit_code == 2, result.output
    reasons = {row["path"]: row["reason"] for row in json.loads(result.stdout)["targets"]}
    assert reasons[str(Path(".claude/settings.json"))] == "unreadable"


@pytest.mark.parametrize("content", UNREADABLE_FILES.values(), ids=UNREADABLE_FILES)
@pytest.mark.parametrize("write", [False, True])
def test_mcp_config_does_not_replace_a_file_it_cannot_read(
    tmp_path: Path, write: bool, content: bytes
) -> None:
    path = tmp_path / ".mcp.json"
    path.write_bytes(content)
    args = ["mcp", "config", "claude-code", "--root", str(tmp_path), "--json"]
    result = CliRunner().invoke(cli.app, [*args, *(["--write"] if write else [])])
    assert result.exit_code == 2, result.output
    assert json.loads(result.stdout)["reasons"] == ["config_error"]
    assert path.read_bytes() == content
    assert not (tmp_path / ".mcp.json.bak").exists()


@pytest.mark.parametrize("content", UNREADABLE_FILES.values(), ids=UNREADABLE_FILES)
def test_skill_ingest_does_not_replace_a_manifest_it_cannot_read(
    tmp_path: Path, content: bytes
) -> None:
    manifest = tmp_path / ".hyodo" / "skills" / "manifest.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_bytes(content)
    skill = tmp_path / "SKILL.md"
    skill.write_text("# TDD\n## Rules\n- require file: app.py\n", encoding="utf-8")
    args = ["skills", "ingest", str(skill), "--root", str(tmp_path), "--yes", "--json"]
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 2, result.output
    assert json.loads(result.stdout)["reasons"] == ["manifest_malformed"]
    assert manifest.read_bytes() == content


@pytest.mark.parametrize(
    "data",
    [
        '{"a": "\udcff"}',
        b'{"a": "\xff"}',
        '{"a": "\ud800"}'.encode("utf-16-le", "surrogatepass"),
        '{"a": "\ud800"}'.encode("utf-32-le", "surrogatepass"),
    ],
)
def test_parse_json_refuses_raw_surrogates_and_undecodable_bytes(data: str | bytes) -> None:
    with pytest.raises(json.JSONDecodeError):
        parse_json(data)


def test_parse_json_accepts_each_json_encoding() -> None:
    for encoding in ("utf-8", "utf-8-sig", "utf-16", "utf-32-be"):
        assert parse_json('{"a": "\u00e9"}'.encode(encoding)) == {"a": "\u00e9"}


@pytest.mark.parametrize("command", [["event", "validate"], ["policy", "check"]])
def test_undecodable_bytes_on_standard_input_are_invalid_json(command: list[str]) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "hyodo.cli.main", *command, "--stdin", "--json"],
        input=b'{"a": "\xff"}',
        capture_output=True,
        env={**os.environ, "PYTHONIOENCODING": "utf-8:surrogateescape"},
        check=False,
    )
    assert result.returncode == 2, result.stdout
    assert b"invalid_json" in result.stdout


def test_event_record_help_does_not_promise_a_host_response() -> None:
    result = CliRunner().invoke(cli.app, ["event", "record", "--help"])
    assert "Emit the host-native" not in result.output
    assert "Ignored" in result.output


def _files(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize(
    "name", [".claude/settings.json", ".hyodo/policy.toml", ".hyodo/connect.json"]
)
def test_connect_writes_nothing_when_a_directory_is_in_the_way(tmp_path: Path, name: str) -> None:
    (tmp_path / ".hyodo").mkdir()
    (tmp_path / ".hyodo" / "policy.toml").write_text("# mine\n", encoding="utf-8")
    if name == ".hyodo/policy.toml":
        (tmp_path / name).unlink()
    (tmp_path / name).mkdir(parents=True)
    before = _files(tmp_path)
    args = ["connect", "claude-code", "--root", str(tmp_path), "--write", "--yes", "--json"]
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 2, result.output
    assert _files(tmp_path) == before


@pytest.mark.parametrize("kind", ["directory", "newer_schema"])
def test_connect_status_reports_a_record_that_it_does_not_support(
    tmp_path: Path, kind: str
) -> None:
    record = tmp_path / ".hyodo" / "connect.json"
    if kind == "directory":
        record.mkdir(parents=True)
    else:
        record.parent.mkdir()
        record.write_text('{"schema_version": "hyodo.connect/v2", "targets": {}}')
    args = ["connect", "--status", "--root", str(tmp_path), "--json"]
    assert CliRunner().invoke(cli.app, args).exit_code == 2


@pytest.mark.parametrize("content", ['{"hooks": []}', '{"hooks": {"PreToolUse": {"a": 1}}}'])
def test_connect_does_not_discard_hooks_of_an_unexpected_type(tmp_path: Path, content: str) -> None:
    path = tmp_path / ".claude" / "settings.json"
    path.parent.mkdir()
    path.write_text(content)
    before = _files(tmp_path)
    args = ["connect", "claude-code", "--root", str(tmp_path), "--write", "--yes", "--json"]
    assert CliRunner().invoke(cli.app, args).exit_code == 2
    assert _files(tmp_path) == before


def test_mcp_config_does_not_discard_servers_of_an_unexpected_type(tmp_path: Path) -> None:
    (tmp_path / ".mcp.json").write_text('{"mcpServers": ["mine"]}')
    args = ["mcp", "config", "claude-code", "--root", str(tmp_path), "--write", "--json"]
    assert CliRunner().invoke(cli.app, args).exit_code == 2
    assert (tmp_path / ".mcp.json").read_text() == '{"mcpServers": ["mine"]}'


@pytest.mark.parametrize("content", ["[broken", '[mcp_servers.hyodo]\ncommand = "mine"\n'])
def test_codex_config_is_kept_if_the_result_would_not_be_toml(tmp_path: Path, content: str) -> None:
    path = tmp_path / ".codex" / "config.toml"
    path.parent.mkdir()
    path.write_text(content)
    with pytest.raises(OSError, match=r"config\.toml"):
        mcp_config.write_host("codex", tmp_path, home=tmp_path)
    assert path.read_text() == content


@pytest.mark.parametrize("node", [False, True])
def test_a_refused_skill_ingest_writes_no_ledger_row(tmp_path: Path, node: bool) -> None:
    manifest = tmp_path / ".hyodo" / "skills" / "manifest.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text('{"schema": "hyodo.skills-manifest/v1", "skills": [1]}')
    source = tmp_path / "source"
    if node:
        payload = {"schema": skills.NODE_RETRIEVAL_SCHEMA, "node": "n", "retrieved": []}
        source.write_text(json.dumps(payload))
    else:
        source.write_text("# TDD\n## Rules\n- require file: app.py\n")
    before = _files(tmp_path)
    args = ["skills", "ingest", *(["--from-node"] if node else []), str(source)]
    result = CliRunner().invoke(cli.app, [*args, "--root", str(tmp_path), "--yes", "--json"])
    assert result.exit_code == 2, result.output
    assert json.loads(result.stdout)["reasons"] == ["manifest_malformed"]
    assert _files(tmp_path) == before


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs named pipes")
@pytest.mark.parametrize(
    ("name", "command"),
    [
        (".claude/settings.json", ["connect", "claude-code"]),
        (".hyodo/policy.toml", ["connect", "claude-code"]),
        (".hyodo/connect.json", ["connect", "--status"]),
        (".mcp.json", ["mcp", "config", "claude-code"]),
        (".hyodo/skills/manifest.json", ["skills", "lens"]),
    ],
)
def test_a_named_pipe_is_refused_and_does_not_block(
    tmp_path: Path, name: str, command: list[str]
) -> None:
    pipe = tmp_path / name
    pipe.parent.mkdir(parents=True, exist_ok=True)
    os.mkfifo(pipe)
    result = subprocess.run(
        [sys.executable, "-m", "hyodo.cli.main", *command, "--root", str(tmp_path), "--json"],
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 2, result.stdout


@pytest.mark.parametrize("target", ["claude-code", "pre-commit", "github-actions"])
@pytest.mark.parametrize("write", [False, True])
def test_a_damaged_connect_record_stops_the_preview_and_the_write(
    tmp_path: Path, target: str, write: bool
) -> None:
    (tmp_path / ".hyodo").mkdir()
    (tmp_path / ".hyodo" / "connect.json").write_text("{")
    before = _files(tmp_path)
    args = ["connect", target, "--root", str(tmp_path), "--json"]
    result = CliRunner().invoke(cli.app, [*args, *(["--write", "--yes"] if write else [])])
    assert result.exit_code == 2, result.output
    assert _files(tmp_path) == before
