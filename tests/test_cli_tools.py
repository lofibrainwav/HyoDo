"""Unit tests for CLI tool invocation helpers and check truth contract."""

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from typer.testing import CliRunner

from hyodo.cli.main import (
    GateResult,
    GateStatus,
    _missing_tool_result,
    _tool_cmd,
    app,
    collect_dashboard_evidence,
    collect_evidence_root_snapshot,
    find_repo_root,
    resolve_check_target,
    run_pyright_check,
    run_pytest_check,
    run_ruff_check,
)
from hyodo.gates import GATES_TRUST_ENV_VAR

runner = CliRunner()


@pytest.fixture(autouse=True)
def _preapprove_cli_execution_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep CLI helper tests focused on their target behavior after approval."""
    monkeypatch.setenv(GATES_TRUST_ENV_VAR, "1")


def test_tool_cmd_uses_current_interpreter():
    cmd = _tool_cmd("pytest", "tests", "-q", isolated=False)
    assert cmd[0] == sys.executable
    assert cmd[1:3] == ["-m", "pytest"]
    assert cmd[3:] == ["tests", "-q"]


def test_dashboard_evidence_is_versioned_and_preserves_raw_gate_statuses(tmp_path):
    ok = GateResult(GateStatus.PASS, "ok")
    safety = {
        "risk_score": 5,
        "source": "git diff HEAD",
        "findings": [],
    }
    with (
        patch("hyodo.cli.main.run_pyright_check", return_value=ok),
        patch("hyodo.cli.main.run_ruff_check", return_value=ok),
        patch("hyodo.cli.main.run_pytest_check", return_value=ok),
        patch("hyodo.cli.main.run_sbom_check", return_value=ok),
        patch("hyodo.cli.main.run_safety_scan", return_value=safety),
    ):
        evidence = collect_dashboard_evidence(tmp_path)
    assert evidence["schema_version"] == "hyodo.dashboard-evidence/v2"
    assert evidence["gates"]["typecheck"]["status"] == "PASS"
    assert evidence["gates"]["typecheck"]["pillar"] == "truth"
    assert evidence["gates"]["tests"]["pillar"] == "truth"
    assert evidence["gates"]["lint_format"]["pillar"] == "beauty"
    assert evidence["gates"]["sbom"]["pillar"] is None
    assert evidence["safety"]["risk_score"] == 5
    assert evidence["safety"]["source"] == "git diff HEAD"
    assert set(evidence["pillars"]) == {"in", "hyo", "yeong"}
    # The collection itself must leave a receipt in the local ledger.
    assert (tmp_path / ".hyodo" / "history.jsonl").exists()
    assert evidence["pillars"]["yeong"]["metrics"]["recorded_runs"] == 1


def test_dashboard_evidence_uses_user_gates_when_gates_toml_present(tmp_path):
    """Bring-Your-Own-Gates: .hyodo/gates.toml present -> evidence.gates uses
    the user's own gate names, not the fixed typecheck/lint_format/tests/sbom
    keys, and the built-in checkout gate functions are never called."""
    hyodo_dir = tmp_path / ".hyodo"
    hyodo_dir.mkdir()
    (hyodo_dir / "gates.toml").write_text(
        'schema = "hyodo.gates/v1"\n\n[gates.custom_tests]\npillar = "goodness"\ncommand = "true"\n',
        encoding="utf-8",
    )
    safety = {"risk_score": 5, "source": "git diff HEAD", "findings": []}
    with (
        patch("hyodo.cli.main.run_pyright_check") as pyright_mock,
        patch("hyodo.cli.main.run_ruff_check") as ruff_mock,
        patch("hyodo.cli.main.run_pytest_check") as pytest_mock,
        patch("hyodo.cli.main.run_sbom_check") as sbom_mock,
        patch("hyodo.cli.main.run_safety_scan", return_value=safety),
    ):
        evidence = collect_dashboard_evidence(tmp_path)

    assert set(evidence["gates"]) == {"custom_tests"}
    assert evidence["gates"]["custom_tests"]["status"] == "PASS"
    assert evidence["gates"]["custom_tests"]["pillar"] == "goodness"
    pyright_mock.assert_not_called()
    ruff_mock.assert_not_called()
    pytest_mock.assert_not_called()
    sbom_mock.assert_not_called()


def test_evidence_root_snapshot_does_not_execute_project_gates_or_history(tmp_path):
    ledger = tmp_path / ".hyodo" / "agent-events.jsonl"
    ledger.parent.mkdir()
    ledger.write_text("{not-json}\n", encoding="utf-8")
    evidence = collect_evidence_root_snapshot(tmp_path)
    assert evidence["gates"]["typecheck"]["status"] == "UNOBSERVED"
    assert evidence["gates"]["evidence_graph"]["status"] == "UNOBSERVED"
    assert evidence["safety"]["risk_score_state"] == "not_executed"
    assert not (tmp_path / ".hyodo" / "history.jsonl").exists()


def test_evidence_root_snapshot_shows_the_latest_history_receipt_without_running_gates(tmp_path):
    # 2026-11-04: the Kingdom board served an evidence root, so all six cards read
    # UNOBSERVED although the host had receipts with real gate outcomes.
    hyodo_dir = tmp_path / ".hyodo"
    hyodo_dir.mkdir()
    (hyodo_dir / "agent-events.jsonl").write_text("{not-json}\n", encoding="utf-8")
    history = hyodo_dir / "history.jsonl"
    old = {"measured_at": "2026-11-03T00:00:00+00:00", "gates": {"unit-tests": "FAIL"}}
    new = {
        "measured_at": "2026-11-04T10:39:50+00:00",
        "gates": {"unit-tests": "PASS", "friction-hyo": "FAIL", "odd": "WEIRD"},
        "pillars": {"unit-tests": "truth", "friction-hyo": "hyo"},
        "provenance": {"target_commit": "3dc7112de3f828740c71b15328f8b00999ed3e2c"},
    }
    history.write_text(json.dumps(old) + "\n" + json.dumps(new) + "\n", encoding="utf-8")
    before = history.read_text(encoding="utf-8")
    with (
        patch("hyodo.cli.main.run_pyright_check") as pyright_mock,
        patch("hyodo.cli.main.run_pytest_check") as pytest_mock,
        patch("hyodo.cli.main.run_safety_scan") as safety_mock,
    ):
        evidence = collect_evidence_root_snapshot(tmp_path)
    pyright_mock.assert_not_called()
    pytest_mock.assert_not_called()
    safety_mock.assert_not_called()
    gates = evidence["gates"]
    assert gates["unit-tests"]["status"] == "PASS"
    assert gates["unit-tests"]["pillar"] == "truth"
    assert gates["friction-hyo"]["status"] == "FAIL"
    assert gates["odd"]["status"] == "UNOBSERVED"
    assert "2026-11-04T10:39:50" in gates["unit-tests"]["message"]
    assert "3dc7112de" in gates["unit-tests"]["message"]
    assert "typecheck" not in gates
    assert evidence["safety"]["risk_score_state"] == "not_executed"
    assert history.read_text(encoding="utf-8") == before


def test_evidence_root_snapshot_ignores_an_unusable_history_receipt(tmp_path):
    hyodo_dir = tmp_path / ".hyodo"
    hyodo_dir.mkdir()
    (hyodo_dir / "agent-events.jsonl").write_text("{not-json}\n", encoding="utf-8")
    for body in ("", "{not-json}\n", json.dumps({"gates": {}}) + "\n"):
        (hyodo_dir / "history.jsonl").write_text(body, encoding="utf-8")
        evidence = collect_evidence_root_snapshot(tmp_path)
        assert evidence["gates"]["typecheck"]["status"] == "UNOBSERVED"


def test_dashboard_marks_safety_risk_not_measured_for_an_empty_change_set(tmp_path):
    ok = GateResult(GateStatus.PASS, "ok")
    safety = {"risk_score": 5, "source": "git status (no diff against HEAD)", "findings": []}
    with (
        patch("hyodo.cli.main.run_pyright_check", return_value=ok),
        patch("hyodo.cli.main.run_ruff_check", return_value=ok),
        patch("hyodo.cli.main.run_pytest_check", return_value=ok),
        patch("hyodo.cli.main.run_sbom_check", return_value=ok),
        patch("hyodo.cli.main.run_safety_scan", return_value=safety),
    ):
        evidence = collect_dashboard_evidence(tmp_path)
    assert evidence["safety"]["risk_score"] is None
    # A bare None cannot be told apart from "the scan never ran" - name the state.
    assert evidence["safety"]["risk_score_state"] == "no_scan_target"
    assert evidence["safety"]["source"] == "git status (no diff against HEAD)"


def test_dashboard_marks_safety_risk_measured_when_a_corpus_was_scanned(tmp_path):
    ok = GateResult(GateStatus.PASS, "ok")
    safety = {"risk_score": 5, "source": "git diff HEAD", "findings": []}
    with (
        patch("hyodo.cli.main.run_pyright_check", return_value=ok),
        patch("hyodo.cli.main.run_ruff_check", return_value=ok),
        patch("hyodo.cli.main.run_pytest_check", return_value=ok),
        patch("hyodo.cli.main.run_sbom_check", return_value=ok),
        patch("hyodo.cli.main.run_safety_scan", return_value=safety),
    ):
        evidence = collect_dashboard_evidence(tmp_path)
    assert evidence["safety"]["risk_score"] == 5
    assert evidence["safety"]["risk_score_state"] == "measured"


def test_run_pytest_check_uses_python_m_pytest(tmp_path):
    root = tmp_path
    (root / "tests").mkdir()
    mock_result = MagicMock(
        returncode=0,
        stdout="5 passed, 1 skipped in 0.01s\n\nSKIPPED [1] test_lane.py:4: integration lane disabled\n",
        stderr="",
    )
    with (
        patch("hyodo.cli.main._module_importable", return_value=True),
        patch("hyodo.cli.main.subprocess.run", return_value=mock_result) as run,
    ):
        result = run_pytest_check(root, verbose=False)
    assert result.status is GateStatus.PASS
    assert "passed" in result.message.lower()
    assert "integration lane disabled" in result.message
    cmd = run.call_args.args[0]
    assert cmd[0] == sys.executable
    assert cmd[1:3] == ["-m", "pytest"]
    assert cmd[-1] == "-ra"


def test_run_pyright_check_uses_host_interpreter_for_import_resolution(tmp_path):
    """Pyright must resolve dependencies from the interpreter running HyoDo."""
    ok = MagicMock(returncode=0, stdout="0 errors, 0 warnings\n", stderr="")
    with (
        patch("hyodo.cli.main._module_importable", return_value=True),
        patch("hyodo.cli.main.subprocess.run", return_value=ok) as run,
    ):
        result = run_pyright_check(tmp_path, verbose=False)

    assert result.status is GateStatus.PASS
    cmd = run.call_args.args[0]
    assert cmd[:4] == [sys.executable, "-I", "-m", "pyright"]
    assert cmd[4:6] == ["--pythonpath", sys.executable]
    assert cmd[6:] == ["hyodo"]


def test_missing_tool_soft_skip_without_root():
    result = _missing_tool_result("ruff", root=None)
    assert result.status is GateStatus.SKIP
    assert "skipped" in result.message


def test_missing_tool_is_unobserved_in_repo_mode(tmp_path):
    result = _missing_tool_result("ruff", root=tmp_path)
    assert result.status is GateStatus.UNOBSERVED_TOOL_UNAVAILABLE
    assert "not found" in result.message


def test_missing_tool_message_does_not_claim_execution(tmp_path):
    result = _missing_tool_result("pytest", root=tmp_path)
    assert "not executed" in result.message
    assert result.status not in {GateStatus.PASS, GateStatus.FAIL}


def test_ruff_unsupported_outside_hyodo_checkout():
    result = run_ruff_check(root=None)
    assert result.status is GateStatus.UNSUPPORTED
    assert "not executed" in result.message


def test_ruff_runs_lint_and_format_check(tmp_path):
    """Gate 2 must invoke both ruff check and ruff format --check."""
    ok = MagicMock(returncode=0, stdout="All checks passed!\n", stderr="")
    with (
        patch("hyodo.cli.main._module_importable", return_value=True),
        patch("hyodo.cli.main.subprocess.run", return_value=ok) as run,
    ):
        result = run_ruff_check(tmp_path, fix=False, verbose=False)
    assert result.status is GateStatus.PASS
    assert "format" in result.message.lower() or "lint" in result.message.lower()
    assert run.call_count == 2
    cmds = [c.args[0] for c in run.call_args_list]
    assert any(cmd[1:5] == ["-I", "-m", "ruff", "check"] for cmd in cmds)
    assert any(cmd[1:5] == ["-I", "-m", "ruff", "format"] and "--check" in cmd for cmd in cmds)
    assert all("--no-cache" in cmd for cmd in cmds)


def test_ruff_format_failure_fails_gate(tmp_path):
    """Lint pass + format fail must not green the ruff gate."""
    lint_ok = MagicMock(returncode=0, stdout="All checks passed!\n", stderr="")
    fmt_fail = MagicMock(returncode=1, stdout="Would reformat: hyodo/cli/main.py\n", stderr="")

    def side_effect(cmd, **_kwargs):
        if "format" in cmd:
            return fmt_fail
        return lint_ok

    with (
        patch("hyodo.cli.main._module_importable", return_value=True),
        patch("hyodo.cli.main.subprocess.run", side_effect=side_effect),
    ):
        result = run_ruff_check(tmp_path, fix=False, verbose=False)
    assert result.status is GateStatus.FAIL
    assert "format" in result.message.lower()


def test_resolve_check_target_missing(tmp_path):
    missing = tmp_path / "nope"
    with pytest.raises(FileNotFoundError):
        resolve_check_target(str(missing))


def test_find_repo_root_from_nested_path():
    # Real HyoDo checkout
    root = find_repo_root(Path(__file__).resolve())
    assert root is not None
    assert (root / "hyodo").is_dir()
    assert (root / "pyproject.toml").is_file()


def test_check_missing_path_exit_2():
    result = runner.invoke(app, ["check", "/tmp/hyodo-definitely-missing-path-xyz"])
    assert result.exit_code == 2
    assert "not a validation pass" in result.output.lower() or "Path not found" in result.output


def test_check_empty_dir_still_unobserved_exit_2(tmp_path):
    """An empty dir has no HyoDo checkout, no BYOG gates.toml, and nothing for the
    built-in default (general) gates to sample either -- still honest UNOBSERVED/2,
    never a false green.

    Behavior change (2026-09-07): previously this path printed
    "Not a HyoDo package checkout" guidance and fell through to the always-SKIP
    HyoDo-checkout preset. It now falls back to the same built-in general gates
    `--general` runs, which for a truly empty dir still find zero supported
    languages. The summary line keeps the wording "No project gates were
    executed" because the public smoke workflow greps for it; exit code 2
    (UNOBSERVED) is unchanged.
    """
    result = runner.invoke(app, ["check", str(tmp_path)])
    assert result.exit_code == 2
    assert "No project gates were executed" in result.output
    assert "This is not a validation pass" in result.output
    assert "All gates passed" not in result.output
    assert "All executed gates passed" not in result.output
    assert "All executed default gates passed" not in result.output


def test_check_generic_python_project_uses_sampled_default_gates(tmp_path):
    """A generic project (no .hyodo/gates.toml, not a HyoDo checkout) with a
    syntactically valid Python file must not be given up on -- it gets the
    built-in default (general) gates, clearly labeled as a sample, not a BYOG
    validation.

    Behavior change (2026-09-07): previously any project lacking both a HyoDo
    checkout footprint and a .hyodo/gates.toml was UNOBSERVED/exit 2 no matter
    what it actually contained (see git history for this test's prior
    "not_false_green" exit-2 assertion). It now runs the same sampled
    general gates `--general` exposes, so a project with real, parseable
    Python source now honestly PASSes (exit 0) instead of being reported
    as unmeasured.
    """
    (tmp_path / "pyproject.toml").write_text('[project]\nname="x"\nversion="0"\n', encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_x.py").write_text(
        "def test_x():\n    assert True\n", encoding="utf-8"
    )
    result = runner.invoke(app, ["check", str(tmp_path)])
    output = result.output.replace("\n", "")
    assert result.exit_code == 0
    assert "Default gates (built-in, sampled)" in output
    assert "All executed default gates passed" in output
    assert "not a full-project BYOG validation" in output


def test_check_generic_python_project_with_syntax_error_still_fails(tmp_path):
    """The default sampled fallback must still honestly FAIL on broken syntax,
    not just PASS everything unconditionally."""
    (tmp_path / "pyproject.toml").write_text('[project]\nname="x"\nversion="0"\n', encoding="utf-8")
    (tmp_path / "broken.py").write_text("def f(:\n    pass\n", encoding="utf-8")
    result = runner.invoke(app, ["check", str(tmp_path)])
    assert result.exit_code == 1
    assert "Some default gates failed" in result.output


def test_check_gates_toml_present_skips_default_fallback(tmp_path):
    """When a project has its own .hyodo/gates.toml (BYOG), the built-in default
    (general) fallback must step aside -- discovered project tools always win
    over the sampled built-in ones."""
    (tmp_path / ".hyodo").mkdir()
    (tmp_path / ".hyodo" / "gates.toml").write_text(
        'schema = "hyodo.gates/v1"\n\n[gates.ok]\npillar = "goodness"\ncommand = "true"\n',
        encoding="utf-8",
    )
    result = runner.invoke(app, ["check", str(tmp_path)])
    assert result.exit_code == 0
    assert "User gates:" in result.output
    assert "Default gates (built-in, sampled)" not in result.output


def test_check_path_targets_hyodo_checkout_from_other_cwd(tmp_path):
    """hyodo check /path/to/HyoDo must resolve that checkout (gates mocked — no nested pytest)."""
    hyodo_root = find_repo_root(Path(__file__).resolve())
    assert hyodo_root is not None
    from hyodo.cli.main import GateResult

    ok = GateResult(GateStatus.PASS, "ok")
    with (
        patch("hyodo.cli.main.run_pyright_check", return_value=ok) as p,
        patch("hyodo.cli.main.run_ruff_check", return_value=ok) as r,
        patch("hyodo.cli.main.run_pytest_check", return_value=ok) as t,
        patch("hyodo.cli.main.run_sbom_check", return_value=GateResult(GateStatus.SKIP, "no sbom")),
    ):
        result = runner.invoke(app, ["check", str(hyodo_root)])
    assert result.exit_code == 0
    assert "HyoDo checkout:" in result.output
    # Rich may wrap long absolute paths across lines; strip newlines before match.
    assert str(hyodo_root) in result.output.replace("\n", "")
    assert "All executed gates passed" in result.output
    assert "All gates passed" not in result.output
    # Gates must receive the resolved HyoDo root, not an empty/foreign cwd.
    assert p.call_args.args[0] == hyodo_root
    assert r.call_args.args[0] == hyodo_root
    assert t.call_args.args[0] == hyodo_root


def test_check_zero_executed_gates_never_exit_0():
    with (
        patch("hyodo.cli.main.run_pyright_check") as p,
        patch("hyodo.cli.main.run_ruff_check") as r,
        patch("hyodo.cli.main.run_pytest_check") as t,
        patch("hyodo.cli.main.run_sbom_check") as s,
        patch("hyodo.cli.main.find_repo_root", return_value=Path("/tmp/fake-hyodo")),
    ):
        from hyodo.cli.main import GateResult

        skip = GateResult(GateStatus.SKIP, "skipped")
        p.return_value = skip
        r.return_value = skip
        t.return_value = skip
        s.return_value = skip
        result = runner.invoke(app, ["check", "."])
    assert result.exit_code == 2
    assert "No project gates were executed" in result.output


def test_safe_default_high_finding_exit_0(tmp_path):
    sample = tmp_path / "tok.txt"
    sample.write_text("token = ghp_abcdefghijklmnopqrstuvwxyz012345\n", encoding="utf-8")
    result = runner.invoke(app, ["safe", str(sample)])
    assert result.exit_code == 0
    assert "secret" in result.output.lower() or "high" in result.output.lower()


def test_safe_strict_high_finding_exit_1(tmp_path):
    sample = tmp_path / "tok.txt"
    sample.write_text("token = ghp_abcdefghijklmnopqrstuvwxyz012345\n", encoding="utf-8")
    result = runner.invoke(app, ["safe", "--strict", str(sample)])
    assert result.exit_code == 1


def test_safe_strict_dangerous_command_exit_1(tmp_path):
    sample = tmp_path / "danger.txt"
    sample.write_text("please DROP DATABASE production;\n", encoding="utf-8")
    result = runner.invoke(app, ["safe", "--strict", str(sample)])
    assert result.exit_code == 1


def test_safe_strict_bare_rm_rf_root_exit_1(tmp_path):
    """Regression: bare `rm -rf /` (root) must be a high-severity strict blocker.

    Previously the rm_rf_root regex missed a root target at end of line, so this
    catastrophic command scanned clean. It must now exit 1 under --strict.
    """
    sample = tmp_path / "danger.txt"
    sample.write_text("sudo rm -rf /\n", encoding="utf-8")
    result = runner.invoke(app, ["safe", "--strict", str(sample)])
    assert result.exit_code == 1


def test_safe_strict_medium_only_exit_0(tmp_path):
    sample = tmp_path / "prod.txt"
    sample.write_text("kubectl apply -f deploy.yaml\n", encoding="utf-8")
    result = runner.invoke(app, ["safe", "--strict", str(sample)])
    assert result.exit_code == 0
    assert (
        "production" in result.output.lower()
        or "caution" in result.output.lower()
        or "high" in result.output.lower()
        or "medium" in result.output.lower()
        or "Risk" in result.output
    )


def test_safe_strict_clean_exit_0(tmp_path):
    sample = tmp_path / "clean.txt"
    sample.write_text("hello world plain notes\n", encoding="utf-8")
    result = runner.invoke(app, ["safe", "--strict", str(sample)])
    assert result.exit_code == 0


def test_safe_missing_path_exit_2():
    result = runner.invoke(app, ["safe", "/tmp/hyodo-safe-missing-path-xyz"])
    assert result.exit_code == 2


def test_safe_unreadable_file_exit_2(tmp_path):
    """Read/permission failure must exit 2 (scan failure), not silent exit 0."""
    sample = tmp_path / "unreadable.txt"
    sample.write_text("plain notes\n", encoding="utf-8")
    scan_result = {
        "source": f"error:read:{sample}",
        "findings": [],
        "rows": [
            ("Secrets exposure", "✅", "green"),
            ("Dangerous commands", "✅", "green"),
            ("Production impact", "✅", "green"),
            ("Rollback signal", "✅", "green"),
        ],
        "risk_score": 0,
        "level": "low",
        "action": "Low early-warning risk — final approval remains human",
    }
    with patch("hyodo.cli.main.run_safety_scan", return_value=scan_result):
        result = runner.invoke(app, ["safe", str(sample)])
    assert result.exit_code == 2
    assert "not a validation pass" in result.output.lower()
    assert "Scan failed" in result.output or "error:read:" in result.output


def test_safe_dir_with_oversize_file_shows_later_findings_and_is_not_a_pass(tmp_path):
    (tmp_path / "a_big.txt").write_text("x" * 200_001, encoding="utf-8")
    (tmp_path / "b_tok.txt").write_text(
        "token = ghp_abcdefghijklmnopqrstuvwxyz012345\n", encoding="utf-8"
    )
    result = runner.invoke(app, ["safe", str(tmp_path), "--max-files", "0"])
    assert result.exit_code == 2
    # Assert on short tokens: rich wraps long tmp paths at the CI terminal width.
    assert "secret/github_token" in result.output
    assert "Risk (incomplete scan): high" in result.output
    assert "Scan incomplete" in result.output
    assert "This is not a validation pass." in result.output
    # No green per-check rows for an incomplete scan.
    assert "✅" not in result.output
    quiet = runner.invoke(app, ["safe", str(tmp_path), "--max-files", "0", "--quiet"])
    assert quiet.exit_code == 2
    assert "1 high findings in observed files" in quiet.output
