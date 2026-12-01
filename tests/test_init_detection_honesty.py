"""`hyodo init` detection must be accurate and its hints must not lie.

Each case is a small project layout a first-time user might have. Detection
proposes a gate only from a declaration HyoDo can read; everything else it
sees is reported as a hint, never turned into a gate, and never run.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hyodo.cli.main import app
from hyodo.gates import (
    detect_project_gates,
    detect_project_markers,
    load_gates_config,
    python_test_dirs,
    unrun_python_tests,
)

runner = CliRunner()
TEST_BODY = "def test_ok():\n    assert True\n"


def _flat(output: str) -> str:
    return " ".join(output.split())


def _write(root: Path, files: dict[str, str | bytes]) -> None:
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")


def _gate_names(root: Path) -> set[str]:
    config = load_gates_config(root)
    return set() if config is None else {gate.name for gate in config.gates}


# -- 1. unreadable files never crash init -----------------------------------


def test_init_survives_a_non_utf8_pyproject(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "pyproject.toml": b'[project]\nname = "a"\nauthors = [{name = "Jos\xe9"}]\n'
            b"[tool.pytest.ini_options]\n",
            "tests/test_a.py": TEST_BODY,
        },
    )

    result = runner.invoke(app, ["init", str(tmp_path)])
    flat = _flat(result.output)

    assert result.exit_code == 0, result.output
    assert result.exception is None
    assert "pyproject.toml is not UTF-8 text" in flat
    assert "HyoDo did not use it to propose gates" in flat
    assert not (tmp_path / ".hyodo" / "gates.toml").exists()
    assert "Files named test_*.py or *_test.py found in tests/" in flat


def test_init_survives_a_non_utf8_makefile_and_still_reads_its_targets(tmp_path: Path) -> None:
    _write(tmp_path, {"Makefile": b"# Author: Jos\xe9\ntest:\n\tpython -m pytest\n"})

    result = runner.invoke(app, ["init", str(tmp_path)])

    assert result.exit_code == 0, result.output
    assert result.exception is None
    assert _gate_names(tmp_path) == {"make-test"}


def test_nested_non_utf8_files_are_reported_not_raised(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "svc/pyproject.toml": b"# Jos\xe9\n[tool.pytest.ini_options]\n",
            "lib/Makefile": b"# Jos\xe9\ntest:\n\ttrue\n",
        },
    )
    problems: list[str] = []

    detected = detect_project_gates(tmp_path, problems=problems)

    assert "lib-make-test" in detected
    assert "svc-pytest" not in detected
    assert any(p.startswith("svc/pyproject.toml is not UTF-8 text") for p in problems)


def test_bom_pyproject_is_reported_instead_of_guessed(tmp_path: Path) -> None:
    _write(tmp_path, {"pyproject.toml": '\ufeff[project]\nname = "a"\n[tool.pytest.ini_options]\n'})
    problems: list[str] = []

    detected = detect_project_gates(tmp_path, problems=problems)

    assert detected == {}
    assert problems == [
        "pyproject.toml starts with a UTF-8 byte-order mark, which TOML parsers "
        "(pytest's included) reject; HyoDo did not use it to propose gates."
    ]


def test_invalid_toml_is_reported(tmp_path: Path) -> None:
    _write(tmp_path, {"pyproject.toml": "[tool.pytest\n"})
    problems: list[str] = []

    assert detect_project_gates(tmp_path, problems=problems) == {}
    assert len(problems) == 1
    assert problems[0].startswith("pyproject.toml is not valid TOML (")


def test_non_utf8_setup_cfg_is_reported(tmp_path: Path) -> None:
    _write(tmp_path, {"setup.cfg": b"[metadata]\nauthor = Jos\xe9\n\n[tool:pytest]\n"})
    problems: list[str] = []

    assert detect_project_gates(tmp_path, problems=problems) == {}
    assert any(p.startswith("setup.cfg is not UTF-8 text") for p in problems)


# -- 2. pyproject.toml is parsed, not substring-matched -----------------------


def test_a_tool_named_only_in_a_comment_is_not_a_declaration(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "a"\n'
            'description = "Not mypy, not pyright, not ruff"\n'
            "# We use unittest, not pytest.\n"
        },
    )

    assert detect_project_gates(tmp_path) == {}


@pytest.mark.parametrize(
    ("pyproject", "expected_source"),
    [
        ('[tool.pytest.ini_options]\ntestpaths = ["tests"]\n', "[tool.pytest.ini_options]"),
        ("[tool.pytest]\nminversion = '9.0'\n", "[tool.pytest]"),
        (
            '[project.optional-dependencies]\ndev = ["pytest>=8"]\n',
            "[project.optional-dependencies] dev",
        ),
        (
            '[dependency-groups]\ndev = ["pytest>=8", {include-group = "x"}]\nx = []\n',
            "[dependency-groups] dev",
        ),
        (
            '[tool.poetry.group.dev.dependencies]\npytest = "^8"\n',
            "[tool.poetry.group.dev.dependencies]",
        ),
        ('[tool.poetry.dev-dependencies]\nPyTest = "^8"\n', "[tool.poetry.dev-dependencies]"),
        ('[tool.hatch.envs.test]\ndependencies = ["pytest"]\n', "[tool.hatch.envs.test]"),
        ('[tool.pdm.dev-dependencies]\ntest = ["pytest"]\n', "[tool.pdm.dev-dependencies] test"),
        ('[project]\nname = "a"\ndependencies = ["pytest-cov"]\n', "[project] dependencies"),
    ],
)
def test_pytest_declarations_in_pyproject(
    tmp_path: Path, pyproject: str, expected_source: str
) -> None:
    _write(tmp_path, {"pyproject.toml": pyproject})

    detected = detect_project_gates(tmp_path)

    assert detected["pytest"] == {
        "pillar": "truth",
        "command": "pytest -q",
        "source": f"pyproject.toml ({expected_source})",
    }


def test_other_python_tools_are_parsed_from_tables_and_dependencies(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "a"\ndependencies = ["mypy-extensions"]\n'
            '[project.optional-dependencies]\nlint = ["ruff==0.6"]\n'
            "[tool.pyright]\nstrict = []\n"
        },
    )

    detected = detect_project_gates(tmp_path)

    assert set(detected) == {"ruff", "pyright"}  # mypy-extensions is not mypy
    assert detected["ruff"]["command"] == "ruff check"
    assert detected["pyright"]["source"] == "pyproject.toml ([tool.pyright])"


# -- 3. nested subprojects read pytest's own config files ---------------------


@pytest.mark.parametrize(
    ("filename", "body"),
    [
        ("pytest.ini", "[pytest]\n"),
        ("tox.ini", "[tox]\nenvlist = py\n\n[pytest]\ntestpaths = tests\n"),
        ("setup.cfg", "[metadata]\nname = w\n\n[tool:pytest]\n"),
    ],
)
def test_nested_pytest_config_file_proposes_a_nested_gate(
    tmp_path: Path, filename: str, body: str
) -> None:
    _write(tmp_path, {f"services/worker/{filename}": body})

    detected = detect_project_gates(tmp_path)

    assert detected == {
        "services-worker-pytest": {
            "pillar": "truth",
            "command": "bash -c 'cd services/worker && pytest -q'",
            "source": f"services/worker/{filename}",
        }
    }


def test_init_monorepo_with_two_declared_subprojects_has_no_unrun_hint(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "services/api/pyproject.toml": '[project]\nname = "api"\n[tool.pytest.ini_options]\n',
            "services/api/tests/test_api.py": TEST_BODY,
            "services/worker/pytest.ini": "[pytest]\n",
            "services/worker/tests/test_w.py": TEST_BODY,
        },
    )

    result = runner.invoke(app, ["init", str(tmp_path)])

    assert result.exit_code == 0, result.output
    assert _gate_names(tmp_path) == {"services-api-pytest", "services-worker-pytest"}
    assert "no proposed gate runs them" not in _flat(result.output)


# -- 4. the init hint says what was checked and what was seen -----------------


@pytest.mark.parametrize(
    ("files", "seen"),
    [
        ({"requirements-dev.txt": "pytest==8.3.0\n"}, "pytest in requirements-dev.txt"),
        ({"Pipfile": '[packages]\n\n[dev-packages]\npytest = "*"\n'}, "pytest in Pipfile"),
        ({"tox.ini": "[tox]\n\n[testenv]\ncommands = pytest\n"}, "tox.ini [testenv]"),
        ({"noxfile.py": "import nox\n"}, "noxfile.py"),
        ({"conftest.py": "import pytest\n"}, "conftest.py"),
    ],
)
def test_init_hint_names_what_it_saw_but_does_not_propose(
    tmp_path: Path, files: dict[str, str], seen: str
) -> None:
    _write(tmp_path, {**files, "tests/test_a.py": TEST_BODY})

    result = runner.invoke(app, ["init", str(tmp_path)])
    flat = _flat(result.output)

    assert result.exit_code == 0, result.output
    assert not (tmp_path / ".hyodo" / "gates.toml").exists()
    assert (
        "Files named test_*.py or *_test.py found in tests/, but no proposed gate runs them."
        in flat
    )
    assert "HyoDo proposes a pytest gate only where pytest is declared" in flat
    assert f"HyoDo also saw {seen}; it reads these as hints only" in flat
    assert "does not propose a gate from them" in flat
    # The old sentence was false for exactly these projects.
    assert "proposes pytest only when the project declares it" not in flat


def test_init_hint_without_any_runner_signal_has_no_seen_clause(tmp_path: Path) -> None:
    _write(tmp_path, {"pyproject.toml": '[project]\nname = "a"\n', "tests/test_a.py": TEST_BODY})

    flat = _flat(runner.invoke(app, ["init", str(tmp_path)]).output)

    assert "no proposed gate runs them" in flat
    assert "HyoDo also saw" not in flat


# -- 5. the unrun-tests scan looks where tests actually live (hint only) ------


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        ({"test_a.py": TEST_BODY}, ["."]),
        ({"testing/test_a.py": TEST_BODY}, ["testing"]),
        ({"a/__init__.py": "", "a/tests/test_a.py": TEST_BODY}, ["a/tests"]),
        ({"svc/api/tests/unit/test_a.py": TEST_BODY}, ["svc/api/tests"]),
        ({"tests/deep/er/than/four/test_a.py": TEST_BODY}, ["tests"]),
        (
            {
                "node_modules/x/tests/test_a.py": TEST_BODY,
                ".venv/lib/tests/test_a.py": TEST_BODY,
                "build/tests/test_a.py": TEST_BODY,
            },
            [],
        ),
        ({"tests/__init__.py": "", "tests/helpers.py": "x = 1\n"}, []),
    ],
)
def test_python_test_dirs_finds_common_layouts(
    tmp_path: Path, files: dict[str, str], expected: list[str]
) -> None:
    _write(tmp_path, files)

    assert python_test_dirs(tmp_path) == expected


def test_python_test_dirs_is_bounded_in_depth(tmp_path: Path) -> None:
    _write(tmp_path, {"a/b/c/d/e/test_a.py": TEST_BODY})

    assert python_test_dirs(tmp_path) == []


def test_nested_gate_covers_only_its_own_subproject(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "services/api/tests/test_a.py": TEST_BODY,
            "services/web/tests/test_b.py": TEST_BODY,
        },
    )
    commands = ["bash -c 'cd services/api && pytest -q'", "bash -c 'cd services/api && ruff check'"]

    assert unrun_python_tests(tmp_path, commands) == ["services/web/tests"]
    assert unrun_python_tests(tmp_path, ["pytest -q"]) == []


def test_sampled_check_names_package_tests_when_pytest_is_declared(tmp_path: Path) -> None:
    """Harness case 15b: pytest declared, tests inside the package, no gates.toml."""
    _write(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "a"\n[tool.pytest.ini_options]\ntestpaths = ["a"]\n',
            "a/__init__.py": "x = 1\n",
            "a/tests/__init__.py": "",
            "a/tests/test_a.py": TEST_BODY,
        },
    )

    human = runner.invoke(app, ["check", str(tmp_path)])
    payload = json.loads(runner.invoke(app, ["check", str(tmp_path), "--json"]).output)

    assert human.exit_code == 0, human.output
    assert "Files named test_*.py or *_test.py found in a/tests/ were not run" in _flat(
        human.output
    )
    assert payload["unrun_test_dirs"] == ["a/tests"]
    assert payload["complete"] is False


def test_init_names_root_level_test_files(tmp_path: Path) -> None:
    _write(tmp_path, {"pyproject.toml": '[project]\nname = "a"\n', "test_a.py": TEST_BODY})

    flat = _flat(runner.invoke(app, ["init", str(tmp_path)]).output)

    assert (
        "Files named test_*.py or *_test.py found in the project root, but no proposed gate runs them."
        in flat
    )


# -- 6. Makefile `tests:` -------------------------------------------------------


def test_makefile_tests_target_is_a_gate_and_runs_the_tests(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "Makefile": ".PHONY: tests\ntests:\n\tpython -m pytest\nVAR := x\n",
            "tests/test_a.py": TEST_BODY,
        },
    )

    result = runner.invoke(app, ["init", str(tmp_path)])

    assert result.exit_code == 0, result.output
    config = load_gates_config(tmp_path)
    assert config is not None
    assert [(g.name, " ".join(g.command)) for g in config.gates] == [("make-tests", "make tests")]
    assert "no proposed gate runs them" not in _flat(result.output)


def test_makefile_test_target_wins_over_tests_target(tmp_path: Path) -> None:
    _write(tmp_path, {"Makefile": "tests:\n\ttrue\ntest: tests\n\nlint:\n\ttrue\n"})

    detected = detect_project_gates(tmp_path)

    assert set(detected) == {"make-test", "make-lint"}


def test_makefile_variable_assignment_is_not_a_target(tmp_path: Path) -> None:
    _write(tmp_path, {"Makefile": "test := unit\nlint:\n\ttrue\n"})

    assert set(detect_project_gates(tmp_path)) == {"make-lint"}


def test_nested_makefile_tests_target(tmp_path: Path) -> None:
    _write(tmp_path, {"tools/cli/Makefile": "tests:\n\ttrue\n"})

    detected = detect_project_gates(tmp_path)

    assert detected["tools-cli-make-tests"]["command"] == "bash -c 'cd tools/cli && make tests'"


# -- 7. markers are listed once ----------------------------------------------


def test_project_markers_list_the_real_directory_entry_once(tmp_path: Path) -> None:
    _write(tmp_path, {"Makefile": "all:\n\ttrue\n", "pyproject.toml": "[project]\n"})

    assert detect_project_markers(tmp_path) == ("pyproject.toml", "Makefile")


# -- review follow-ups ---------------------------------------------------------


@pytest.mark.parametrize("tool", ["uv", "rye"])
def test_legacy_dev_dependencies_still_declare_tools(tmp_path: Path, tool: str) -> None:
    _write(
        tmp_path,
        {
            "pyproject.toml": f'[project]\nname = "x"\n[tool.{tool}]\n'
            'dev-dependencies = ["pytest>=8", "ruff", "mypy"]\n'
        },
    )

    detected = detect_project_gates(tmp_path)

    assert set(detected) == {"pytest", "mypy", "ruff"}
    assert detected["pytest"]["source"] == f"pyproject.toml ([tool.{tool}] dev-dependencies)"


def test_config_files_without_a_pytest_section_do_not_use_up_the_subproject_cap(
    tmp_path: Path,
) -> None:
    files: dict[str, str | bytes] = {
        f"docs{i}/setup.cfg": "[metadata]\nname = d\n" for i in range(10)
    }
    files["zz/pyproject.toml"] = "[tool.ruff]\nline-length = 100\n"
    _write(tmp_path, files)

    assert set(detect_project_gates(tmp_path)) == {"zz-ruff"}


def test_non_utf8_package_json_is_reported_not_raised(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "package.json": b'{"name": "Jos\xe9", "scripts": {"test": "jest"}}',
            "web/package.json": b'{"name": "Jos\xe9", "scripts": {"test": "jest"}}',
        },
    )
    problems: list[str] = []

    assert detect_project_gates(tmp_path, problems=problems) == {}
    assert any(p.startswith("package.json is not UTF-8 text") for p in problems)
    assert any(p.startswith("web/package.json is not UTF-8 text") for p in problems)

    result = runner.invoke(app, ["init", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert result.exception is None


def test_unreadable_pyproject_is_named(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write(tmp_path, {"pyproject.toml": "[tool.pytest.ini_options]\n"})
    original = Path.read_bytes

    def deny(self: Path) -> bytes:
        if self.name == "pyproject.toml":
            raise PermissionError(13, "Permission denied")
        return original(self)

    monkeypatch.setattr(Path, "read_bytes", deny)
    problems: list[str] = []

    assert detect_project_gates(tmp_path, problems=problems) == {}
    assert problems == [
        "pyproject.toml could not be read (Permission denied); "
        "HyoDo did not use it to propose gates."
    ]


@pytest.mark.parametrize("filename", ["pytest.ini", "tox.ini", "setup.cfg"])
def test_bom_pytest_config_files_are_reported_not_proposed(tmp_path: Path, filename: str) -> None:
    section = {"pytest.ini": "[pytest]", "tox.ini": "[pytest]", "setup.cfg": "[tool:pytest]"}
    _write(tmp_path, {filename: f"\ufeff{section[filename]}\n"})
    problems: list[str] = []

    assert detect_project_gates(tmp_path, problems=problems) == {}
    assert len(problems) == 1
    assert problems[0].startswith(f"{filename} starts with a UTF-8 byte-order mark")


def test_hint_says_files_by_name_and_admits_a_capped_scan(tmp_path: Path) -> None:
    _write(tmp_path, {f"p{i:02d}/test_a.py": TEST_BODY for i in range(12)})

    flat = _flat(runner.invoke(app, ["init", str(tmp_path)]).output)

    assert "Files named test_*.py or *_test.py found in p00/," in flat
    assert "HyoDo stopped looking after 10 locations; there may be more." in flat


def test_sampled_check_reports_a_capped_scan(tmp_path: Path) -> None:
    _write(tmp_path, {f"p{i:02d}/test_a.py": TEST_BODY for i in range(12)})

    payload = json.loads(runner.invoke(app, ["check", str(tmp_path), "--json"]).output)

    assert len(payload["unrun_test_dirs"]) == 10
    assert payload["unrun_test_dirs_truncated"] is True


def test_uncapped_scan_has_no_truncated_key(tmp_path: Path) -> None:
    _write(tmp_path, {"tests/test_a.py": TEST_BODY})

    payload = json.loads(runner.invoke(app, ["check", str(tmp_path), "--json"]).output)

    assert payload["unrun_test_dirs"] == ["tests"]
    assert "unrun_test_dirs_truncated" not in payload


def test_hint_names_runner_signals_in_the_subproject_holding_the_tests(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "svc/tox.ini": "[tox]\nenvlist = py\n\n[testenv]\ncommands = pytest\n",
            "svc/requirements-dev.txt": "pytest\n",
            "svc/tests/test_a.py": TEST_BODY,
        },
    )

    flat = _flat(runner.invoke(app, ["init", str(tmp_path)]).output)

    assert "found in svc/tests/, but no proposed gate runs them." in flat
    assert "HyoDo also saw pytest in svc/requirements-dev.txt and svc/tox.ini [testenv];" in flat


def test_tox_config_in_pyproject_is_a_signal_not_a_gate(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "pyproject.toml": '[tool.tox]\nlegacy_tox_ini = """\n[testenv]\ncommands = pytest\n"""\n',
            "tests/test_a.py": TEST_BODY,
        },
    )

    flat = _flat(runner.invoke(app, ["init", str(tmp_path)]).output)

    assert not (tmp_path / ".hyodo" / "gates.toml").exists()
    assert "HyoDo also saw pyproject.toml [tool.tox];" in flat
