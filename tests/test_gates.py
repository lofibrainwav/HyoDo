"""Tests for hyodo.gates: Bring-Your-Own-Gates config loading, execution, and detection.

All commands are cheap stdlib/system binaries (true, false, echo, sleep) or
deliberately nonexistent names -- no real project tooling is invoked so the
suite stays fast and hermetic.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from hyodo.gates import (
    DEFAULT_TIMEOUT_SECONDS,
    GATE_MESSAGE_TAIL_CHARS,
    GATE_REASON_TIMEOUT,
    GATES_TRUST_ENV_VAR,
    PYTEST_GATE_TIMEOUT_SECONDS,
    SCHEMA_ID,
    GatesConfig,
    GatesConfigError,
    UserGate,
    UserGateResult,
    detect_project_gates,
    load_gates_config,
    render_gates_toml,
    run_user_gates,
)
from hyodo.lens_evidence import OBSERVED_GATE_STATUSES


@pytest.fixture(autouse=True)
def _preapprove_execution_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep gate execution tests focused on subprocess behavior, not trust UX."""
    monkeypatch.setenv(GATES_TRUST_ENV_VAR, "1")


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _write_gates_toml(root: Path, body: str) -> Path:
    hyodo_dir = root / ".hyodo"
    hyodo_dir.mkdir(parents=True, exist_ok=True)
    path = hyodo_dir / "gates.toml"
    path.write_text(body, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# load_gates_config
# ---------------------------------------------------------------------------


def test_load_gates_config_missing_file_returns_none(tmp_path: Path) -> None:
    assert load_gates_config(tmp_path) is None


def test_load_gates_config_normal(tmp_path: Path) -> None:
    _write_gates_toml(
        tmp_path,
        """
schema = "hyodo.gates/v1"

[gates.tests]
pillar = "goodness"
command = "pytest -q"
timeout = 300
""",
    )

    config = load_gates_config(tmp_path)

    assert isinstance(config, GatesConfig)
    assert config.schema == SCHEMA_ID
    assert config.gates == (
        UserGate(name="tests", pillar="goodness", command=("pytest", "-q"), timeout=300),
    )


def test_load_gates_config_uses_default_timeout(tmp_path: Path) -> None:
    _write_gates_toml(
        tmp_path,
        """
schema = "hyodo.gates/v1"

[gates.lint]
pillar = "beauty"
command = "ruff check"
""",
    )

    config = load_gates_config(tmp_path)

    assert config is not None
    assert config.gates[0].timeout == DEFAULT_TIMEOUT_SECONDS


def test_load_gates_config_command_as_array(tmp_path: Path) -> None:
    _write_gates_toml(
        tmp_path,
        """
schema = "hyodo.gates/v1"

[gates.tests]
pillar = "goodness"
command = ["pytest", "-q", "-k", "smoke"]
""",
    )

    config = load_gates_config(tmp_path)

    assert config is not None
    assert config.gates[0].command == ("pytest", "-q", "-k", "smoke")


def test_load_gates_config_broken_toml_raises(tmp_path: Path) -> None:
    _write_gates_toml(tmp_path, "schema = 'unterminated\n[gates.tests\n")

    with pytest.raises(GatesConfigError):
        load_gates_config(tmp_path)


def test_load_gates_config_schema_mismatch_raises(tmp_path: Path) -> None:
    _write_gates_toml(
        tmp_path,
        """
schema = "hyodo.gates/v999"

[gates.tests]
pillar = "goodness"
command = "pytest -q"
""",
    )

    with pytest.raises(GatesConfigError, match="schema"):
        load_gates_config(tmp_path)


def test_load_gates_config_missing_schema_raises(tmp_path: Path) -> None:
    _write_gates_toml(
        tmp_path,
        """
[gates.tests]
pillar = "goodness"
command = "pytest -q"
""",
    )

    with pytest.raises(GatesConfigError, match="schema"):
        load_gates_config(tmp_path)


def test_load_gates_config_pillar_typo_raises(tmp_path: Path) -> None:
    _write_gates_toml(
        tmp_path,
        """
schema = "hyodo.gates/v1"

[gates.tests]
pillar = "goodnes"
command = "pytest -q"
""",
    )

    with pytest.raises(GatesConfigError, match="pillar"):
        load_gates_config(tmp_path)


def test_load_gates_config_empty_gates_raises(tmp_path: Path) -> None:
    _write_gates_toml(tmp_path, 'schema = "hyodo.gates/v1"\n')

    with pytest.raises(GatesConfigError, match="no gates"):
        load_gates_config(tmp_path)


def test_load_gates_config_missing_command_raises(tmp_path: Path) -> None:
    _write_gates_toml(
        tmp_path,
        """
schema = "hyodo.gates/v1"

[gates.tests]
pillar = "goodness"
""",
    )

    with pytest.raises(GatesConfigError, match="command"):
        load_gates_config(tmp_path)


def test_load_gates_config_invalid_timeout_raises(tmp_path: Path) -> None:
    _write_gates_toml(
        tmp_path,
        """
schema = "hyodo.gates/v1"

[gates.tests]
pillar = "goodness"
command = "pytest -q"
timeout = -5
""",
    )

    with pytest.raises(GatesConfigError, match="timeout"):
        load_gates_config(tmp_path)


# ---------------------------------------------------------------------------
# run_user_gates
# ---------------------------------------------------------------------------


def test_run_user_gates_pass(tmp_path: Path) -> None:
    config = GatesConfig(
        schema=SCHEMA_ID,
        gates=(UserGate(name="ok", pillar="goodness", command=("true",), timeout=5),),
    )

    results = run_user_gates(config, tmp_path)

    assert results == [
        UserGateResult(
            name="ok", pillar="goodness", status="PASS", message="ok", execution_observed=True
        )
    ]


def test_run_user_gates_fail(tmp_path: Path) -> None:
    config = GatesConfig(
        schema=SCHEMA_ID,
        gates=(UserGate(name="bad", pillar="goodness", command=("false",), timeout=5),),
    )

    results = run_user_gates(config, tmp_path)

    assert len(results) == 1
    assert results[0].name == "bad"
    assert results[0].pillar == "goodness"
    assert results[0].status == "FAIL"
    assert results[0].execution_observed is True


def test_run_user_gates_failure_keeps_stdout_and_stderr(tmp_path: Path) -> None:
    probe = (
        "import sys; print('FAILED test_example'); "
        "print('npm notice: update available', file=sys.stderr); sys.exit(1)"
    )
    config = GatesConfig(
        schema=SCHEMA_ID,
        gates=(
            UserGate(
                name="mixed", pillar="truth", command=(sys.executable, "-c", probe), timeout=5
            ),
        ),
    )
    result = run_user_gates(config, tmp_path)[0]
    assert result.status == "FAIL"
    assert "stdout: FAILED test_example" in result.message
    assert "stderr: npm notice: update available" in result.message


def test_run_user_gates_mixed_failure_tails_remain_bounded(tmp_path: Path) -> None:
    probe = (
        "import sys; print('A' * 500 + 'STDOUT_END'); "
        "print('B' * 500 + 'STDERR_END', file=sys.stderr); sys.exit(1)"
    )
    config = GatesConfig(
        schema=SCHEMA_ID,
        gates=(
            UserGate(name="long", pillar="truth", command=(sys.executable, "-c", probe), timeout=5),
        ),
    )
    result = run_user_gates(config, tmp_path)[0]
    assert result.status == "FAIL"
    assert "STDOUT_END" in result.message
    assert "STDERR_END" in result.message
    assert result.message.count("…") == 2
    assert len(result.message) <= GATE_MESSAGE_TAIL_CHARS


def test_mixed_failure_preserves_unobserved_exit_contract(tmp_path: Path) -> None:
    probe = "import sys; print('no sample'); print('notice', file=sys.stderr); sys.exit(2)"
    config = GatesConfig(
        schema=SCHEMA_ID,
        gates=(
            UserGate(
                name="unobserved",
                pillar="hyo",
                command=(sys.executable, "-c", probe),
                timeout=5,
                unobserved_exit_codes=(2,),
            ),
        ),
    )
    result = run_user_gates(config, tmp_path)[0]
    assert result.status == "SKIP"
    assert result.message.startswith("UNOBSERVED (exit code 2)")
    assert "stdout: no sample" in result.message
    assert "stderr: notice" in result.message


def test_run_user_gates_timeout_preserves_bounded_failure_evidence(tmp_path: Path) -> None:
    probe = (
        "import sys, time; "
        "print('PARTIAL_STDOUT', flush=True); "
        "print('PARTIAL_STDERR', file=sys.stderr, flush=True); "
        "time.sleep(5)"
    )
    config = GatesConfig(
        schema=SCHEMA_ID,
        gates=(
            UserGate(name="slow", pillar="truth", command=(sys.executable, "-c", probe), timeout=1),
        ),
    )
    result = run_user_gates(config, tmp_path)[0]
    # A timeout did not observe whether the gate passes: UNOBSERVED, never FAIL.
    assert result.status == "SKIP"
    assert result.reason == GATE_REASON_TIMEOUT
    assert result.execution_observed is True
    assert result.message.startswith("timeout after 1s (result not observed): ")
    assert "PARTIAL_STDOUT" in result.message
    assert "PARTIAL_STDERR" in result.message
    assert len(result.message) <= GATE_MESSAGE_TAIL_CHARS


def test_run_user_gates_silent_timeout_stays_plain_timeout(tmp_path: Path) -> None:
    probe = "import time; time.sleep(5)"
    config = GatesConfig(
        schema=SCHEMA_ID,
        gates=(
            UserGate(
                name="silent-slow", pillar="truth", command=(sys.executable, "-c", probe), timeout=1
            ),
        ),
    )
    result = run_user_gates(config, tmp_path)[0]
    assert result.status == "SKIP"
    assert result.reason == GATE_REASON_TIMEOUT
    assert result.message == "timeout after 1s (result not observed)"


def _exit_gate(code: int, *, unobserved: tuple[int, ...] = ()) -> GatesConfig:
    probe = f"import sys; sys.stderr.write('no observer events'); sys.exit({code})"
    gate = UserGate(
        name="friction",
        pillar="hyo",
        command=(sys.executable, "-c", probe),
        timeout=10,
        unobserved_exit_codes=unobserved,
    )
    return GatesConfig(schema=SCHEMA_ID, gates=(gate,))


def test_run_user_gates_unobserved_exit_code_is_skip_not_fail(tmp_path: Path) -> None:
    results = run_user_gates(_exit_gate(2, unobserved=(2,)), tmp_path)

    assert results[0].status == "SKIP"
    assert results[0].message.startswith("UNOBSERVED (exit code 2)")
    assert "no observer events" in results[0].message
    # SKIP is not lens coverage, so the lens stays UNOBSERVED (an empty ring).
    assert "SKIP" not in OBSERVED_GATE_STATUSES


def test_run_user_gates_other_exit_codes_still_fail(tmp_path: Path) -> None:
    results = run_user_gates(_exit_gate(1, unobserved=(2,)), tmp_path)

    assert results[0].status == "FAIL"


def test_run_user_gates_exit_two_fails_without_declaration(tmp_path: Path) -> None:
    results = run_user_gates(_exit_gate(2), tmp_path)

    assert results[0].status == "FAIL"


def test_load_gates_config_unobserved_exit_codes(tmp_path: Path) -> None:
    _write_gates_toml(
        tmp_path,
        f"""
schema = "{SCHEMA_ID}"

[gates.friction]
pillar = "hyo"
command = "hyodo friction score events.jsonl"
unobserved_exit_codes = [2, 2]
""",
    )

    config = load_gates_config(tmp_path)

    assert config is not None
    assert config.gates[0].unobserved_exit_codes == (2,)


@pytest.mark.parametrize("bad", ["[0]", "[256]", "[true]", '"2"', '["2"]'])
def test_load_gates_config_invalid_unobserved_exit_codes_raises(tmp_path: Path, bad: str) -> None:
    _write_gates_toml(
        tmp_path,
        f"""
schema = "{SCHEMA_ID}"

[gates.friction]
pillar = "hyo"
command = "true"
unobserved_exit_codes = {bad}
""",
    )

    with pytest.raises(GatesConfigError, match="invalid unobserved_exit_codes"):
        load_gates_config(tmp_path)


def test_run_user_gates_skip_missing_binary(tmp_path: Path) -> None:
    config = GatesConfig(
        schema=SCHEMA_ID,
        gates=(
            UserGate(
                name="ghost",
                pillar="truth",
                command=("totally-nonexistent-binary-xyz-hyodo",),
                timeout=5,
            ),
        ),
    )

    results = run_user_gates(config, tmp_path)

    assert results[0].status == "SKIP"
    assert "not installed" in results[0].message


def test_run_user_gates_timeout(tmp_path: Path) -> None:
    config = GatesConfig(
        schema=SCHEMA_ID,
        gates=(UserGate(name="slow", pillar="goodness", command=("sleep", "5"), timeout=1),),
    )

    results = run_user_gates(config, tmp_path)

    assert results[0].status == "SKIP"
    assert results[0].reason == GATE_REASON_TIMEOUT
    assert "timeout" in results[0].message.lower()


def test_run_user_gates_real_failure_has_no_timeout_reason(tmp_path: Path) -> None:
    results = run_user_gates(_exit_gate(1), tmp_path)

    assert results[0].status == "FAIL"
    assert results[0].reason is None


def test_run_user_gates_string_vs_array_command_equivalent(tmp_path: Path) -> None:
    _write_gates_toml(
        tmp_path,
        """
schema = "hyodo.gates/v1"

[gates.string_form]
pillar = "goodness"
command = "true"

[gates.array_form]
pillar = "goodness"
command = ["true"]
""",
    )
    config = load_gates_config(tmp_path)
    assert config is not None

    results = run_user_gates(config, tmp_path)

    assert {r.name: r.status for r in results} == {"string_form": "PASS", "array_form": "PASS"}


def test_run_user_gates_verbose_includes_stdout_tail(tmp_path: Path) -> None:
    config = GatesConfig(
        schema=SCHEMA_ID,
        gates=(
            UserGate(
                name="echoer",
                pillar="goodness",
                command=("echo", "hyodo-verbose-marker"),
                timeout=5,
            ),
        ),
    )

    quiet = run_user_gates(config, tmp_path, verbose=False)
    loud = run_user_gates(config, tmp_path, verbose=True)

    assert quiet[0].message == "ok"
    assert "hyodo-verbose-marker" in loud[0].message


# ---------------------------------------------------------------------------
# detect_project_gates
# ---------------------------------------------------------------------------


def test_detect_project_gates_empty_repo(tmp_path: Path) -> None:
    assert detect_project_gates(tmp_path) == {}


def test_detect_project_gates_pyproject_pytest(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        """
[project]
name = "demo"

[project.optional-dependencies]
dev = ["pytest>=8.0", "mypy", "ruff"]

[tool.pyright]
pythonVersion = "3.10"
""",
        encoding="utf-8",
    )

    detected = detect_project_gates(tmp_path)

    assert detected["pytest"]["pillar"] == "truth"
    assert detected["pytest"]["command"] == "pytest -q"
    assert detected["mypy"]["pillar"] == "truth"
    assert detected["ruff"]["pillar"] == "beauty"
    assert detected["pyright"]["pillar"] == "truth"
    assert all("source" in spec for spec in detected.values())


def test_detect_project_gates_package_json(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text(
        """
{
  "name": "demo",
  "scripts": {
    "test": "vitest run",
    "lint": "eslint ."
  }
}
""",
        encoding="utf-8",
    )

    detected = detect_project_gates(tmp_path)

    assert detected["npm-test"] == {
        "pillar": "truth",
        "command": "npm test",
        "source": "package.json",
    }
    assert detected["npm-lint"] == {
        "pillar": "beauty",
        "command": "npm run lint",
        "source": "package.json",
    }


def test_detect_project_gates_package_json_no_test_script_skipped(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text(
        """{"name": "demo", "scripts": {"test": "echo \\"Error: no test specified\\" && exit 1"}}""",
        encoding="utf-8",
    )

    detected = detect_project_gates(tmp_path)

    assert "npm-test" not in detected


def test_detect_project_gates_go_mod(tmp_path: Path) -> None:
    (tmp_path / "go.mod").write_text("module example.com/demo\n\ngo 1.22\n", encoding="utf-8")

    detected = detect_project_gates(tmp_path)

    assert detected["go-vet"]["pillar"] == "truth"
    assert detected["go-test"]["pillar"] == "truth"


def test_detect_project_gates_cargo_toml(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text('[package]\nname = "demo"\n', encoding="utf-8")

    detected = detect_project_gates(tmp_path)

    assert detected["cargo-check"]["pillar"] == "truth"
    assert detected["cargo-test"]["pillar"] == "truth"


def test_detect_project_gates_tsconfig(tmp_path: Path) -> None:
    (tmp_path / "tsconfig.json").write_text("{}", encoding="utf-8")

    detected = detect_project_gates(tmp_path)

    assert detected["tsc"]["pillar"] == "truth"


def test_detect_project_gates_makefile(tmp_path: Path) -> None:
    (tmp_path / "Makefile").write_text(
        "test:\n\tpytest -q\n\nlint:\n\truff check\n",
        encoding="utf-8",
    )

    detected = detect_project_gates(tmp_path)

    assert detected["make-test"]["pillar"] == "truth"
    assert detected["make-lint"]["pillar"] == "beauty"


def test_every_detected_test_runner_is_truth(tmp_path: Path) -> None:
    """hyodo/virtues.py: Truth is "tests, typing, and static checks". Every
    test runner HyoDo proposes -- root or nested -- follows it; lint stays
    Beauty and types stay Truth."""
    (tmp_path / "pyproject.toml").write_text(
        '[project.optional-dependencies]\ndev = ["pytest", "mypy", "ruff"]\n', encoding="utf-8"
    )
    (tmp_path / "package.json").write_text(
        '{"scripts": {"test": "vitest run", "lint": "eslint ."}}', encoding="utf-8"
    )
    (tmp_path / "go.mod").write_text("module example.com/demo\n", encoding="utf-8")
    (tmp_path / "Cargo.toml").write_text('[package]\nname = "demo"\n', encoding="utf-8")
    (tmp_path / "Makefile").write_text("test:\n\techo t\n\nlint:\n\techo l\n", encoding="utf-8")
    for rel, name, text in (
        ("services/worker", "pyproject.toml", '[project]\ndependencies = ["pytest"]\n'),
        ("apps/web", "package.json", '{"scripts": {"test": "vitest run"}}'),
        ("tools/cli", "Makefile", "test:\n\techo t\n"),
    ):
        (tmp_path / rel).mkdir(parents=True)
        (tmp_path / rel / name).write_text(text, encoding="utf-8")

    detected = detect_project_gates(tmp_path)

    runners = {
        "pytest",
        "npm-test",
        "go-test",
        "cargo-test",
        "make-test",
        "services-worker-pytest",
        "apps-web-npm-test",
        "tools-cli-make-test",
    }
    assert runners <= set(detected)
    assert {name: detected[name]["pillar"] for name in runners} == dict.fromkeys(runners, "truth")
    assert detected["npm-lint"]["pillar"] == "beauty"
    assert detected["make-lint"]["pillar"] == "beauty"
    assert detected["mypy"]["pillar"] == "truth"
    assert all(spec["pillar"] != "goodness" for spec in detected.values())


def test_a_user_declared_pillar_is_never_rewritten(tmp_path: Path) -> None:
    """Detection only proposes. A pillar the user wrote stays theirs."""
    gates_path = tmp_path / ".hyodo" / "gates.toml"
    gates_path.parent.mkdir()
    gates_path.write_text(
        f'schema = "{SCHEMA_ID}"\n\n[gates.pytest]\npillar = "goodness"\ncommand = "pytest -q"\n',
        encoding="utf-8",
    )
    (tmp_path / "pyproject.toml").write_text(
        '[project.optional-dependencies]\ndev = ["pytest"]\n', encoding="utf-8"
    )
    assert detect_project_gates(tmp_path)["pytest"]["pillar"] == "truth"

    config = load_gates_config(tmp_path)

    assert config is not None
    assert [(gate.name, gate.pillar) for gate in config.gates] == [("pytest", "goodness")]


# ---------------------------------------------------------------------------
# render_gates_toml round trip
# ---------------------------------------------------------------------------


def test_render_gates_toml_round_trip(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        """
[project.optional-dependencies]
dev = ["pytest>=8.0", "ruff"]
""",
        encoding="utf-8",
    )
    detected = detect_project_gates(tmp_path)
    assert detected  # sanity: pyproject fixture must produce at least one gate

    rendered = render_gates_toml(detected)
    _write_gates_toml(tmp_path, rendered)

    config = load_gates_config(tmp_path)

    assert config is not None
    assert config.schema == SCHEMA_ID
    names = {gate.name for gate in config.gates}
    assert names == set(detected.keys())
    for gate in config.gates:
        assert gate.pillar == detected[gate.name]["pillar"]
        assert " ".join(gate.command) == detected[gate.name]["command"]
    timeouts = {gate.name: gate.timeout for gate in config.gates}
    # New pytest gates are written with the larger pytest budget; others keep the default.
    assert timeouts["pytest"] == PYTEST_GATE_TIMEOUT_SECONDS == 600
    assert timeouts["ruff"] == DEFAULT_TIMEOUT_SECONDS == 120


def test_render_gates_toml_writes_pytest_timeout_for_nested_pytest_gates(tmp_path: Path) -> None:
    app_dir = tmp_path / "apps" / "svc"
    app_dir.mkdir(parents=True)
    (app_dir / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    detected = detect_project_gates(tmp_path)
    nested = [name for name in detected if name.endswith("-pytest")]
    assert nested

    _write_gates_toml(tmp_path, render_gates_toml(detected))
    config = load_gates_config(tmp_path)

    assert config is not None
    for gate in config.gates:
        if gate.name in nested:
            assert gate.timeout == PYTEST_GATE_TIMEOUT_SECONDS


def test_render_gates_toml_keeps_an_explicit_timeout() -> None:
    rendered = render_gates_toml(
        {"pytest": {"pillar": "truth", "command": "pytest -q", "source": "x", "timeout": 42}}
    )

    assert "timeout = 42" in rendered


def test_render_gates_toml_header_states_lens_contract() -> None:
    rendered = render_gates_toml(
        {"tests": {"pillar": "goodness", "command": "pytest -q", "source": "manual"}}
    )

    assert 'schema = "hyodo.gates/v1"' in rendered
    assert "Any of the six pillars may take a command gate" in rendered
    assert "UNOBSERVED" in rendered
    assert "measures them natively" not in rendered
    assert "[gates.tests]" in rendered


# ---------------------------------------------------------------------------
# detect_project_gates -- nested subprojects (monorepo without root tooling)
# ---------------------------------------------------------------------------


def test_detect_project_gates_nested_package_json_no_root_tool(tmp_path: Path) -> None:
    """A monorepo with no root package.json but a nested app must still be
    detected -- the root-only scan previously left this entirely blank
    (false green: no BYOG gates proposed at all)."""
    app_dir = tmp_path / "apps" / "learning-platform"
    app_dir.mkdir(parents=True)
    (app_dir / "package.json").write_text(
        """{"name": "app", "scripts": {"test": "vitest run", "typecheck": "tsc --noEmit"}}""",
        encoding="utf-8",
    )
    (app_dir / "tsconfig.json").write_text("{}", encoding="utf-8")

    detected = detect_project_gates(tmp_path)

    assert detected["apps-learning-platform-npm-test"] == {
        "pillar": "truth",
        "command": "npm --prefix apps/learning-platform test",
        "source": "apps/learning-platform/package.json",
    }
    assert detected["apps-learning-platform-tsc"]["pillar"] == "truth"
    assert (
        "npx tsc --noEmit -p apps/learning-platform/tsconfig.json"
        in detected["apps-learning-platform-tsc"]["command"]
    )
    # no lint script in the fixture -> no lint gate proposed
    assert "apps-learning-platform-npm-lint" not in detected


def test_detect_project_gates_nested_pyproject(tmp_path: Path) -> None:
    sub = tmp_path / "services" / "worker"
    sub.mkdir(parents=True)
    (sub / "pyproject.toml").write_text(
        """
[project.optional-dependencies]
dev = ["pytest>=8.0", "ruff"]
""",
        encoding="utf-8",
    )

    detected = detect_project_gates(tmp_path)

    assert detected["services-worker-pytest"]["pillar"] == "truth"
    assert "cd services/worker" in detected["services-worker-pytest"]["command"]
    assert detected["services-worker-ruff"]["pillar"] == "beauty"


def test_detect_project_gates_nested_makefile(tmp_path: Path) -> None:
    sub = tmp_path / "tools" / "cli"
    sub.mkdir(parents=True)
    (sub / "Makefile").write_text("test:\n\techo hi\n", encoding="utf-8")

    detected = detect_project_gates(tmp_path)

    assert detected["tools-cli-make-test"]["pillar"] == "truth"
    assert "cd tools/cli" in detected["tools-cli-make-test"]["command"]


def test_detect_project_gates_nested_excludes_node_modules_and_hidden(tmp_path: Path) -> None:
    vendored = tmp_path / "node_modules" / "some-pkg"
    vendored.mkdir(parents=True)
    (vendored / "package.json").write_text(
        """{"name": "vendored", "scripts": {"test": "echo vendored"}}""", encoding="utf-8"
    )
    hidden = tmp_path / ".hidden" / "app"
    hidden.mkdir(parents=True)
    (hidden / "package.json").write_text(
        """{"name": "hidden", "scripts": {"test": "echo hidden"}}""", encoding="utf-8"
    )

    detected = detect_project_gates(tmp_path)

    assert detected == {}


def test_detect_project_gates_root_tool_still_wins_and_nested_still_added(tmp_path: Path) -> None:
    """Root tooling keeps its existing (unprefixed) gate names and behavior;
    nested tooling is additive, never replacing the root-priority gates."""
    (tmp_path / "package.json").write_text(
        """{"name": "root", "scripts": {"test": "jest"}}""", encoding="utf-8"
    )
    app_dir = tmp_path / "apps" / "web"
    app_dir.mkdir(parents=True)
    (app_dir / "package.json").write_text(
        """{"name": "web", "scripts": {"test": "vitest run"}}""", encoding="utf-8"
    )

    detected = detect_project_gates(tmp_path)

    assert detected["npm-test"] == {
        "pillar": "truth",
        "command": "npm test",
        "source": "package.json",
    }
    assert detected["apps-web-npm-test"]["command"] == "npm --prefix apps/web test"


def test_detect_project_gates_nested_depth_cap(tmp_path: Path) -> None:
    """Deeper than the depth cap (3) is not scanned."""
    too_deep = tmp_path / "a" / "b" / "c" / "d"
    too_deep.mkdir(parents=True)
    (too_deep / "package.json").write_text(
        """{"name": "deep", "scripts": {"test": "echo deep"}}""", encoding="utf-8"
    )

    detected = detect_project_gates(tmp_path)

    assert detected == {}


def test_detect_project_gates_nested_project_cap(tmp_path: Path) -> None:
    """More than 10 nested projects: only the cap is absorbed, never crashes."""
    for i in range(15):
        sub = tmp_path / f"pkg{i:02d}"
        sub.mkdir()
        (sub / "package.json").write_text(
            f"""{{"name": "pkg{i}", "scripts": {{"test": "echo {i}"}}}}""", encoding="utf-8"
        )

    detected = detect_project_gates(tmp_path)
    npm_test_gates = [name for name in detected if name.endswith("-npm-test")]
    assert len(npm_test_gates) <= 10
