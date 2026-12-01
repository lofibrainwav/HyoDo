"""Issue #687: a first approved `hyodo check` must not be UNOBSERVED for bytecode.

A first pytest run in a checkout without a `.gitignore` used to write CPython's
bytecode cache (`__pycache__/*.pyc`) into the tree, which the tree-integrity
comparison correctly saw as a change. The comparison stays exactly as strict:
instead, approved gates run with `PYTHONDONTWRITEBYTECODE=1` (unless the
environment already sets it), so a Python gate no longer writes the cache.
Any file a gate does write -- a forged `.pyc` included -- is still a change,
and the verdict names what changed.
"""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hyodo.cli.main import _porcelain_changes, _unquote_git_path, app
from hyodo.gates import (
    BYTECODE_ENV_VAR,
    GATES_CONFIG_RELATIVE_PATH,
    GATES_TRUST_ENV_VAR,
    _build_env,
)
from hyodo.input_snapshot import git_input_digest
from hyodo.provenance import target_content_fingerprint

runner = CliRunner()
PY = shlex.quote(sys.executable)
SPACED = "unit tests"
NOTE = "\ub178\ud2b8"  # Korean for "note"
HANGUL = "\ud14c\uc2a4\ud2b8"  # Korean for "test", kept as escapes (English-only rule)


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


@pytest.fixture
def clean_repo(tmp_path: Path) -> Path:
    """A committed, clean checkout with no `.gitignore` (the issue's shape).

    Tests also live under a spaced and a Hangul directory, whose paths git
    C-quotes in `git status --porcelain`.
    """
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "t@t")
    _git(tmp_path, "config", "user.name", "t")
    (tmp_path / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    for index, directory in enumerate(("tests", SPACED, HANGUL)):
        (tmp_path / directory).mkdir()
        (tmp_path / directory / f"test_app_{index}.py").write_text(
            "from app import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n",
            encoding="utf-8",
        )
    (tmp_path / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\npythonpath = ["."]\n'
        f'testpaths = ["tests", "{SPACED}", "{HANGUL}"]\n',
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


def _python_gate(name: str, script: str) -> str:
    """A gate running `python -c <script>`; *script* must not contain `"` or `\\`."""
    return f'\n[gates.{name}]\npillar = "truth"\ncommand = "{PY} -c \\"{script}\\""\n'


def _check_json(root: Path) -> tuple[int, dict]:
    result = runner.invoke(app, ["check", str(root), "--json"])
    return result.exit_code, json.loads(result.output)


@pytest.fixture
def trusted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(GATES_TRUST_ENV_VAR, "1")
    # Start from an environment that does not already suppress bytecode, so the
    # tests observe what HyoDo itself sets.
    monkeypatch.delenv(BYTECODE_ENV_VAR, raising=False)
    monkeypatch.delenv("PYTHONPYCACHEPREFIX", raising=False)


# -- strictness is unchanged -------------------------------------------------


def test_fingerprints_still_see_an_appearing_bytecode_cache(clean_repo: Path) -> None:
    """The comparison has no bytecode exemption: a cache file is a change."""
    fingerprint = target_content_fingerprint(clean_repo)
    digest = git_input_digest(clean_repo)
    cache = clean_repo / "__pycache__" / "app.cpython-314.pyc"
    cache.parent.mkdir()
    cache.write_bytes(b"\x00bytecode")
    assert target_content_fingerprint(clean_repo) != fingerprint
    assert git_input_digest(clean_repo) != digest


# -- the gate environment ------------------------------------------------------


def test_gate_env_suppresses_bytecode_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(BYTECODE_ENV_VAR, raising=False)
    env = _build_env(())
    assert env is not None
    assert env[BYTECODE_ENV_VAR] == "1"


def test_gate_env_keeps_a_value_the_user_already_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(BYTECODE_ENV_VAR, "")
    env = _build_env(())
    assert env is not None
    assert env[BYTECODE_ENV_VAR] == ""


def test_gate_env_prefix_still_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(BYTECODE_ENV_VAR, raising=False)
    env = _build_env((f"{BYTECODE_ENV_VAR}=", "FOO=bar"))
    assert env is not None
    assert env[BYTECODE_ENV_VAR] == ""
    assert env["FOO"] == "bar"


# -- the verdict ---------------------------------------------------------------


def test_first_real_pytest_run_in_a_clean_checkout_passes(clean_repo: Path, trusted: None) -> None:
    """The issue's reproduction: first run of a real pytest gate, no .gitignore."""
    _write_gates(
        clean_repo,
        f'\n[gates.pytest]\npillar = "truth"\ncommand = "{PY} -m pytest -q"\ntimeout = 120\n',
    )

    exit_code, payload = _check_json(clean_repo)

    assert payload["gates"]["pytest"]["status"] == "PASS", payload
    assert payload["status"] == "PASS", payload
    assert exit_code == 0
    assert "target_changed_during_run" not in payload
    assert not list(clean_repo.rglob("*.pyc"))
    # Nothing untracked appeared, so the tree is as clean after as before.
    assert payload["provenance"]["target_dirty"] is False
    assert payload["provenance_post"]["target_dirty"] is False


def test_a_gate_written_bytecode_file_is_unobserved(clean_repo: Path, trusted: None) -> None:
    """A forged cache that would change behaviour (unchecked-hash pyc) is caught."""
    script = (
        "import importlib.util, os, py_compile, tempfile; "
        "d = tempfile.mkdtemp(); s = os.path.join(d, 'app.py'); "
        "open(s, 'w').write('def add(a, b): return 42'); "
        "py_compile.compile(s, cfile=importlib.util.cache_from_source('app.py'), "
        "invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)"
    )
    _write_gates(clean_repo, _python_gate("forge", script))

    exit_code, payload = _check_json(clean_repo)

    assert list((clean_repo / "__pycache__").glob("app.*.pyc")), "forged pyc not written"
    assert payload["status"] == "UNOBSERVED"
    assert exit_code == 2
    assert payload["exit_code"] == 2
    assert "gates" not in payload
    assert payload["target_changes"] == ["__pycache__/"]


def test_real_source_change_mid_run_is_still_unobserved_and_named(
    clean_repo: Path, trusted: None
) -> None:
    _write_gates(clean_repo, _python_gate("edit", "open('app.py', 'a').write('# edited')"))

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
    """A tool artifact (here `.coverage`) is a change, never excused."""
    _write_gates(clean_repo, _python_gate("cov", "open('.coverage', 'w').write('data')"))

    exit_code, payload = _check_json(clean_repo)

    assert payload["status"] == "UNOBSERVED"
    assert exit_code == 2
    assert payload["target_changes"] == [".coverage"]


def test_changed_paths_with_spaces_and_hangul_are_named_unquoted(
    clean_repo: Path, trusted: None
) -> None:
    script = f"open('{SPACED}/new file.txt', 'w').write('x'); open('{HANGUL}/{NOTE}.txt', 'w').write('x')"
    _write_gates(clean_repo, _python_gate("write", script))

    exit_code, payload = _check_json(clean_repo)

    assert exit_code == 2
    assert payload["target_changes"] == [f"{SPACED}/new file.txt", f"{HANGUL}/{NOTE}.txt"]


def test_human_output_names_the_changed_paths(clean_repo: Path, trusted: None) -> None:
    _write_gates(clean_repo, _python_gate("cov", "open('.coverage', 'w').write('data')"))

    result = runner.invoke(app, ["check", str(clean_repo)])
    flat = " ".join(result.output.split())

    assert result.exit_code == 2
    assert "HYODO UNOBSERVED" in flat
    assert "changed during the run" in flat
    assert ".coverage" in flat
    assert ".gitignore" in flat


# -- porcelain parsing ---------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("app.py", "app.py"),
        ('"unit tests/__pycache__/"', "unit tests/__pycache__/"),
        ('"\\355\\205\\214\\354\\212\\244\\355\\212\\270/x.py"', HANGUL + "/x.py"),
        ('"a\\"b\\\\c\\td"', 'a"b\\c\td'),
    ],
)
def test_unquote_git_path(raw: str, expected: str) -> None:
    assert _unquote_git_path(raw) == expected


def test_porcelain_changes_survive_the_stripped_first_line() -> None:
    before = ""
    after = 'M app.py\n?? "unit tests/x y.txt"'  # leading space of " M" stripped
    assert _porcelain_changes(before, after) == [
        ("M", "app.py"),
        ("??", "unit tests/x y.txt"),
    ]
