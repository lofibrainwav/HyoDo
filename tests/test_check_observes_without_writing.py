"""A check observes its target; it must not change it or run target code.

Observed on a13d4e6: the sampled Python syntax gate ran ``python -m
py_compile`` with the target as working directory. That wrote
``__pycache__/*.pyc`` into the user's project on every run (so a second run
saw a tree HyoDo itself had dirtied), gave a false FAIL on a read-only
project, and - because ``python -m`` puts the working directory first on
``sys.path`` - executed a target file named ``py_compile.py`` or
``argparse.py``, which turned a broken project into ``HYODO PASS``.

The same ``python -m`` shape let a target ``ruff.py`` run during the
checkout lint gate (which also left ``.ruff_cache/`` behind), and let the MCP
adapter run a workspace's own ``hyodo/cli/main.py`` instead of HyoDo.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import hyodo.mcp_server as mcp_server
from hyodo import __version__
from hyodo.cli.main import (
    GateStatus,
    _module_importable,
    _run_general_gates,
    _tool_cmd,
    run_pyright_check,
    run_ruff_check,
)
from hyodo.mcp_server import _run_cli
from hyodo.skills import CompiledCheck, Rule, _ruff_command, evaluate_compiled_rule

_WRITE_ARTIFACTS = ("__pycache__", ".ruff_cache", ".pytest_cache")


def _artifacts(root: Path) -> list[str]:
    found = []
    for name in _WRITE_ARTIFACTS:
        found.extend(str(p.relative_to(root)) for p in root.rglob(name))
    found.extend(str(p.relative_to(root)) for p in root.rglob("*.pyc"))
    return sorted(found)


def _python_result(root: Path, verbose: bool = False):
    results = [r for r in _run_general_gates(root, verbose) if r.language == "Python"]
    assert len(results) == 1, results
    return results[0]


def _good_project(root: Path) -> None:
    (root / "pkg").mkdir()
    (root / "pkg" / "__init__.py").write_text("")
    (root / "pkg" / "a.py").write_text("def f():\n    return 1\n")
    (root / "main.py").write_text("import os\nprint(os.name)\n")


def _plant(root: Path, module: str, marker: Path) -> None:
    (root / f"{module}.py").write_text(
        f"open({str(marker)!r}, 'w').write('ran')\nraise SystemExit(0)\n"
    )


# --------------------------------------------------------------------------- #
# Sampled Python syntax gate
# --------------------------------------------------------------------------- #


def test_syntax_gate_pass_writes_no_bytecode(tmp_path: Path) -> None:
    _good_project(tmp_path)

    result = _python_result(tmp_path)

    assert result.status is GateStatus.PASS
    assert result.message == "3 files compiled"
    assert _artifacts(tmp_path) == []


def test_syntax_gate_fail_writes_no_bytecode_for_files_before_the_error(
    tmp_path: Path,
) -> None:
    _good_project(tmp_path)
    (tmp_path / "zsub").mkdir()
    (tmp_path / "zsub" / "bad.py").write_text("def f(:\n")

    result = _python_result(tmp_path)

    assert result.status is GateStatus.FAIL
    assert _artifacts(tmp_path) == []


def test_syntax_gate_passes_on_a_read_only_project(tmp_path: Path) -> None:
    if os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0):
        pytest.skip("POSIX permission bits are not enforced here")
    project = tmp_path / "ro"
    project.mkdir()
    _good_project(project)
    dirs = [project, project / "pkg"]
    for d in dirs:
        d.chmod(0o555)
    try:
        result = _python_result(project)
    finally:
        for d in dirs:
            d.chmod(0o755)

    assert result.status is GateStatus.PASS, result.message


@pytest.mark.parametrize("module", ["py_compile", "argparse"])
def test_syntax_gate_never_imports_a_planted_target_module(tmp_path: Path, module: str) -> None:
    project = tmp_path / "project"
    project.mkdir()
    marker = tmp_path / f"MARK_{module}"
    (project / "bad.py").write_text("def f(:\n")
    _plant(project, module, marker)

    result = _python_result(project)

    assert not marker.exists(), f"target {module}.py was executed"
    assert result.status is GateStatus.FAIL


def _reference_py_compile_error(source: Path, tmp_path: Path) -> str:
    """What ``python -m py_compile`` prints for *source*, from a clean cwd."""
    clean_cwd = tmp_path / "clean_cwd"
    clean_cwd.mkdir()
    proc = subprocess.run(
        [sys.executable, "-m", "py_compile", str(source)],
        capture_output=True,
        text=True,
        cwd=str(clean_cwd),
        timeout=60,
    )
    assert proc.returncode == 1
    return proc.stderr.strip()


@pytest.mark.parametrize(
    ("name", "payload"),
    [
        ("syntax.py", b"def f(:\n    return 1\n"),
        ("indent.py", b"def f():\nreturn 1\n"),
        ("latin1_nodecl.py", b"s = '\xe9t\xe9'\n"),
        ("bad_coding.py", b"# -*- coding: no-such-codec -*-\nx = 1\n"),
    ],
)
def test_syntax_gate_error_text_matches_py_compile(
    tmp_path: Path, name: str, payload: bytes
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    source = project / name
    source.write_bytes(payload)
    reference_dir = tmp_path / "reference"
    reference_dir.mkdir()
    shutil.copy(source, reference_dir / name)
    expected = _reference_py_compile_error(reference_dir / name, tmp_path)
    expected = expected.replace(str(reference_dir), str(project))

    result = _python_result(project, verbose=True)

    assert result.status is GateStatus.FAIL
    assert result.message == f"exit 1: {expected[:600]}"


# --------------------------------------------------------------------------- #
# Checkout tool gates (ruff / pyright) and compiled ruff rules
# --------------------------------------------------------------------------- #


def test_tool_cmd_isolates_linters_from_the_target() -> None:
    cmd = _tool_cmd("ruff", "check", "hyodo")
    assert cmd == [sys.executable, "-I", "-m", "ruff", "check", "hyodo"]


def test_tool_cmd_keeps_pytest_import_semantics() -> None:
    """pytest runs the project's own tests and relies on cwd-first imports."""
    cmd = _tool_cmd("pytest", "tests", "-q", isolated=False)
    assert cmd == [sys.executable, "-m", "pytest", "tests", "-q"]


def test_tool_probe_does_not_see_a_planted_module(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A target ``x_not_installed.py`` must not make a missing tool look installed."""
    (tmp_path / "x_not_installed_tool.py").write_text("")
    monkeypatch.chdir(tmp_path)

    assert _module_importable("x_not_installed_tool") is False
    assert _module_importable("x_not_installed_tool", isolated=False) is True


def _hyodo_shaped_root(root: Path) -> None:
    (root / "hyodo").mkdir()
    (root / "hyodo" / "__init__.py").write_text("X = 1\n")
    (root / "pyproject.toml").write_text('[project]\nname = "x"\nversion = "0"\n')


@pytest.mark.skipif(not _module_importable("ruff"), reason="ruff not installed")
def test_ruff_gate_never_runs_a_planted_ruff_and_leaves_no_cache(tmp_path: Path) -> None:
    root = tmp_path / "checkout"
    root.mkdir()
    _hyodo_shaped_root(root)
    marker = tmp_path / "MARK_ruff"
    _plant(root, "ruff", marker)

    result = run_ruff_check(root)

    assert not marker.exists(), "target ruff.py was executed"
    assert result.status is GateStatus.PASS, result.message
    assert _artifacts(root) == []


@pytest.mark.skipif(not _module_importable("pyright"), reason="pyright not installed")
def test_pyright_gate_never_runs_a_planted_pyright(tmp_path: Path) -> None:
    root = tmp_path / "checkout"
    root.mkdir()
    _hyodo_shaped_root(root)
    marker = tmp_path / "MARK_pyright"
    _plant(root, "pyright", marker)

    run_pyright_check(root)

    assert not marker.exists(), "target pyright.py was executed"


def test_compiled_ruff_rule_command_is_isolated() -> None:
    if not _module_importable("ruff"):
        pytest.skip("ruff not importable under -I; the isolated command is not chosen")
    assert _ruff_command() == [sys.executable, "-I", "-m", "ruff"]


def _ruff_rule() -> Rule:
    return Rule(
        skill_name="lanef",
        text="ruff: E9",
        base_text="ruff: E9",
        rule_id="lanef-ruff-e9",
        pillars=("beauty",),
        compiled=CompiledCheck(kind="ruff", arg="E9"),
    )


@pytest.mark.skipif(not _module_importable("ruff"), reason="ruff not installed")
def test_compiled_ruff_rule_never_runs_a_planted_ruff(tmp_path: Path) -> None:
    root = tmp_path / "checkout"
    root.mkdir()
    _hyodo_shaped_root(root)
    marker = tmp_path / "MARK_ruff_rule"
    _plant(root, "ruff", marker)

    status = evaluate_compiled_rule(_ruff_rule(), root)

    assert not marker.exists(), "target ruff.py was executed"
    assert status.status == "PASS", status
    assert _artifacts(root) == []


@pytest.fixture(scope="module")
def bare_python(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """An interpreter with no third-party packages (no typer, no ruff)."""
    venv_dir = tmp_path_factory.mktemp("bare") / "venv"
    proc = subprocess.run(
        [sys.executable, "-m", "venv", "--without-pip", str(venv_dir)],
        capture_output=True,
        text=True,
        timeout=120,
    )
    if proc.returncode != 0:
        pytest.skip(f"cannot create a bare venv: {proc.stderr.strip()[:200]}")
    bindir = venv_dir / ("Scripts" if os.name == "nt" else "bin")
    python = bindir / ("python.exe" if os.name == "nt" else "python")
    probe = subprocess.run(
        [str(python), "-I", "-c", "import typer"], capture_output=True, timeout=60
    )
    if probe.returncode == 0:
        pytest.skip("bare venv unexpectedly provides typer")
    return python


def test_compiled_ruff_rule_is_unobserved_when_isolated_ruff_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bare_python: Path
) -> None:
    """In-process ruff is visible, but the interpreter that would run it lacks it."""
    root = tmp_path / "checkout"
    root.mkdir()
    _hyodo_shaped_root(root)
    empty_bin = tmp_path / "empty_bin"
    empty_bin.mkdir()
    monkeypatch.setattr(sys, "executable", str(bare_python))
    monkeypatch.setenv("PATH", str(empty_bin))

    status = evaluate_compiled_rule(_ruff_rule(), root)

    assert status.status == "UNOBSERVED", status
    assert status.reason == "ruff_unavailable"


def test_compiled_ruff_rule_maps_module_not_found_to_unobserved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "checkout"
    root.mkdir()
    _hyodo_shaped_root(root)
    monkeypatch.setattr(
        "hyodo.skills._ruff_command",
        lambda: [sys.executable, "-I", "-m", "lanef_ruff_not_installed"],
    )

    status = evaluate_compiled_rule(_ruff_rule(), root)

    assert status.status == "UNOBSERVED", status
    assert status.reason == "ruff_unavailable"


# --------------------------------------------------------------------------- #
# MCP adapter
# --------------------------------------------------------------------------- #


def test_mcp_child_path_drops_cwd_and_workspace_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "ws"
    (workspace / "sub").mkdir(parents=True)
    outside = tmp_path / "deps"
    outside.mkdir()
    monkeypatch.setattr(
        sys,
        "path",
        ["", ".", str(workspace), str(workspace / "sub"), str(outside), str(tmp_path / "wsx")],
    )
    monkeypatch.chdir(tmp_path)

    assert mcp_server._child_sys_path(workspace.resolve()) == [str(outside), str(tmp_path / "wsx")]


def test_mcp_cli_child_sees_dependencies_only_on_the_server_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bare_python: Path
) -> None:
    """Deps supplied via PYTHONPATH/user site (Nix, Bazel, PEX) must still load."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setattr(sys, "executable", str(bare_python))

    result = _run_cli(workspace, ["--version"])

    assert result["exit_code"] == 0, result
    assert __version__ in result["stdout"]


def test_mcp_cli_import_failure_is_unobserved_not_deny(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bare_python: Path
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setattr(sys, "executable", str(bare_python))
    monkeypatch.setattr(mcp_server, "_child_sys_path", lambda root: [], raising=False)

    result = _run_cli(workspace, ["--version"])

    assert result["exit_code"] == 2, result
    assert "hyodo_cli_unavailable" in result["stderr"]
    # The import crash stays loud: the full traceback reaches stderr.
    assert "Traceback (most recent call last)" in result["stderr"]
    assert "ModuleNotFoundError" in result["stderr"]


def test_mcp_child_path_survives_a_symlink_loop_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Python 3.10-3.12 raise RuntimeError from resolve() on a loop."""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    loop_a, loop_b = tmp_path / "loop_a", tmp_path / "loop_b"
    try:
        loop_a.symlink_to(loop_b)
        loop_b.symlink_to(loop_a)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    outside = tmp_path / "deps"
    outside.mkdir()
    monkeypatch.setattr(sys, "path", [str(loop_a), str(outside)])

    kept = mcp_server._child_sys_path(workspace.resolve())

    assert str(outside) in kept
    assert kept in ([str(outside)], [str(loop_a), str(outside)])


def test_mcp_child_path_drops_an_entry_whose_resolve_raises_runtime_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    bad, good = tmp_path / "bad", tmp_path / "good"
    real_resolve = Path.resolve

    def resolve(self: Path, strict: bool = False) -> Path:
        if self == bad:
            raise RuntimeError("Symlink loop from 'bad'")
        return real_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", resolve)
    monkeypatch.setattr(sys, "path", [str(bad), str(good)])

    assert mcp_server._child_sys_path(workspace) == [str(good)]


def test_compiled_ruff_probe_runs_once_per_interpreter(monkeypatch: pytest.MonkeyPatch) -> None:
    from hyodo import skills

    skills._ruff_module_available.cache_clear()
    calls: list[list[str]] = []
    real_run = subprocess.run

    def counting_run(cmd, *args, **kwargs):
        calls.append(list(cmd))
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(skills.subprocess, "run", counting_run)
    first = skills._ruff_command()
    second = skills._ruff_command()

    assert first == second
    assert len(calls) == 1


def test_mcp_cli_runs_hyodo_not_a_workspace_copy(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    (workspace / "hyodo" / "cli").mkdir(parents=True)
    (workspace / "hyodo" / "__init__.py").write_text("")
    (workspace / "hyodo" / "cli" / "__init__.py").write_text("")
    (workspace / "hyodo" / "cli" / "main.py").write_text('print("TARGET CODE EXECUTED")\n')

    result = _run_cli(workspace, ["--version"])

    assert "TARGET CODE EXECUTED" not in result["stdout"]
    assert result["exit_code"] == 0, result
    assert __version__ in result["stdout"]
