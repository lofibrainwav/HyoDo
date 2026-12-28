"""Every failure in shadow mode exits 0; a native shadow failure is a message only."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hyodo.cli import main as cli

runner = CliRunner()
EVENTS = {"codex": "PreToolUse", "cursor": "preToolUse"}
FAILURES = ["audience", "link loop", "not a folder", "input", "damaged policy", "internal"]


def _run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str, hook: str, command: list[str]
) -> tuple[int, str, str]:
    root = tmp_path / "root"
    payload = json.dumps(
        {
            "session_id": "s",
            "conversation_id": "s",
            "generation_id": "g",
            "turn_id": "u",
            "tool_use_id": "t",
            "hook_event_name": EVENTS.get(hook, "PreToolUse"),
            "tool_name": "Bash",
            "tool_input": {"command": "ls"},
            "cwd": str(tmp_path),
        }
    )
    if failure == "link loop":
        root.symlink_to(root)
    elif failure == "not a folder":
        root.write_text("x")
    else:
        (root / ".hyodo").mkdir(parents=True)
        (root / ".hyodo/policy.toml").write_text('schema = "hyodo.policy/v1"\n')
    if failure == "audience":
        monkeypatch.setenv("HYODO_AUDIENCE", "enginer")
    elif failure == "input":
        payload = "{"
    elif failure == "damaged policy":
        (root / ".hyodo/policy.toml").write_bytes(b"\xff")
    elif failure == "internal":

        def fail(*_args: object, **_kwargs: object) -> None:
            raise KeyError("unexpected")

        monkeypatch.setattr(cli, "try_load_policy", fail)
    policy = ["--policy", str(root / ".hyodo/policy.toml")] if command[0] == "event" else []
    args = [*command, "--stdin", "--hook", hook, "--root", str(root), *policy]
    result = runner.invoke(cli.app, args, input=payload)
    assert result.exception is None or isinstance(result.exception, SystemExit)
    return result.exit_code, result.stdout, result.stderr


@pytest.mark.parametrize("failure", FAILURES)
@pytest.mark.parametrize("hook", ["codex", "cursor"])
def test_native_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str, hook: str
) -> None:
    command = ["policy", "check", "--native-response", "--json"]
    code, out, err = _run(tmp_path, monkeypatch, failure, hook, [*command, "--shadow"])
    assert code == 0, err
    keys = {"systemMessage"} if hook == "codex" else {"user_message", "agent_message"}
    payload = json.loads(out)
    assert set(payload) == keys
    assert all(value.startswith("[SHADOW, not blocking] HYODO ") for value in payload.values())


@pytest.mark.parametrize("failure", ["audience", "link loop", "input", "internal"])
@pytest.mark.parametrize("hook", ["codex", "cursor", "claude-code"])
def test_failure_outside_shadow_blocks_with_a_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str, hook: str
) -> None:
    native = [] if hook == "claude-code" else ["--native-response"]
    command = ["policy", "check", "--json", *native]
    code, out, err = _run(tmp_path, monkeypatch, failure, hook, command)
    if failure == "link loop" and code != 2:
        # Python 3.13 no longer raises for a link loop: the policy is then missing.
        assert "deny" in out
        return
    assert code == 2
    assert "HYODO UNOBSERVED" in err
    assert json.loads(out)["decision"] == "UNOBSERVED"


@pytest.mark.parametrize("failure", FAILURES)
@pytest.mark.parametrize("hook", ["codex", "cursor", "claude-code"])
@pytest.mark.parametrize("group", [["policy", "check"], ["event", "record"]])
def test_shadow_always_exits_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str, hook: str, group: list[str]
) -> None:
    code, _, err = _run(tmp_path, monkeypatch, failure, hook, [*group, "--shadow"])
    assert code == 0, err


def test_a_wrong_audience_option_is_a_caller_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    command = ["policy", "check", "--shadow", "--audience", "enginer"]
    assert _run(tmp_path, monkeypatch, "none", "codex", command)[0] == 2
