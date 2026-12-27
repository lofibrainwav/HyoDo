"""Tests for ``hyodo connect``: dry run, --write, --status, shadow mode, and
the Claude Code hook contract (``policy check``/``event record --hook
claude-code``).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

import hyodo.connect as connect_mod
from hyodo.cli.main import app
from hyodo.connect import (
    CONNECT_RELATIVE_PATH,
    check_claude_hook_shape,
    map_claude_code_hook_payload,
)

runner = CliRunner()


def _init_repo(tmp_path: Path) -> Path:
    (tmp_path / ".claude").mkdir()
    return tmp_path


# --------------------------------------------------------------------------
# Detection
# --------------------------------------------------------------------------


def test_detect_reports_present_and_absent_harnesses(tmp_path: Path) -> None:
    _init_repo(tmp_path)
    result = runner.invoke(app, ["connect", "--root", str(tmp_path), "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["detected"]["claude-code"] is True
    assert payload["detected"]["pre-commit"] is False
    assert payload["detected"]["github-actions"] is False
    assert set(payload["unobserved"]) == {"cursor", "codex"}
    # Detection never writes anything.
    assert not (tmp_path / ".hyodo").exists()


# --------------------------------------------------------------------------
# Dry run
# --------------------------------------------------------------------------


def test_dry_run_writes_nothing_and_prints_file_list(tmp_path: Path) -> None:
    result = runner.invoke(app, ["connect", "claude-code", "--root", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert "would create" in result.output
    assert ".claude/settings.json" in result.output
    assert not (tmp_path / ".claude" / "settings.json").exists()


def test_dry_run_json_includes_planned_content(tmp_path: Path) -> None:
    result = runner.invoke(app, ["connect", "claude-code", "--root", str(tmp_path), "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["write"] is False
    assert payload["status"] == "would_write"
    files = payload["files"]
    # A fresh root has no .hyodo/policy.toml, so the plan bootstraps a starter
    # policy alongside the hooks -- the exact fix for the shadow-blocking
    # incident (nothing to evaluate against == a hook that always blocks).
    assert len(files) == 2
    assert files[0]["path"] == ".claude/settings.json"
    assert files[0]["existed_before"] is False
    settings = json.loads(files[0]["content"])
    pre = settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    post = settings["hooks"]["PostToolUse"][0]["hooks"][0]["command"]
    assert pre == "hyodo policy check --stdin --hook claude-code"
    assert post == "hyodo event record --stdin --hook claude-code --policy .hyodo/policy.toml"
    assert files[1]["path"] == ".hyodo/policy.toml"
    assert files[1]["existed_before"] is False
    assert 'schema = "hyodo.policy/v1"' in files[1]["content"]
    assert not (tmp_path / ".claude" / "settings.json").exists()
    assert not (tmp_path / ".hyodo" / "policy.toml").exists()


def test_generated_claude_code_hook_json_matches_documented_shape(tmp_path: Path) -> None:
    """The generated hooks JSON validates against the shape the spec documents:
    ``hooks.PreToolUse``/``PostToolUse`` -> [{"matcher", "hooks": [{"type",
    "command"}]}]."""
    result = runner.invoke(
        app, ["connect", "claude-code", "--write", "--yes", "--root", str(tmp_path), "--json"]
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["status"] == "written"
    assert (
        json.loads(
            runner.invoke(
                app,
                ["connect", "claude-code", "--write", "--yes", "--root", str(tmp_path), "--json"],
            ).output
        )["status"]
        == "up_to_date"
    )
    settings = json.loads((tmp_path / ".claude" / "settings.json").read_text())
    for event_name in ("PreToolUse", "PostToolUse"):
        entries = settings["hooks"][event_name]
        assert isinstance(entries, list)
        assert len(entries) == 1
        entry = entries[0]
        assert entry["matcher"] == "*"
        hook = entry["hooks"][0]
        assert hook["type"] == "command"
        assert isinstance(hook["command"], str)
        assert hook["command"].startswith("hyodo ")


def test_connect_write_failure_never_reports_written(tmp_path: Path) -> None:
    settings_path = tmp_path / ".claude" / "settings.json"
    settings_path.mkdir(parents=True)
    result = runner.invoke(
        app, ["connect", "claude-code", "--write", "--yes", "--root", str(tmp_path), "--json"]
    )
    assert result.exit_code == 2
    payload = json.loads(result.output)
    assert payload["status"] == "error"
    assert not (tmp_path / CONNECT_RELATIVE_PATH).exists()


# --------------------------------------------------------------------------
# --write / idempotency
# --------------------------------------------------------------------------


def test_write_creates_exact_files_with_expected_content(tmp_path: Path) -> None:
    result = runner.invoke(
        app, ["connect", "github-actions", "--write", "--yes", "--root", str(tmp_path)]
    )
    assert result.exit_code == 0, result.output
    workflow = tmp_path / ".github" / "workflows" / "hyodo.yml"
    assert workflow.is_file()
    text = workflow.read_text()
    assert "hyodo-check" in text
    assert "actions/checkout@" in text
    assert (tmp_path / ".hyodo" / "connect.json").is_file()


def test_second_write_is_idempotent(tmp_path: Path) -> None:
    first = runner.invoke(
        app, ["connect", "pre-commit", "--write", "--yes", "--root", str(tmp_path)]
    )
    assert first.exit_code == 0, first.output
    config_path = tmp_path / ".pre-commit-config.yaml"
    mtime_before = config_path.stat().st_mtime_ns
    content_before = config_path.read_text()

    second = runner.invoke(
        app, ["connect", "pre-commit", "--write", "--yes", "--root", str(tmp_path), "--json"]
    )
    assert second.exit_code == 0, second.output
    payload = json.loads(second.output)
    assert payload["status"] == "up_to_date"
    assert config_path.read_text() == content_before
    assert config_path.stat().st_mtime_ns == mtime_before
    # No backup should ever be created for a file HyoDo itself created.
    assert not (tmp_path / ".pre-commit-config.yaml.bak").exists()


def test_first_write_backs_up_a_foreign_file(tmp_path: Path) -> None:
    config_path = tmp_path / ".pre-commit-config.yaml"
    original = "repos:\n  - repo: https://github.com/psf/black\n    rev: 24.0.0\n    hooks:\n      - id: black\n"
    config_path.write_text(original, encoding="utf-8")

    result = runner.invoke(
        app, ["connect", "pre-commit", "--write", "--yes", "--root", str(tmp_path)]
    )
    assert result.exit_code == 0, result.output
    backup_path = tmp_path / ".pre-commit-config.yaml.bak"
    assert backup_path.is_file()
    assert backup_path.read_text() == original
    merged = config_path.read_text()
    assert "psf/black" in merged
    assert "hyodo-check" in merged


def test_unknown_target_exits_two(tmp_path: Path) -> None:
    result = runner.invoke(app, ["connect", "not-a-real-target", "--root", str(tmp_path)])
    assert result.exit_code == 2, result.output


def test_unobserved_target_exits_two_with_honest_message(tmp_path: Path) -> None:
    for target in ("cursor", "codex"):
        result = runner.invoke(app, ["connect", target, "--root", str(tmp_path), "--json"])
        assert result.exit_code == 2, result.output
        payload = json.loads(result.output)
        assert payload["status"] == "unobserved"
        assert "not verified" in payload["message"]
    # Never writes for an unsupported target, even with --write.
    result = runner.invoke(app, ["connect", "cursor", "--write", "--yes", "--root", str(tmp_path)])
    assert result.exit_code == 2, result.output
    assert not (tmp_path / ".cursor").exists()


# --------------------------------------------------------------------------
# --status / drift
# --------------------------------------------------------------------------


def test_status_reports_no_drift_after_write(tmp_path: Path) -> None:
    write = runner.invoke(
        app, ["connect", "claude-code", "--write", "--yes", "--root", str(tmp_path)]
    )
    assert write.exit_code == 0, write.output
    status = runner.invoke(app, ["connect", "--status", "--root", str(tmp_path), "--json"])
    assert status.exit_code == 0, status.output
    payload = json.loads(status.output)
    assert payload["drift"] is False
    assert payload["claude_hook_warnings"] == []
    assert all(t["status"] == "ok" for t in payload["targets"])


def test_status_warns_for_old_claude_hook_without_digest_drift(tmp_path: Path) -> None:
    settings_path = _init_repo(tmp_path) / ".claude" / "settings.json"
    hook = {"type": "command", "command": "hyodo policy check --stdin --hook claude-code"}
    entry = {"matcher": "*", "hooks": [hook]}
    settings_path.write_text(json.dumps({"hooks": {"PreToolUse": [entry]}}), encoding="utf-8")

    args = ["connect", "--status", "--root", str(tmp_path)]
    status = runner.invoke(app, [*args, "--json"])
    assert status.exit_code == 0, status.output
    payload = json.loads(status.output)
    assert payload["drift"] is False
    (warning,) = payload["claude_hook_warnings"]
    assert "onFailure=block" in warning
    assert "hyodo connect claude-code --write" in warning

    plain = runner.invoke(app, args)
    assert plain.exit_code == 0, plain.output
    assert warning in " ".join(plain.output.split())


def test_status_ignores_non_owned_hook_in_owned_entry(tmp_path: Path) -> None:
    settings = _connect_claude_code(tmp_path)
    settings["hooks"]["PreToolUse"][0]["hooks"].append({"type": "command", "command": "./audit"})
    (tmp_path / ".claude/settings.json").write_text(json.dumps(settings), encoding="utf-8")
    assert check_claude_hook_shape(tmp_path) == []


def test_status_reports_drift_as_unobserved(tmp_path: Path) -> None:
    write = runner.invoke(
        app, ["connect", "claude-code", "--write", "--yes", "--root", str(tmp_path)]
    )
    assert write.exit_code == 0, write.output
    settings_path = tmp_path / ".claude" / "settings.json"
    settings_path.write_text(settings_path.read_text() + "\n# tampered\n", encoding="utf-8")

    status = runner.invoke(app, ["connect", "--status", "--root", str(tmp_path), "--json"])
    assert status.exit_code == 2, status.output
    payload = json.loads(status.output)
    assert payload["drift"] is True
    drifted = [t for t in payload["targets"] if t["status"] != "ok"]
    assert drifted
    assert drifted[0]["reason"] == "digest_mismatch"


def test_status_with_nothing_connected_is_clean(tmp_path: Path) -> None:
    result = runner.invoke(app, ["connect", "--status", "--root", str(tmp_path), "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["claude_hook_warnings"] == []
    assert payload["targets"] == []
    assert payload["drift"] is False


# --------------------------------------------------------------------------
# Shadow mode content
# --------------------------------------------------------------------------


def test_shadow_write_adds_shadow_flag_to_generated_hook_commands(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        ["connect", "claude-code", "--shadow", "--write", "--yes", "--root", str(tmp_path)],
    )
    assert result.exit_code == 0, result.output
    settings = json.loads((tmp_path / ".claude" / "settings.json").read_text())
    pre = settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    post = settings["hooks"]["PostToolUse"][0]["hooks"][0]["command"]
    assert pre.endswith("--shadow")
    assert post.endswith("--shadow")

    state = json.loads((tmp_path / CONNECT_RELATIVE_PATH).read_text())
    assert state["targets"]["claude-code"]["shadow"] is True


# --------------------------------------------------------------------------
# Fail-closed PreToolUse hook (onFailure: "block")
# --------------------------------------------------------------------------


def _connect_claude_code(root: Path, *extra: str) -> dict:
    result = runner.invoke(
        app, ["connect", "claude-code", *extra, "--write", "--yes", "--root", str(root)]
    )
    assert result.exit_code == 0, result.output
    return json.loads((root / ".claude" / "settings.json").read_text())


def _only_hook(settings: dict, event_name: str) -> dict:
    entries = settings["hooks"][event_name]
    assert len(entries) == 1
    return entries[0]["hooks"][0]


def test_enforce_pre_tool_use_hook_fails_closed(tmp_path: Path) -> None:
    """A PreToolUse hook that cannot run must block the tool call, not let a
    DENY'd action through (host default for onFailure is "continue")."""
    settings = _connect_claude_code(tmp_path)
    assert _only_hook(settings, "PreToolUse")["onFailure"] == "block"
    # PostToolUse records after the fact; it is not a gate and stays as it was.
    assert "onFailure" not in _only_hook(settings, "PostToolUse")


def test_shadow_pre_tool_use_hook_does_not_fail_closed(tmp_path: Path) -> None:
    settings = _connect_claude_code(tmp_path, "--shadow")
    assert check_claude_hook_shape(tmp_path) == []
    assert "onFailure" not in _only_hook(settings, "PreToolUse")
    assert "onFailure" not in _only_hook(settings, "PostToolUse")


def test_rerun_upgrades_legacy_owned_pre_tool_use_entry(tmp_path: Path) -> None:
    user_pre = {"matcher": "Bash", "hooks": [{"type": "command", "command": "./my-guard.sh"}]}
    user_post = {"matcher": "*", "hooks": [{"type": "command", "command": "./my-log.sh"}]}
    legacy = {
        "theme": "dark",
        "hooks": {
            "PreToolUse": [
                user_pre,
                {
                    "matcher": "*",
                    "hooks": [
                        {
                            "type": "command",
                            "command": "hyodo policy check --stdin --hook claude-code",
                        }
                    ],
                },
            ],
            "PostToolUse": [
                {
                    "matcher": "*",
                    "hooks": [
                        {
                            "type": "command",
                            "command": (
                                "hyodo event record --stdin --hook claude-code"
                                " --policy .hyodo/policy.toml"
                            ),
                        }
                    ],
                },
                user_post,
            ],
        },
    }
    settings_path = tmp_path / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True)
    settings_path.write_text(json.dumps(legacy, indent=2) + "\n")

    settings = _connect_claude_code(tmp_path)

    assert settings["theme"] == "dark"
    pre = settings["hooks"]["PreToolUse"]
    assert pre[0] == user_pre
    assert len(pre) == 2
    assert pre[1]["hooks"][0]["onFailure"] == "block"
    post = settings["hooks"]["PostToolUse"]
    assert post[1] == user_post
    assert len(post) == 2
    assert "onFailure" not in post[0]["hooks"][0]

    # Idempotent: a second run changes nothing.
    second = runner.invoke(
        app,
        ["connect", "claude-code", "--write", "--yes", "--root", str(tmp_path), "--json"],
    )
    assert second.exit_code == 0, second.output
    assert json.loads(second.output)["status"] == "up_to_date"
    assert json.loads(settings_path.read_text()) == settings


def test_enforce_to_shadow_removes_fail_closed_and_back(tmp_path: Path) -> None:
    user_pre = {
        "matcher": "Edit",
        "hooks": [{"type": "command", "command": "./strict.sh", "onFailure": "block"}],
    }
    settings_path = tmp_path / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True)
    settings_path.write_text(json.dumps({"hooks": {"PreToolUse": [user_pre]}}) + "\n")

    enforced = _connect_claude_code(tmp_path)
    assert enforced["hooks"]["PreToolUse"][1]["hooks"][0]["onFailure"] == "block"

    shadowed = _connect_claude_code(tmp_path, "--shadow")
    pre = shadowed["hooks"]["PreToolUse"]
    assert len(pre) == 2
    # A user's own hook keeps its onFailure; only HyoDo's entry loses it.
    assert pre[0] == user_pre
    assert "onFailure" not in pre[1]["hooks"][0]
    assert pre[1]["hooks"][0]["command"].endswith("--shadow")

    re_enforced = _connect_claude_code(tmp_path)
    assert re_enforced["hooks"]["PreToolUse"][0] == user_pre
    assert re_enforced["hooks"]["PreToolUse"][1]["hooks"][0]["onFailure"] == "block"


def test_status_reports_drift_when_fail_closed_is_removed(tmp_path: Path) -> None:
    _connect_claude_code(tmp_path)
    settings_path = tmp_path / ".claude" / "settings.json"
    settings = json.loads(settings_path.read_text())
    del settings["hooks"]["PreToolUse"][0]["hooks"][0]["onFailure"]
    settings_path.write_text(json.dumps(settings, indent=2) + "\n")

    status = runner.invoke(app, ["connect", "--status", "--root", str(tmp_path), "--json"])
    assert status.exit_code == 2, status.output
    assert json.loads(status.output)["drift"] is True


def test_shadow_has_no_effect_on_pre_commit_content(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        ["connect", "pre-commit", "--shadow", "--write", "--yes", "--root", str(tmp_path)],
    )
    assert result.exit_code == 0, result.output
    state = json.loads((tmp_path / CONNECT_RELATIVE_PATH).read_text())
    assert state["targets"]["pre-commit"]["shadow"] is False


# --------------------------------------------------------------------------
# Starter policy bootstrap: the incident's actual root cause was that
# `connect claude-code` installed hooks with nothing for them to evaluate
# (no .hyodo/policy.toml), so every hook call failed closed.
# --------------------------------------------------------------------------


def test_write_creates_starter_policy_when_absent(tmp_path: Path) -> None:
    result = runner.invoke(
        app, ["connect", "claude-code", "--write", "--yes", "--root", str(tmp_path)]
    )
    assert result.exit_code == 0, result.output
    policy_path = tmp_path / ".hyodo" / "policy.toml"
    assert policy_path.is_file()
    text = policy_path.read_text()
    assert 'schema = "hyodo.policy/v1"' in text
    assert ".env" in text
    assert "id_rsa*" in text
    assert ".hyodo/**" in text

    state = json.loads((tmp_path / CONNECT_RELATIVE_PATH).read_text())
    tracked_paths = {f["path"] for f in state["targets"]["claude-code"]["files"]}
    assert ".hyodo/policy.toml" in tracked_paths


def test_second_write_does_not_change_starter_policy(tmp_path: Path) -> None:
    first = runner.invoke(
        app, ["connect", "claude-code", "--write", "--yes", "--root", str(tmp_path)]
    )
    assert first.exit_code == 0, first.output
    policy_path = tmp_path / ".hyodo" / "policy.toml"
    content_before = policy_path.read_text()
    mtime_before = policy_path.stat().st_mtime_ns

    second = runner.invoke(
        app, ["connect", "claude-code", "--write", "--yes", "--root", str(tmp_path), "--json"]
    )
    assert second.exit_code == 0, second.output
    assert policy_path.read_text() == content_before
    assert policy_path.stat().st_mtime_ns == mtime_before


def test_existing_policy_is_never_overwritten(tmp_path: Path) -> None:
    policy_dir = tmp_path / ".hyodo"
    policy_dir.mkdir(parents=True)
    custom_policy = 'schema = "hyodo.policy/v1"\nallowed_tools = ["Read"]\n'
    (policy_dir / "policy.toml").write_text(custom_policy, encoding="utf-8")

    result = runner.invoke(
        app, ["connect", "claude-code", "--write", "--yes", "--root", str(tmp_path), "--json"]
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert {f["path"] for f in payload["files"]} == {".claude/settings.json"}
    assert (policy_dir / "policy.toml").read_text() == custom_policy

    state = json.loads((tmp_path / CONNECT_RELATIVE_PATH).read_text())
    tracked_paths = {f["path"] for f in state["targets"]["claude-code"]["files"]}
    assert ".hyodo/policy.toml" not in tracked_paths


def test_dry_run_on_empty_root_lists_the_starter_policy(tmp_path: Path) -> None:
    result = runner.invoke(app, ["connect", "claude-code", "--root", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert "would create: .hyodo/policy.toml" in result.output


def test_status_reports_drift_on_tampered_starter_policy(tmp_path: Path) -> None:
    write = runner.invoke(
        app, ["connect", "claude-code", "--write", "--yes", "--root", str(tmp_path)]
    )
    assert write.exit_code == 0, write.output
    policy_path = tmp_path / ".hyodo" / "policy.toml"
    policy_path.write_text(policy_path.read_text() + "\n# tampered\n", encoding="utf-8")

    status = runner.invoke(app, ["connect", "--status", "--root", str(tmp_path), "--json"])
    assert status.exit_code == 2, status.output
    payload = json.loads(status.output)
    drifted_paths = {t["path"] for t in payload["targets"] if t["status"] != "ok"}
    assert ".hyodo/policy.toml" in drifted_paths


# --------------------------------------------------------------------------
# Claude Code hook payload mapping
# --------------------------------------------------------------------------


def test_map_claude_code_hook_payload_maps_bash_tool(tmp_path: Path) -> None:
    payload = {
        "session_id": "run-abc",
        "tool_use_id": "evt-1",
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": "echo hi"},
        "cwd": str(tmp_path),
    }
    mapped, err = map_claude_code_hook_payload(payload, tmp_path)
    assert err is None
    assert mapped is not None
    assert mapped.raw["event_id"] == "evt-1"
    assert mapped.raw["run_id"] == "run-abc"
    assert mapped.raw["kind"] == "tool_call"
    assert mapped.raw["actor"] == "agent"
    assert mapped.raw["tool"]["name"] == "Bash"
    assert mapped.raw["tool"]["args_digest"] is not None
    # The hook already uses session_id as run_id; actor_id additionally
    # carries the same value (Ruling 2).
    assert mapped.raw["actor_id"] == "run-abc"
    assert mapped.raw["actor_id"] == mapped.raw["run_id"]


def test_map_claude_code_hook_payload_rejects_malformed(tmp_path: Path) -> None:
    mapped, err = map_claude_code_hook_payload({"not": "a hook payload"}, tmp_path)
    assert mapped is None
    assert err is not None


# --------------------------------------------------------------------------
# Shadow hook end-to-end: exit 0, ledger carries policy.shadow: true
# --------------------------------------------------------------------------


def _write_deny_policy(root: Path) -> Path:
    policy_dir = root / ".hyodo"
    policy_dir.mkdir(parents=True, exist_ok=True)
    policy_path = policy_dir / "policy.toml"
    policy_path.write_text(
        'schema = "hyodo.policy/v1"\nallowed_tools = ["Read"]\n', encoding="utf-8"
    )
    return policy_path


def _hook_payload(event_name: str, event_id: str, run_id: str, root: Path) -> str:
    return json.dumps(
        {
            "session_id": run_id,
            "tool_use_id": event_id,
            "hook_event_name": event_name,
            "tool_name": "Bash",
            "tool_input": {"command": "rm -rf /"},
            "cwd": str(root),
        }
    )


def test_policy_check_hook_shadow_exits_zero_on_deny(tmp_path: Path) -> None:
    _write_deny_policy(tmp_path)
    result = runner.invoke(
        app,
        [
            "policy",
            "check",
            "--stdin",
            "--hook",
            "claude-code",
            "--root",
            str(tmp_path),
            "--shadow",
            "--json",
        ],
        input=_hook_payload("PreToolUse", "evt-1", "run-1", tmp_path),
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["decision"] == "DENY"
    assert payload["shadow"] is True
    assert payload["exit_code"] == 0


def test_policy_check_hook_enforced_follows_decision(tmp_path: Path) -> None:
    _write_deny_policy(tmp_path)
    result = runner.invoke(
        app,
        [
            "policy",
            "check",
            "--stdin",
            "--hook",
            "claude-code",
            "--root",
            str(tmp_path),
            "--json",
        ],
        input=_hook_payload("PreToolUse", "evt-2", "run-2", tmp_path),
    )
    assert result.exit_code == 2, result.output
    payload = json.loads(result.stdout)
    assert payload["decision"] == "DENY"
    assert payload["exit_code"] == 2


def test_policy_check_hook_allow_exits_zero(tmp_path: Path) -> None:
    policy_dir = tmp_path / ".hyodo"
    policy_dir.mkdir(parents=True, exist_ok=True)
    (policy_dir / "policy.toml").write_text('schema = "hyodo.policy/v1"\n', encoding="utf-8")
    result = runner.invoke(
        app,
        [
            "policy",
            "check",
            "--stdin",
            "--hook",
            "claude-code",
            "--root",
            str(tmp_path),
            "--json",
        ],
        input=json.dumps(
            {
                "session_id": "run-3",
                "tool_use_id": "evt-3",
                "hook_event_name": "PreToolUse",
                "tool_name": "Read",
                "tool_input": {"file_path": str(tmp_path / "x.txt")},
                "cwd": str(tmp_path),
            }
        ),
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["decision"] == "ALLOW"
    assert payload["exit_code"] == 0


def test_event_record_shadow_hook_records_shadow_true_and_exits_zero(tmp_path: Path) -> None:
    policy_path = _write_deny_policy(tmp_path)
    result = runner.invoke(
        app,
        [
            "event",
            "record",
            "--stdin",
            "--hook",
            "claude-code",
            "--policy",
            str(policy_path),
            "--shadow",
            "--json",
        ],
        input=_hook_payload("PostToolUse", "evt-post-1", "run-1", tmp_path),
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["shadow"] is True
    assert payload["decision"] == "DENY"

    ledger = tmp_path / ".hyodo" / "agent-events.jsonl"
    events = [json.loads(line) for line in ledger.read_text().splitlines() if line.strip()]
    assert len(events) == 1
    assert events[0]["policy"]["shadow"] is True
    assert events[0]["policy"]["decision"] == "DENY"


def test_event_record_hook_fire_and_forget_exits_zero_regardless_of_decision(
    tmp_path: Path,
) -> None:
    policy_path = _write_deny_policy(tmp_path)
    result = runner.invoke(
        app,
        [
            "event",
            "record",
            "--stdin",
            "--hook",
            "claude-code",
            "--policy",
            str(policy_path),
            "--json",
        ],
        input=_hook_payload("PostToolUse", "evt-post-2", "run-1", tmp_path),
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["decision"] == "DENY"
    assert payload["shadow"] is False


def test_event_record_shadow_requires_policy(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        ["event", "record", "--stdin", "--shadow", "--json"],
        input=json.dumps({"not": "an event"}),
    )
    assert result.exit_code == 2, result.output
    payload = json.loads(result.output)
    assert payload["ok"] is False


# --------------------------------------------------------------------------
# Shadow never blocks, even when there is no policy to evaluate.
#
# This is the exact incident: `hyodo connect claude-code --write --shadow`
# installs hooks that call `policy check`/`event record` with --shadow, but
# a root with no .hyodo/policy.toml previously made both exit 2 anyway --
# the opposite of shadow mode's documented "always exits 0" guarantee.
# --------------------------------------------------------------------------


def test_policy_check_shadow_missing_policy_exits_zero(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        [
            "policy",
            "check",
            "--stdin",
            "--hook",
            "claude-code",
            "--root",
            str(tmp_path),
            "--shadow",
            "--json",
        ],
        input=_hook_payload("PreToolUse", "evt-shadow-1", "run-shadow-1", tmp_path),
    )
    assert result.exit_code == 0, result.output
    assert "[SHADOW, not blocking]" in result.stderr
    payload = json.loads(result.stdout)
    assert payload["decision"] == "UNOBSERVED"
    assert payload["reason"] == "policy_missing"
    assert payload["shadow"] is True
    assert payload["exit_code"] == 0


def test_policy_check_shadow_malformed_payload_exits_zero(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        [
            "policy",
            "check",
            "--stdin",
            "--hook",
            "claude-code",
            "--root",
            str(tmp_path),
            "--shadow",
            "--json",
        ],
        input=json.dumps({"not": "a hook payload"}),
    )
    assert result.exit_code == 0, result.output
    assert "[SHADOW, not blocking]" in result.stderr


def test_policy_check_non_shadow_missing_policy_still_exits_two(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        [
            "policy",
            "check",
            "--stdin",
            "--hook",
            "claude-code",
            "--root",
            str(tmp_path),
            "--json",
        ],
        input=_hook_payload("PreToolUse", "evt-shadow-2", "run-shadow-2", tmp_path),
    )
    assert result.exit_code == 2, result.output
    payload = json.loads(result.stdout)
    assert payload["decision"] == "UNOBSERVED"
    assert payload["reason"] == "policy_missing"


def test_event_record_shadow_missing_policy_exits_zero_and_records(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        [
            "event",
            "record",
            "--stdin",
            "--hook",
            "claude-code",
            "--policy",
            str(tmp_path / ".hyodo" / "policy.toml"),
            "--shadow",
            "--root",
            str(tmp_path),
            "--json",
        ],
        input=_hook_payload("PostToolUse", "evt-shadow-3", "run-shadow-3", tmp_path),
    )
    assert result.exit_code == 0, result.output
    assert "[SHADOW, not blocking]" in result.stderr
    payload = json.loads(result.stdout)
    assert payload["decision"] == "UNOBSERVED"
    assert payload["shadow"] is True

    ledger = tmp_path / ".hyodo" / "agent-events.jsonl"
    events = [json.loads(line) for line in ledger.read_text().splitlines() if line.strip()]
    assert len(events) == 1
    assert events[0]["policy"]["shadow"] is True
    assert events[0]["policy"]["decision"] == "UNOBSERVED"
    assert events[0]["policy"]["reason"] == "policy_missing"


def test_event_record_shadow_malformed_payload_exits_zero(tmp_path: Path) -> None:
    policy_path = _write_deny_policy(tmp_path)
    result = runner.invoke(
        app,
        [
            "event",
            "record",
            "--stdin",
            "--hook",
            "claude-code",
            "--policy",
            str(policy_path),
            "--shadow",
            "--json",
        ],
        input=json.dumps({"not": "a hook payload"}),
    )
    assert result.exit_code == 0, result.output
    assert "[SHADOW, not blocking]" in result.stderr


def test_event_record_shadow_ledger_append_failure_exits_zero(tmp_path: Path) -> None:
    """A ledger the process cannot read/write must not turn --shadow blocking.

    Forcing this: put a *directory* where the ledger file belongs, so
    ``check_event_id`` hits an ``OSError`` reading it and reports
    ``ledger_unobserved`` before any append is attempted -- the ledger
    write failure path Required Change #1 explicitly names.
    """
    policy_path = _write_deny_policy(tmp_path)
    ledger_path = tmp_path / ".hyodo" / "agent-events.jsonl"
    ledger_path.mkdir(parents=True)

    result = runner.invoke(
        app,
        [
            "event",
            "record",
            "--stdin",
            "--hook",
            "claude-code",
            "--policy",
            str(policy_path),
            "--shadow",
            "--json",
        ],
        input=_hook_payload("PostToolUse", "evt-shadow-ledger", "run-shadow-ledger", tmp_path),
    )
    assert result.exit_code == 0, result.output
    assert "[SHADOW, not blocking]" in result.stderr
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["exit_code"] == 0
    assert payload["shadow"] is True
    assert payload["recorded"] is False


# --------------------------------------------------------------------------
# Judge findings: non-interactive consent, fire-and-forget hooks, unobserved steps
# --------------------------------------------------------------------------


def test_write_without_yes_is_refused_when_not_interactive(tmp_path: Path) -> None:
    """Silence is not consent: a non-TTY caller must pass --yes to write."""
    result = runner.invoke(app, ["connect", "github-actions", "--write", "--root", str(tmp_path)])
    assert result.exit_code == 1, result.output
    assert "confirmation_required" in result.output
    assert not (tmp_path / ".github" / "workflows" / "hyodo.yml").exists()
    assert not (tmp_path / ".hyodo" / "connect.json").exists()


def test_write_without_yes_json_is_refused_with_receipt(tmp_path: Path) -> None:
    result = runner.invoke(
        app, ["connect", "github-actions", "--write", "--json", "--root", str(tmp_path)]
    )
    assert result.exit_code == 1, result.output
    payload = json.loads(result.output)
    assert payload["ok"] is False
    assert payload["exit_code"] == 1
    assert payload["reasons"][0].startswith("confirmation_required")


def test_hook_event_that_fails_validation_never_blocks(tmp_path: Path) -> None:
    """PostToolUse is fire-and-forget: an unrecordable event exits 0, not 1."""
    (tmp_path / ".hyodo").mkdir()
    payload = {
        "hook_event_name": "PostToolUse",
        "session_id": "run-1",
        "tool_use_id": "evt-1",
        "tool_name": "WebFetch",
        "tool_input": {"url": "not-a-url"},
        "cwd": str(tmp_path),
    }
    result = runner.invoke(
        app,
        ["event", "record", "--stdin", "--hook", "claude-code", "--root", str(tmp_path), "--json"],
        input=json.dumps(payload),
    )
    assert result.exit_code == 0, result.output
    receipt = json.loads(result.output)
    assert receipt["ok"] is False
    assert receipt["exit_code"] == 0
    assert any("tool.urls" in reason for reason in receipt["reasons"])
    assert not (tmp_path / ".hyodo" / "agent-events.jsonl").exists()


def test_mapped_hook_event_tags_an_unobserved_step_index(tmp_path: Path) -> None:
    """An unreadable ledger yields a placeholder step_index that is tagged, not silent."""
    (tmp_path / ".hyodo").mkdir()
    (tmp_path / ".hyodo" / "agent-events.jsonl").mkdir()  # a directory cannot be read
    payload = {
        "hook_event_name": "PreToolUse",
        "session_id": "run-1",
        "tool_use_id": "evt-1",
        "tool_name": "Bash",
        "tool_input": {"command": "ls"},
        "cwd": str(tmp_path),
    }
    mapped, err = map_claude_code_hook_payload(payload, tmp_path)
    assert err is None
    assert mapped is not None
    assert mapped.raw["step_index"] == 0
    assert "step_index:unobserved" in mapped.raw["meta"]["tags"]


# --------------------------------------------------------------------------
# The hook is a signal, not a sandbox: say so where the hook is wired
# --------------------------------------------------------------------------

_BOUNDARY_PHRASE = "signal, not a sandbox"


def test_dry_run_states_that_the_hook_is_not_a_sandbox_once(tmp_path: Path) -> None:
    result = runner.invoke(app, ["connect", "claude-code", "--root", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert result.output.count(_BOUNDARY_PHRASE) == 1
    assert "permissions.deny" in result.output
    assert "HOST_CONTRACT.md" in result.output


def test_write_states_that_the_hook_is_not_a_sandbox_once(tmp_path: Path) -> None:
    result = runner.invoke(
        app, ["connect", "claude-code", "--write", "--yes", "--root", str(tmp_path)]
    )
    assert result.exit_code == 0, result.output
    assert result.output.count(_BOUNDARY_PHRASE) == 1


def test_json_output_carries_no_boundary_notice_and_no_new_keys(tmp_path: Path) -> None:
    dry = runner.invoke(app, ["connect", "claude-code", "--json", "--root", str(tmp_path / "a")])
    write = runner.invoke(
        app, ["connect", "claude-code", "--write", "--yes", "--json", "--root", str(tmp_path / "b")]
    )
    for result in (dry, write):
        assert result.exit_code == 0, result.output
        assert _BOUNDARY_PHRASE not in result.output
        json.loads(result.output)


def test_other_targets_do_not_print_the_claude_code_hook_notice(tmp_path: Path) -> None:
    for target in ("pre-commit", "github-actions"):
        dry = runner.invoke(app, ["connect", target, "--root", str(tmp_path / target)])
        write = runner.invoke(
            app, ["connect", target, "--write", "--yes", "--root", str(tmp_path / target)]
        )
        for result in (dry, write):
            assert result.exit_code == 0, result.output
            assert _BOUNDARY_PHRASE not in result.output, target


def test_early_exit_paths_do_not_print_the_notice(tmp_path: Path) -> None:
    status = runner.invoke(app, ["connect", "claude-code", "--status", "--root", str(tmp_path)])
    cursor = runner.invoke(app, ["connect", "cursor", "--root", str(tmp_path)])
    for result in (status, cursor):
        assert _BOUNDARY_PHRASE not in result.output


def test_connect_doc_opens_with_the_boundary_notice() -> None:
    doc = (Path(__file__).resolve().parents[1] / "docs" / "CONNECT.md").read_text(encoding="utf-8")
    head = "\n".join(doc.splitlines()[:14])
    assert _BOUNDARY_PHRASE in head
    assert "HOST_CONTRACT.md" in head


@pytest.mark.parametrize(
    "text",
    [
        "repos:\n- repo: https://example.invalid/a\n  rev: v1\n  hooks:\n  - id: a\n",
        "repos:  # ours\n    # note\n    - repo: https://example.invalid/a\n      hooks: []\n",
        "---\r\nfail_fast: true\r\nrepos:\r\n  - repo: local\r\n    hooks: []\r\n",
        "default_stages: [\n  commit,\n]\nrepos:\n- repo: local\n  hooks: []",
        "fail_fast: true\n",
        "",
        "---\n",
        "# only a note\n",
        '"repos":\n  - repo: local\n',
        "repos :\n  - repo: local\n",
        "  repos:\n    - repo: local\n",
        "repos: &r  # ours\n  - repo: local\n",
        "x: &x {a: 1}\n<<: *x\nrepos:\n  - repo: local\n",
        "repos:\n  -\n    repo: local\n",
    ],
)
def test_precommit_merge_keeps_every_entry(text: str) -> None:
    yaml = pytest.importorskip("yaml")
    before = yaml.safe_load(text) or {}
    merged = connect_mod.build_precommit_config(text)
    after = yaml.safe_load(merged)
    assert after["repos"][1:] == before.get("repos", [])
    assert after["repos"][0]["hooks"] == [{"id": "hyodo-check"}]
    assert {k: v for k, v in after.items() if k != "repos"} == {
        k: v for k, v in before.items() if k != "repos"
    }
    assert connect_mod.build_precommit_config(merged) == merged


@pytest.mark.parametrize(
    "text",
    [
        "repos: []\n",
        "repos: [{repo: local, hooks: []}]\n",
        "repos:\n  [{repo: local, hooks: []}]\n",
        "{repos: []}\n",
        "repos: *r\n",
        "repos: &r\n",
        "repos: null\n",
        "repos: local\n",
        "? repos\n: - repo: local\n",
        "x: &x\n  repos:\n    - repo: local\n<<: *x\n",
        "!!str repos:\n  - repo: local\n",
        "  fail_fast: true\n",
        "fail_fast: true\n...\n",
        "- repo: local\n",
        "a: 'b\n",
        'a: "\\UFFFFFFFF"\n',
        "a: \x01\n",
        "repos:\n  - repo: local\nrepos:\n  - repo: meta\n",
        "a: 1\n---\nrepos:\n  - repo: local\n",
    ],
)
def test_precommit_layout_that_cannot_be_extended_is_refused(tmp_path: Path, text: str) -> None:
    config = tmp_path / ".pre-commit-config.yaml"
    config.write_text(text, encoding="utf-8")
    for extra in ([], ["--write", "--yes"]):
        result = runner.invoke(app, ["connect", "pre-commit", "--root", str(tmp_path), *extra])
        assert result.exit_code == 2, result.output
    assert config.read_text(encoding="utf-8") == text
    assert not (tmp_path / ".hyodo").exists()


_MARKED = connect_mod.build_precommit_config(None).removeprefix("repos:\n")
_END = "  # hyodo:connect:end\n"


@pytest.mark.parametrize(
    "text",
    [
        "repos:\n" + _MARKED + "---\na: 1\n",
        "exclude: |\n" + _MARKED + "repos:\n  - repo: local\n    hooks: []\n",
        "exclude: |\n" + _MARKED,
        "repos:\n" + _MARKED + _MARKED,
        "repos:\n  # hyodo:connect:begin\n  - repo: local\n    hooks: []\n",
        "repos:\n  - repo: local\n    x: |\n      # hyodo:connect:begin\n      - a\n"
        "      # hyodo:connect:end\n    hooks: []\n",
        "repos: []\n" + _MARKED,
        # A second entry, another entry, an edited entry, and an entry that goes on.
        "repos:\n" + _MARKED.replace(_END, "  - repo: local\n    hooks: []\n" + _END),
        "repos:\n  # hyodo:connect:begin\n  - repo: local\n    hooks: []\n" + _END,
        "repos:\n" + _MARKED.replace(_END, "        args: [--json]\n" + _END),
        "repos:\n" + _MARKED + "      - id: other\n",
    ],
)
def test_misplaced_precommit_markers_are_refused(text: str) -> None:
    with pytest.raises(ValueError, match=r"not|more than one"):
        connect_mod.build_precommit_config(text)


def test_an_entry_with_the_wrong_indent_from_4_24_3_is_repaired() -> None:
    yaml = pytest.importorskip("yaml")
    rest = "- repo: local\n  hooks: []\n"
    merged = connect_mod.build_precommit_config("repos:\n" + _MARKED + rest)
    assert yaml.safe_load(merged)["repos"][1:] == [{"repo": "local", "hooks": []}]
    assert merged.endswith(rest)


def test_a_list_under_a_later_key_does_not_set_the_indent() -> None:
    text = "repos:\ndefault_stages:\n- commit\n"
    merged = connect_mod.build_precommit_config(text)
    assert connect_mod.build_precommit_config(merged) == merged


@pytest.mark.parametrize("rev", ["v4.0.0  # frozen", "'v4.0.0'", '"v4.0.0"', "0a1b2c3"])
def test_a_changed_rev_in_the_marked_entry_is_updated(rev: str) -> None:
    text = "repos:\n" + _MARKED + "  - repo: local\n    hooks: []\n"
    old = re.sub(r"rev: \S+", f"rev: {rev}", text)
    assert connect_mod.build_precommit_config(old) == text


@pytest.mark.parametrize("header", ["exclude: |", "exclude: >  # c", "ci:\n  a: |2"])
def test_block_text_without_a_final_newline_is_not_changed(header: str) -> None:
    text = f"{header}\n    ^vendor/"
    with pytest.raises(ValueError, match="would change"):
        connect_mod.build_precommit_config(text)
    assert connect_mod.build_precommit_config(text + "\n").startswith(text + "\nrepos:\n")
    assert connect_mod.build_precommit_config("exclude: ^vendor/").startswith("exclude: ^vendor/\n")


@pytest.mark.parametrize(
    "text",
    [
        "exclude: ^vendor/  # a |",
        "# note: |",
        "exclude: |\n  ^vendor/\nfail_fast: true",
        "exclude: |-\n  ^vendor/",
        "exclude: |",
        "exclude: &q\n  'a b'",
        "exclude: 'a |'",
        'exclude: "a\\"b"',
        "exclude: 'it''s'",
    ],
)
def test_other_files_without_a_final_newline_keep_their_values(text: str) -> None:
    yaml = pytest.importorskip("yaml")
    merged = yaml.safe_load(connect_mod.build_precommit_config(text))
    merged.pop("repos")
    assert merged == (yaml.safe_load(text) or {})


@pytest.mark.parametrize(
    "value",
    [
        '"a\\"\n  b"',
        "'it''s\n  b'",
        '"a\n  b"',
        '&q "a\n  b"',
        "!!str 'a\n  b'",
        "&q  # c\n\n  # d\n  'a\n  b'",
        '\n  "a\n  b"',
    ],
)
def test_a_quoted_value_that_spans_lines_is_kept(value: str) -> None:
    yaml = pytest.importorskip("yaml")
    for rest in ("", "repos:\n  - repo: local\n"):
        text = f"exclude: {value}\n{rest}"
        merged = connect_mod.build_precommit_config(text)
        assert yaml.safe_load(merged)["exclude"] == yaml.safe_load(text)["exclude"]
        assert connect_mod.build_precommit_config(merged) == merged


@pytest.mark.parametrize(
    "value",
    ["'a\n\n  repos:\n  - x: b'", "&q\n  !!str\n  'a\n  repos:\n  b'", "|\n  repos:\n  - a"],
)
def test_the_word_repos_in_another_value_is_not_the_list(value: str) -> None:
    yaml = pytest.importorskip("yaml")
    text = f"exclude: {value}\n"
    merged = yaml.safe_load(connect_mod.build_precommit_config(text))
    assert merged["exclude"] == yaml.safe_load(text)["exclude"]
    assert len(merged["repos"]) == 1


@pytest.mark.parametrize("rev", ["&v v4.24.3", "*v", "!!str v1", ">-", "{a: 1}", "'v1"])
def test_a_rev_that_is_not_a_plain_version_is_refused(rev: str) -> None:
    """Another entry can use the anchor, so replacing the line would break the file."""
    text = "repos:\n" + re.sub(r"rev: \S+", f"rev: {rev}", _MARKED)
    text += "  - repo: local\n    hooks:\n      - id: a\n        name: *v\n"
    with pytest.raises(ValueError, match="markers"):
        connect_mod.build_precommit_config(text)


@pytest.mark.parametrize("change", ["no backup", "odd backup", "adopted", "same backup"])
def test_a_record_never_decides_whether_a_backup_is_made(tmp_path: Path, change: str) -> None:
    """The record can be of an earlier version, incomplete, or of a file HyoDo only found."""
    write = ["connect", "claude-code", "--write", "--yes", "--root", str(tmp_path)]
    assert runner.invoke(app, write).exit_code == 0
    path, record = tmp_path / ".claude/settings.json", tmp_path / ".hyodo/connect.json"
    before = path.read_bytes()
    state = json.loads(record.read_text())
    for entry in state["targets"]["claude-code"]["files"]:
        if change == "no backup":
            del entry["backup"]
        elif change == "odd backup":
            entry["backup"] = [1]
    record.write_text(json.dumps(state))
    if change == "adopted":
        record.unlink()
        assert runner.invoke(app, write).exit_code == 0
        assert not path.with_name("settings.json.bak").exists()
    if change == "same backup":
        path.with_name("settings.json.bak").write_bytes(before)
        path.with_name("settings.json.bak").chmod(0o644)
    result = runner.invoke(app, [*write, "--shadow"])
    assert result.exit_code == 0, result.output
    name = "settings.json.bak" + (".1" if change == "same backup" else "")
    made = path.with_name(name)
    assert (made.read_bytes(), made.stat().st_mode & 0o777) == (before, 0o600)
    assert json.loads(record.read_text())["targets"]["claude-code"]["shadow"] is True
