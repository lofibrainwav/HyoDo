"""Exception-branch coverage for the four HyoDo gate functions.

Each gate in ``hyodo.cli.main`` shells out through ``subprocess.run`` and
guards the call with three handlers: ``FileNotFoundError`` (tool binary
missing), ``subprocess.TimeoutExpired`` (tool exceeded its budget), and a
catch-all ``Exception``. These tests inject each failure via
``patch("hyodo.cli.main.subprocess.run", side_effect=...)`` and assert the
exact ``GateStatus`` and message the code produces.
"""

import subprocess
from unittest.mock import patch

import pytest

from hyodo.cli.main import (
    GateStatus,
    run_pyright_check,
    run_pytest_check,
    run_ruff_check,
    run_sbom_check,
)
from hyodo.gates import GATE_MESSAGE_TAIL_CHARS, GATE_REASON_TIMEOUT, PYTEST_GATE_TIMEOUT_SECONDS


def _pytest_root(tmp_path):
    """run_pytest_check requires a tests/ dir before it reaches subprocess."""
    (tmp_path / "tests").mkdir()
    return tmp_path


def _sbom_root(tmp_path):
    """run_sbom_check requires the SBOM script to exist to reach subprocess."""
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "generate_sbom.py").write_text("print('sbom')\n")
    return tmp_path


# ---------------------------------------------------------------------------
# Gate 1: run_pyright_check
# ---------------------------------------------------------------------------


def test_pyright_file_not_found(tmp_path):
    with (
        patch("hyodo.cli.main._module_importable", return_value=True),
        patch("hyodo.cli.main.subprocess.run", side_effect=FileNotFoundError()),
    ):
        result = run_pyright_check(tmp_path)
    # A missing executable was not an executed code failure.
    assert result.status is GateStatus.UNOBSERVED_TOOL_UNAVAILABLE
    assert result.message == (
        "pyright not found; gate not executed (install: pip install pyright or hyodo[dev])"
    )


def test_pyright_timeout(tmp_path):
    timeout = subprocess.TimeoutExpired(cmd=["pyright"], timeout=120)
    with (
        patch("hyodo.cli.main._module_importable", return_value=True),
        patch("hyodo.cli.main.subprocess.run", side_effect=timeout),
    ):
        result = run_pyright_check(tmp_path)
    assert result.status is GateStatus.FAIL
    assert result.message == "timeout (>120s)"


def test_pyright_generic_exception(tmp_path):
    with (
        patch("hyodo.cli.main._module_importable", return_value=True),
        patch("hyodo.cli.main.subprocess.run", side_effect=RuntimeError("boom")),
    ):
        result = run_pyright_check(tmp_path)
    assert result.status is GateStatus.FAIL
    assert result.message == "exception: boom"


# ---------------------------------------------------------------------------
# Gate 2: run_ruff_check
# ---------------------------------------------------------------------------


def test_ruff_file_not_found(tmp_path):
    with (
        patch("hyodo.cli.main._module_importable", return_value=True),
        patch("hyodo.cli.main.subprocess.run", side_effect=FileNotFoundError()),
    ):
        result = run_ruff_check(tmp_path)
    assert result.status is GateStatus.UNOBSERVED_TOOL_UNAVAILABLE
    assert result.message == (
        "ruff not found; gate not executed (install: pip install ruff or hyodo[dev])"
    )


def test_ruff_timeout(tmp_path):
    timeout = subprocess.TimeoutExpired(cmd=["ruff"], timeout=60)
    with (
        patch("hyodo.cli.main._module_importable", return_value=True),
        patch("hyodo.cli.main.subprocess.run", side_effect=timeout),
    ):
        result = run_ruff_check(tmp_path)
    assert result.status is GateStatus.FAIL
    assert result.message == "timeout (>60s)"


def test_ruff_generic_exception(tmp_path):
    with (
        patch("hyodo.cli.main._module_importable", return_value=True),
        patch("hyodo.cli.main.subprocess.run", side_effect=RuntimeError("boom")),
    ):
        result = run_ruff_check(tmp_path)
    assert result.status is GateStatus.FAIL
    assert result.message == "exception: boom"


# ---------------------------------------------------------------------------
# Gate 3: run_pytest_check
# ---------------------------------------------------------------------------


def test_pytest_file_not_found(tmp_path):
    root = _pytest_root(tmp_path)
    with (
        patch("hyodo.cli.main._module_importable", return_value=True),
        patch("hyodo.cli.main.subprocess.run", side_effect=FileNotFoundError()),
    ):
        result = run_pytest_check(root)
    assert result.status is GateStatus.UNOBSERVED_TOOL_UNAVAILABLE
    assert result.message == (
        "pytest not found; gate not executed (install: pip install pytest or hyodo[dev])"
    )


def test_pytest_timeout(tmp_path):
    root = _pytest_root(tmp_path)
    timeout = subprocess.TimeoutExpired(cmd=["pytest"], timeout=600)
    with (
        patch("hyodo.cli.main._module_importable", return_value=True),
        patch("hyodo.cli.main.subprocess.run", side_effect=timeout),
    ):
        result = run_pytest_check(root)
    # A timeout did not observe whether the tests pass: UNOBSERVED, not FAIL.
    assert result.status is GateStatus.SKIP
    assert result.reason == GATE_REASON_TIMEOUT
    assert result.execution_observed is True
    assert result.message == "timeout after 600s (result not observed)"


def test_pytest_default_timeout_is_600_seconds(tmp_path):
    root = _pytest_root(tmp_path)
    completed = subprocess.CompletedProcess(args=["pytest"], returncode=0, stdout="1 passed")
    with (
        patch("hyodo.cli.main._module_importable", return_value=True),
        patch("hyodo.cli.main.subprocess.run", return_value=completed) as run,
    ):
        run_pytest_check(root)
    assert run.call_args.kwargs["timeout"] == PYTEST_GATE_TIMEOUT_SECONDS == 600


def test_pytest_timeout_keeps_bounded_partial_output(tmp_path):
    root = _pytest_root(tmp_path)
    timeout = subprocess.TimeoutExpired(
        cmd=["pytest"],
        timeout=600,
        output=b"." * 5000 + b" [ 97%]\nPARTIAL_TAIL",
        stderr=b"",
    )
    with (
        patch("hyodo.cli.main._module_importable", return_value=True),
        patch("hyodo.cli.main.subprocess.run", side_effect=timeout),
    ):
        result = run_pytest_check(root)
    assert result.status is GateStatus.SKIP
    assert result.message.startswith("timeout after 600s (result not observed): ")
    assert "PARTIAL_TAIL" in result.message
    assert len(result.message) <= GATE_MESSAGE_TAIL_CHARS


def test_pytest_real_failure_stays_fail(tmp_path):
    root = _pytest_root(tmp_path)
    completed = subprocess.CompletedProcess(
        args=["pytest"], returncode=1, stdout="1 failed, 2 passed", stderr=""
    )
    with (
        patch("hyodo.cli.main._module_importable", return_value=True),
        patch("hyodo.cli.main.subprocess.run", return_value=completed),
    ):
        result = run_pytest_check(root)
    assert result.status is GateStatus.FAIL
    assert result.reason is None


def test_pytest_generic_exception(tmp_path):
    root = _pytest_root(tmp_path)
    with (
        patch("hyodo.cli.main._module_importable", return_value=True),
        patch("hyodo.cli.main.subprocess.run", side_effect=RuntimeError("boom")),
    ):
        result = run_pytest_check(root)
    assert result.status is GateStatus.FAIL
    assert result.message == "exception: boom"


# ---------------------------------------------------------------------------
# Gate 4: run_sbom_check
# ---------------------------------------------------------------------------


def test_sbom_skip_when_script_absent(tmp_path):
    # No scripts/generate_sbom.py exists: SKIP before any subprocess call.
    with patch("hyodo.cli.main.subprocess.run") as run:
        result = run_sbom_check(tmp_path)
    run.assert_not_called()
    assert result.status is GateStatus.SKIP
    assert result.message == "SBOM script not found; not executed"


def test_sbom_file_not_found_skips(tmp_path):
    # Environment failures must SKIP (never a false FAIL), like an absent script.
    root = _sbom_root(tmp_path)
    with patch("hyodo.cli.main.subprocess.run", side_effect=FileNotFoundError()):
        result = run_sbom_check(root)
    assert result.status is GateStatus.SKIP


def test_sbom_timeout_skips(tmp_path):
    root = _sbom_root(tmp_path)
    timeout = subprocess.TimeoutExpired(cmd=["python"], timeout=180)
    with patch("hyodo.cli.main.subprocess.run", side_effect=timeout):
        result = run_sbom_check(root)
    assert result.status is GateStatus.SKIP


def test_sbom_unexpected_exception_fails(tmp_path):
    root = _sbom_root(tmp_path)
    with patch("hyodo.cli.main.subprocess.run", side_effect=RuntimeError("boom")):
        result = run_sbom_check(root)
    assert result.status is GateStatus.FAIL
    assert "unexpected" in result.message


def test_sbom_oserror_skips(tmp_path):
    # A genuine OS/environment failure stays an honest SKIP, not a false FAIL.
    root = _sbom_root(tmp_path)
    with patch("hyodo.cli.main.subprocess.run", side_effect=OSError("disk full")):
        result = run_sbom_check(root)
    assert result.status is GateStatus.SKIP
    assert "environment" in result.message


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-q"]))
