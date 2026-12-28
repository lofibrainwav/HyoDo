"""Native wrapper failures are explicit; shadow output carries no authority.

These tests exercise the HyoDo CLI and serializers. They do not run an
installed host or prove how a host enforces startup failures or timeouts.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hyodo.cli import main as cli
from hyodo.host_adapters.codex import map_codex_hook_payload
from hyodo.host_adapters.codex_response import map_codex_permission_response
from hyodo.host_adapters.cursor import map_cursor_hook_payload
from hyodo.host_adapters.cursor_response import map_cursor_permission_response
from hyodo.policy import PolicyDecision


def _payload(host: str, **changes: object) -> dict[str, object]:
    return {
        "session_id": "native-contract-run",
        "conversation_id": "native-contract-run",
        "tool_use_id": "tool-1",
        "hook_event_name": "preToolUse" if host == "cursor" else "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": "printf safe"},
        **changes,
    }


def _invoke(root: Path, host: str, raw: str, *, shadow: bool = False, native: bool = True):
    args = ["policy", "check", "--stdin", "--hook", host, "--root", str(root), "--json"]
    if native and host != "claude-code":
        args.append("--native-response")
    if shadow:
        args.append("--shadow")
    return CliRunner().invoke(cli.app, args, input=raw)


def _assert_shadow_message(output: dict[str, object], host: str, decision: str) -> None:
    # Assert the complete allowed surface, so a future permission, rewrite,
    # continue, or legacy decision field cannot slip back into shadow output.
    expected_keys = {"systemMessage"} if host == "codex" else {"user_message", "agent_message"}
    assert set(output) == expected_keys
    for message in output.values():
        assert isinstance(message, str)
        assert "[SHADOW, not blocking]" in message
        assert decision in message


@pytest.mark.parametrize("host", ["codex", "cursor"])
@pytest.mark.parametrize("event_name", [None, [], {}, 0, False])
def test_native_event_name_types_are_unobserved_not_exceptions(
    tmp_path: Path, host: str, event_name: object
) -> None:
    mapper = map_codex_hook_payload if host == "codex" else map_cursor_hook_payload
    mapped, error = mapper(_payload(host, hook_event_name=event_name), tmp_path)
    assert mapped is None
    assert error == "invalid_field:hook_event_name"


@pytest.mark.parametrize("host", ["codex", "cursor", "claude-code"])
@pytest.mark.parametrize("shadow", [False, True])
@pytest.mark.parametrize(
    "case",
    [
        "invalid_json",
        "empty",
        "null",
        "list",
        "string",
        "empty_object",
        "event_list",
        "event_object",
    ],
)
def test_native_input_failures_have_an_explicit_non_authorizing_result(
    tmp_path: Path, host: str, shadow: bool, case: str
) -> None:
    inputs = {
        "invalid_json": "{",
        "empty": "",
        "null": "null",
        "list": "[]",
        "string": '"input"',
        "empty_object": "{}",
        "event_list": json.dumps(_payload(host, hook_event_name=[])),
        "event_object": json.dumps(_payload(host, hook_event_name={})),
    }
    result = _invoke(tmp_path, host, inputs[case], shadow=shadow)
    assert result.exit_code == (0 if shadow else 2), result.output
    assert not isinstance(result.exception, (TypeError, ValueError))
    assert "HYODO UNOBSERVED:" in result.stderr
    output = json.loads(result.stdout)
    if shadow and host != "claude-code":
        _assert_shadow_message(output, host, "UNOBSERVED")
    else:
        assert output["decision"] == "UNOBSERVED"
        assert output["reason"]
        assert output["exit_code"] == result.exit_code
        assert output["shadow"] is shadow
    assert not (tmp_path / ".hyodo" / "agent-events.jsonl").exists()


@pytest.mark.parametrize("host", ["codex", "cursor"])
@pytest.mark.parametrize("decision", ["ALLOW", "DENY", "ASK", "UNOBSERVED"])
def test_native_shadow_is_an_observation_and_never_a_permission(
    tmp_path: Path, host: str, decision: str
) -> None:
    policies = {
        "ALLOW": 'allowed_tools = ["Bash"]',
        "DENY": 'allowed_tools = ["Read"]',
        "ASK": 'ask_tools = ["Bash"]',
    }
    if decision in policies:
        policy = tmp_path / ".hyodo" / "policy.toml"
        policy.parent.mkdir()
        policy.write_text('schema = "hyodo.policy/v1"\n' + policies[decision] + "\n")
    result = _invoke(tmp_path, host, json.dumps(_payload(host)), shadow=True)
    assert result.exit_code == 0, result.output
    _assert_shadow_message(json.loads(result.stdout), host, decision)


@pytest.mark.parametrize("host", ["codex", "cursor"])
@pytest.mark.parametrize("shadow", [False, True])
def test_post_event_cannot_become_a_native_permission_response(
    tmp_path: Path, host: str, shadow: bool
) -> None:
    event_name = "postToolUse" if host == "cursor" else "PostToolUse"
    result = _invoke(
        tmp_path,
        host,
        json.dumps(_payload(host, hook_event_name=event_name)),
        shadow=shadow,
    )
    assert result.exit_code == (0 if shadow else 2), result.output
    assert "unsupported_native_permission_event" in result.stderr
    output = json.loads(result.stdout)
    if shadow:
        _assert_shadow_message(output, host, "UNOBSERVED")
    else:
        assert output["decision"] == "UNOBSERVED"
        assert output["reason"] == "unsupported_native_permission_event"


@pytest.mark.parametrize("host", ["codex", "cursor", "claude-code"])
@pytest.mark.parametrize("shadow", [False, True])
def test_canonical_validation_failure_keeps_the_hook_error_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: str, shadow: bool
) -> None:
    monkeypatch.setattr(cli, "validate_event", lambda _: (False, ["invalid_test_event"], None))
    result = _invoke(tmp_path, host, json.dumps(_payload(host)), shadow=shadow)
    assert result.exit_code == (0 if shadow else 2), result.output
    assert "invalid_test_event" in result.stderr
    output = json.loads(result.stdout)
    if shadow and host != "claude-code":
        _assert_shadow_message(output, host, "UNOBSERVED")
    else:
        assert output["decision"] == "UNOBSERVED"
        assert output["exit_code"] == result.exit_code


@pytest.mark.parametrize(
    ("event_name", "permission"),
    [("preToolUse", "deny"), ("beforeShellExecution", "ask"), ("beforeMCPExecution", "ask")],
)
def test_cursor_ask_only_uses_events_with_an_ask_consumer(event_name: str, permission: str) -> None:
    response = map_cursor_permission_response(
        PolicyDecision("ASK", "rule", "operator decision required"), event_name=event_name
    )
    assert response["permission"] == permission


@pytest.mark.parametrize("decision", ["DENY", "ASK", "UNOBSERVED"])
def test_codex_rewrite_cannot_accompany_a_denial(decision: str) -> None:
    with pytest.raises(ValueError, match="updated_input_requires:ALLOW"):
        map_codex_permission_response(
            PolicyDecision(decision, "rule", "reason"),
            event_name="PreToolUse",
            updated_input={"command": "printf changed"},
        )


@pytest.mark.parametrize(("decision", "expected"), [("ALLOW", 0), ("DENY", 1), ("ASK", 3)])
def test_cursor_without_native_response_retains_cli_exit_codes(
    tmp_path: Path, decision: str, expected: int
) -> None:
    policy = tmp_path / ".hyodo" / "policy.toml"
    policy.parent.mkdir()
    config = (
        'ask_tools = ["Bash"]'
        if decision == "ASK"
        else ('allowed_tools = ["Bash"]' if decision == "ALLOW" else 'allowed_tools = ["Read"]')
    )
    policy.write_text('schema = "hyodo.policy/v1"\n' + config + "\n")
    result = _invoke(tmp_path, "cursor", json.dumps(_payload("cursor")), native=False)
    assert result.exit_code == expected
    assert json.loads(result.stdout)["decision"] == decision


@pytest.mark.parametrize("host", ["codex", "cursor", "claude-code"])
@pytest.mark.parametrize("shadow", [False, True])
@pytest.mark.parametrize("failure", ["deep_json", "decoder_recursion", "invalid_utf8"])
def test_event_loader_failures_preserve_native_error_and_shadow_contracts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: str, shadow: bool, failure: str
) -> None:
    from hyodo import events

    raw = "[" * 2000 + "0" + "]" * 2000
    if failure == "invalid_utf8":
        source = tmp_path / "event.json"
        source.write_bytes(b"\xff")
        args = [
            "policy",
            "check",
            "--file",
            str(source),
            "--hook",
            host,
            "--root",
            str(tmp_path),
            "--json",
        ]
        if host != "claude-code":
            args.append("--native-response")
        if shadow:
            args.append("--shadow")
        result = CliRunner().invoke(cli.app, args)
    else:
        with monkeypatch.context() as patch:
            if failure == "decoder_recursion":
                # Python versions differ in their JSON depth limit. Exercise
                # the decoder failure on every supported interpreter as well
                # as the real deeply nested input above.
                def recursion_failure(_text: str, **_options: object):
                    raise RecursionError("decoder nesting limit")

                patch.setattr(events.json, "loads", recursion_failure)
            result = _invoke(tmp_path, host, raw, shadow=shadow)
    assert result.exit_code == (0 if shadow else 2), result.output
    assert "HYODO UNOBSERVED:" in result.stderr
    reasons = {
        "deep_json": {"invalid_json", "not_an_object"},
        "decoder_recursion": {"invalid_json"},
        "invalid_utf8": {"unreadable_path"},
    }[failure]
    assert any(reason in result.stderr for reason in reasons)
    output = json.loads(result.stdout)
    if shadow and host != "claude-code":
        _assert_shadow_message(output, host, "UNOBSERVED")
    else:
        assert output["decision"] == "UNOBSERVED"
        assert output["reason"] in reasons


@pytest.mark.parametrize("source", ["text", "path"])
def test_event_loader_reports_decoder_recursion_for_text_and_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    from hyodo import events

    path = tmp_path / "event.json"
    path.write_text("{}")

    def recursion_failure(_text: str, **_options: object):
        raise RecursionError("decoder nesting limit")

    monkeypatch.setattr(events.json, "loads", recursion_failure)
    result = (
        events.load_event_from_text("{}") if source == "text" else events.load_event_from_path(path)
    )
    assert result == (None, "invalid_json")
