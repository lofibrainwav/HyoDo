"""Compact check output must preserve the sampled measurement boundary."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hyodo.cli.main import app
from hyodo.gates import GATES_TRUST_ENV_VAR


@pytest.mark.parametrize("general", [False, True], ids=["fallback", "explicit"])
@pytest.mark.parametrize("output", ["--json", "--quiet"])
@pytest.mark.parametrize("exit_code", [0, 1, 2], ids=["pass", "fail", "empty"])
def test_sampled_check_discloses_scope(
    tmp_path: Path, general: bool, output: str, exit_code: int
) -> None:
    if exit_code != 2:
        (tmp_path / "sample.sh").write_text("echo ok\n" if exit_code == 0 else "if then\n")
    args = ["check", str(tmp_path), output]
    if general:
        args.append("--general")

    result = CliRunner().invoke(app, args)

    assert result.exit_code == exit_code, result.output
    if output == "--json":
        payload = json.loads(result.output)
        assert payload["status"] == {0: "PASS", 1: "FAIL", 2: "UNOBSERVED"}[exit_code]
        assert payload["sampled"] is True
        assert payload["scope"] == "sampled_syntax"
        assert "50 files per language" in payload["limitation"]
        assert "not a full-project validation" in payload["limitation"]
        disclosure = payload["verdict"]
    else:
        disclosure = result.output
    assert "sampled" in disclosure.lower()
    assert "50 files per language" in disclosure
    assert "not a full-project validation" in disclosure


@pytest.mark.parametrize("output", ["--json", "--quiet"])
def test_byog_check_is_not_labelled_sampled(
    tmp_path: Path, output: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(GATES_TRUST_ENV_VAR, "1")
    config_dir = tmp_path / ".hyodo"
    config_dir.mkdir()
    (config_dir / "gates.toml").write_text(
        'schema = "hyodo.gates/v1"\n[gates.ok]\npillar = "goodness"\ncommand = "true"\n'
    )

    result = CliRunner().invoke(app, ["check", str(tmp_path), output])

    assert result.exit_code == 0, result.output
    assert "sampled" not in result.output.lower()
    assert "not a full-project validation" not in result.output
    if output == "--json":
        assert json.loads(result.output)["gates_ran"] == 1


def test_sampled_check_says_unrun_tests_were_not_run(tmp_path: Path) -> None:
    """Issue #687: a failing test the sampled gates never ran must be called out.

    The verdict and exit code are unchanged (sampled syntax gates are what
    ran, and they passed); the output must say the tests were not run and how
    to declare them, so the PASS is not read as "my tests pass".
    """
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "demo"\n', encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_broken.py").write_text(
        "def test_broken():\n    assert 1 == 2\n", encoding="utf-8"
    )

    human = CliRunner().invoke(app, ["check", str(tmp_path)])
    flat = " ".join(human.output.split())
    assert human.exit_code == 0, human.output
    assert "Files named test_*.py or *_test.py found in tests/ were not run" in flat
    assert "Run `hyodo init` to see how to set up a test gate" in flat

    result = CliRunner().invoke(app, ["check", str(tmp_path), "--json"])
    payload = json.loads(result.output)
    assert result.exit_code == 0
    assert payload["complete"] is False
    assert payload["unrun_test_dirs"] == ["tests"]


def test_sampled_check_without_tests_has_no_unrun_key(tmp_path: Path) -> None:
    (tmp_path / "sample.sh").write_text("echo ok\n")
    payload = json.loads(CliRunner().invoke(app, ["check", str(tmp_path), "--json"]).output)
    assert "unrun_test_dirs" not in payload


def test_sampled_check_names_unrun_tests_even_when_pytest_is_declared(tmp_path: Path) -> None:
    """A pytest.ini is a declaration, but with no gates.toml nothing runs it."""
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_broken.py").write_text(
        "def test_broken():\n    assert 1 == 2\n", encoding="utf-8"
    )

    result = CliRunner().invoke(app, ["check", str(tmp_path)])
    flat = " ".join(result.output.split())

    assert result.exit_code == 0, result.output
    assert "Files named test_*.py or *_test.py found in tests/ were not run" in flat
    assert "Run `hyodo init` to see how to set up a test gate" in flat
