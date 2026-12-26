"""A damaged local file ends a command with a reported result, not a traceback."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hyodo.cli import main as cli

runner = CliRunner()
GOOD = b'schema = "hyodo.policy/v1"\n'
DAMAGE = {
    "invalid UTF-8": b'schema = "\xff"\n',
    "deep nesting": b"a = " + b"[" * 100_000,
    "long integer": b"a = " + b"9" * 5_000,
}


def _hook(root: Path) -> str:
    return json.dumps(
        {
            "session_id": "s",
            "tool_use_id": "t",
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "ls"},
            "cwd": str(root),
        }
    )


def _commands(root: Path) -> list[list[str]]:
    hook = ["--stdin", "--hook", "claude-code", "--root", str(root)]
    policy = str(root / ".hyodo/policy.toml")
    return [["policy", "check", *hook], ["event", "record", "--policy", policy, *hook]]


@pytest.mark.parametrize("damage", DAMAGE.values(), ids=DAMAGE)
def test_a_damaged_policy_blocks_and_shadow_does_not(tmp_path: Path, damage: bytes) -> None:
    (tmp_path / ".hyodo").mkdir()
    (tmp_path / ".hyodo/policy.toml").write_bytes(damage)
    check, record = _commands(tmp_path)
    # `event record` writes down that the policy was unobserved; it does not gate.
    for command, code in (check, 2), ([*check, "--shadow"], 0), (record, 0):
        result = runner.invoke(cli.app, command, input=_hook(tmp_path))
        assert result.exit_code == code, result.output
        assert "policy_invalid" in result.output


@pytest.mark.parametrize("damage", DAMAGE.values(), ids=DAMAGE)
def test_a_damaged_display_config_does_not_change_the_decision(
    tmp_path: Path, damage: bytes
) -> None:
    (tmp_path / ".hyodo").mkdir()
    (tmp_path / ".hyodo/policy.toml").write_bytes(GOOD)
    (tmp_path / ".hyodo/config.toml").write_bytes(damage)
    for command in _commands(tmp_path):
        result = runner.invoke(cli.app, command, input=_hook(tmp_path))
        assert result.exit_code == 0, result.output


def test_an_unexpected_error_in_a_hook_command_blocks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_args: object, **_kwargs: object) -> None:
        raise KeyError("unexpected")

    monkeypatch.setattr(cli, "try_load_policy", fail)
    for command in _commands(tmp_path):
        for extra, code in ([], 2), (["--shadow"], 0):
            result = runner.invoke(cli.app, [*command, *extra], input=_hook(tmp_path))
            assert result.exit_code == code, result.output
            assert "internal_error:KeyError" in result.output


@pytest.mark.parametrize("damage", DAMAGE.values(), ids=DAMAGE)
@pytest.mark.parametrize("name", ["gates.toml", "scan-exceptions.toml"])
def test_check_reports_a_damaged_config(tmp_path: Path, name: str, damage: bytes) -> None:
    (tmp_path / ".hyodo").mkdir()
    (tmp_path / ".hyodo" / name).write_bytes(damage)
    result = runner.invoke(cli.app, ["check", str(tmp_path), "--json"])
    assert isinstance(result.exception, SystemExit)
    assert result.exit_code == 2, result.output


@pytest.mark.parametrize("command", [["mcp", "rules", "list"], ["graph", "export"], ["connect"]])
def test_a_link_loop_as_root_is_reported(tmp_path: Path, command: list[str]) -> None:
    loop = tmp_path / "loop"
    loop.symlink_to(loop)
    result = runner.invoke(cli.app, [*command, "--root", str(loop)])
    assert result.exception is None or isinstance(result.exception, SystemExit)
