"""Issue #687: a first approved `hyodo check` must not be UNOBSERVED for bytecode.

A first pytest run in a checkout without a `.gitignore` writes CPython's
bytecode cache (`__pycache__/*.pyc`) into the tree. That cache is derived from
source and is not itself a measured input, so its appearance must not read as
"target tree changed during the run". Every other change -- tracked source,
config, a stray `.pyc` outside `__pycache__`, any other untracked file -- still
does, and the verdict names what changed.
"""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hyodo.cli.main import app
from hyodo.gates import GATES_CONFIG_RELATIVE_PATH, GATES_TRUST_ENV_VAR
from hyodo.input_snapshot import git_input_digest
from hyodo.provenance import is_bytecode_cache, target_content_fingerprint

runner = CliRunner()
PY = shlex.quote(sys.executable)


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


@pytest.fixture
def clean_repo(tmp_path: Path) -> Path:
    """A committed, clean checkout with no `.gitignore` (the issue's shape)."""
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "t@t")
    _git(tmp_path, "config", "user.name", "t")
    (tmp_path / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_app.py").write_text(
        "from app import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n",
        encoding="utf-8",
    )
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "init")
    return tmp_path


def _write_gates(root: Path, body: str) -> None:
    config = root / GATES_CONFIG_RELATIVE_PATH
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text('schema = "hyodo.gates/v1"\n' + body, encoding="utf-8")
    _git(root, "add", str(GATES_CONFIG_RELATIVE_PATH))
    _git(root, "commit", "-qm", "gates")


def _check_json(root: Path) -> tuple[int, dict]:
    result = runner.invoke(app, ["check", str(root), "--json"])
    return result.exit_code, json.loads(result.output)


def _write_cache(root: Path) -> None:
    for relative in (
        "__pycache__/app.cpython-314.pyc",
        "tests/__pycache__/test_app.cpython-314-pytest-9.1.1.pyc",
    ):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\x00bytecode")


# -- the predicate ---------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("__pycache__/app.cpython-314.pyc", True),
        ("pkg/sub/__pycache__/m.cpython-310.opt-1.pyc", True),
        ("tests/__pycache__/test_x.cpython-314-pytest-9.1.1.pyc", True),
        ("app.pyc", False),  # importable sourceless module: a real input
        ("pkg/app.pyc", False),
        ("pkg/__pycache__/notes.txt", False),
        ("pkg/__pycache__/m.py", False),
        ("__pycache__.pyc", False),
    ],
)
def test_bytecode_cache_predicate_is_narrow(name: str, expected: bool) -> None:
    assert is_bytecode_cache(name) is expected


# -- the fingerprints --------------------------------------------------------


def test_fingerprints_ignore_an_appearing_bytecode_cache(clean_repo: Path) -> None:
    fingerprint = target_content_fingerprint(clean_repo)
    digest = git_input_digest(clean_repo)
    assert fingerprint["porcelain"] == ""
    _write_cache(clean_repo)
    assert target_content_fingerprint(clean_repo) == fingerprint
    assert git_input_digest(clean_repo) == digest


def test_fingerprints_still_see_everything_else(clean_repo: Path) -> None:
    _write_cache(clean_repo)
    fingerprint = target_content_fingerprint(clean_repo)
    digest = git_input_digest(clean_repo)

    # A non-bytecode file inside a cache directory is not a cache.
    (clean_repo / "__pycache__" / "notes.txt").write_text("x\n", encoding="utf-8")
    assert target_content_fingerprint(clean_repo) != fingerprint
    assert git_input_digest(clean_repo) != digest
    (clean_repo / "__pycache__" / "notes.txt").unlink()
    assert target_content_fingerprint(clean_repo) == fingerprint

    # A sourceless `.pyc` outside `__pycache__` is importable, so it is input.
    (clean_repo / "stray.pyc").write_bytes(b"\x00")
    assert target_content_fingerprint(clean_repo) != fingerprint
    assert git_input_digest(clean_repo) != digest
    (clean_repo / "stray.pyc").unlink()

    # Tracked source.
    (clean_repo / "app.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    assert target_content_fingerprint(clean_repo) != fingerprint
    assert git_input_digest(clean_repo) != digest


def test_a_committed_bytecode_file_is_still_tracked_input(clean_repo: Path) -> None:
    """The exclusion covers untracked caches only; a tracked file is history."""
    cache = clean_repo / "__pycache__" / "app.cpython-314.pyc"
    cache.parent.mkdir()
    cache.write_bytes(b"\x00one")
    _git(clean_repo, "add", "-f", str(cache))
    _git(clean_repo, "commit", "-qm", "commit a cache")
    fingerprint = target_content_fingerprint(clean_repo)
    digest = git_input_digest(clean_repo)
    cache.write_bytes(b"\x00two")
    assert target_content_fingerprint(clean_repo) != fingerprint
    assert git_input_digest(clean_repo) != digest


# -- the verdict ---------------------------------------------------------------


@pytest.fixture
def trusted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(GATES_TRUST_ENV_VAR, "1")
    # The cache must really be written for this to test the issue.
    monkeypatch.delenv("PYTHONDONTWRITEBYTECODE", raising=False)
    monkeypatch.delenv("PYTHONPYCACHEPREFIX", raising=False)


def test_first_real_pytest_run_in_a_clean_checkout_passes(clean_repo: Path, trusted: None) -> None:
    """The issue's reproduction: first run of a real pytest gate, no .gitignore."""
    _write_gates(
        clean_repo,
        f'\n[gates.pytest]\npillar = "truth"\ncommand = "{PY} -m pytest -q"\ntimeout = 120\n',
    )
    assert not list(clean_repo.rglob("*.pyc"))

    exit_code, payload = _check_json(clean_repo)

    assert list(clean_repo.rglob("__pycache__/*.pyc")), "pytest wrote no bytecode cache"
    assert payload["status"] == "PASS", payload
    assert exit_code == 0
    assert "target_changed_during_run" not in payload
    assert payload["gates"]["pytest"]["status"] == "PASS"
    assert payload["provenance"]["target_dirty"] is False
    # The raw git dirty bit flips (git sees the untracked cache); the content
    # comparison, not that bit, decides whether the target moved.
    assert payload["provenance_post"]["target_dirty"] is True


def test_real_source_change_mid_run_is_still_unobserved_and_named(
    clean_repo: Path, trusted: None
) -> None:
    script = "open('app.py', 'a').write('# edited mid-run')"
    _write_gates(
        clean_repo,
        f'\n[gates.edit]\npillar = "truth"\ncommand = "{PY} -c \\"{script}\\""\n',
    )

    exit_code, payload = _check_json(clean_repo)

    assert payload["status"] == "UNOBSERVED"
    assert exit_code == 2
    assert payload["exit_code"] == 2
    assert payload["target_changed_during_run"] is True
    assert "gates" not in payload
    assert payload["target_changes"] == ["app.py"]
    assert "app.py" in payload["verdict"]


def test_other_untracked_output_mid_run_is_unobserved_and_named(
    clean_repo: Path, trusted: None
) -> None:
    """A tool artifact HyoDo does not know (here `.coverage`) is not excused."""
    script = "open('.coverage', 'w').write('data')"
    _write_gates(
        clean_repo,
        f'\n[gates.cov]\npillar = "truth"\ncommand = "{PY} -c \\"{script}\\""\n',
    )

    exit_code, payload = _check_json(clean_repo)

    assert payload["status"] == "UNOBSERVED"
    assert exit_code == 2
    assert payload["target_changes"] == [".coverage"]


def test_human_output_names_the_changed_paths(clean_repo: Path, trusted: None) -> None:
    script = "open('.coverage', 'w').write('data')"
    _write_gates(
        clean_repo,
        f'\n[gates.cov]\npillar = "truth"\ncommand = "{PY} -c \\"{script}\\""\n',
    )

    result = runner.invoke(app, ["check", str(clean_repo)])
    flat = " ".join(result.output.split())

    assert result.exit_code == 2
    assert "HYODO UNOBSERVED" in flat
    assert "changed during the run" in flat
    assert ".coverage" in flat
    assert ".gitignore" in flat
