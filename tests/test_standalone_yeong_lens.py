"""A new user's local run must survive dashboard → portable evidence export."""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hyodo.cli.dispatch import app
from hyodo.cli.main import collect_dashboard_evidence
from hyodo.lens_evidence import emit_lens_evidence
from hyodo.pillars import persist_history_receipt, pin_history_root


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()


def _commit(root: Path) -> str:
    _git(root, "add", ".")
    _git(
        root,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "-qm",
        "fixture",
    )
    return _git(root, "rev-parse", "HEAD")


def _project(tmp_path: Path, answer: int = 42, *, config: str | None = None) -> tuple[Path, str]:
    root = tmp_path / "new-user-project"
    root.mkdir()
    (root / ".hyodo").mkdir()
    (root / ".gitignore").write_text(".hyodo/history.jsonl\n__pycache__/\n", encoding="utf-8")
    (root / "app.py").write_text(f"def answer():\n    return {answer}\n", encoding="utf-8")
    (root / "test_app.py").write_text(
        "import unittest\nfrom app import answer\n\n"
        "class AnswerTest(unittest.TestCase):\n"
        "    def test_answer(self):\n        self.assertEqual(answer(), 42)\n",
        encoding="utf-8",
    )
    (root / ".hyodo/gates.toml").write_text(
        config
        if config is not None
        else (
            'schema = "hyodo.gates/v1"\n\n[gates.tests]\npillar = "truth"\n'
            f"command = {json.dumps(f'{shlex.quote(sys.executable)} -m unittest discover')}\n"
        ),
        encoding="utf-8",
    )
    _git(root, "init", "-q")
    return root, _commit(root)


@pytest.mark.parametrize(("answer", "gate_status"), [(42, "PASS"), (0, "FAIL")])
def test_first_local_run_exports_only_its_own_history_observation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: int, gate_status: str
) -> None:
    root, sha = _project(tmp_path, answer)
    monkeypatch.setenv("HYODO_GATES_TRUST_ALL", "1")  # only the fixture command above
    evidence = collect_dashboard_evidence(root)
    history = (root / ".hyodo/history.jsonl").read_bytes().splitlines()
    assert len(history) == 1
    assert json.loads(history[0])["gates"] == {"tests": gate_status}
    digest = "sha256:" + hashlib.sha256(history[0]).hexdigest()
    evidence_path = tmp_path / "dashboard.json"
    evidence_path.write_text(json.dumps(evidence), encoding="utf-8")
    result = CliRunner().invoke(
        app, ["lens-evidence", "emit", "--file", str(evidence_path), "--subject-sha", sha]
    )
    assert result.exit_code == 0, result.output
    rows = {row["lens"]: row for row in json.loads(result.stdout)}
    assert len(rows) == 6
    assert rows["truth"]["state"] == "OBSERVED"
    assert rows["hyo"]["state"] == "UNOBSERVED"
    assert rows["eternity"]["state"] == "OBSERVED"
    assert rows["eternity"]["evidence_refs"] == [
        {"kind": "history_receipt", "ref": "local:history-append", "digest": digest}
    ]
    assert rows["eternity"]["authority"] == "UNOBSERVED"
    assert (root / ".hyodo/history.jsonl").read_bytes().splitlines() == history


@pytest.mark.parametrize(
    "change", ["old-envelope", "no-execution-marker", "wrong-row", "wrong-subject", "dirty-tree"]
)
def test_history_cannot_certify_unbound_or_legacy_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    root, sha = _project(tmp_path)
    monkeypatch.setenv("HYODO_GATES_TRUST_ALL", "1")
    evidence = json.loads(json.dumps(collect_dashboard_evidence(root)))
    if change == "old-envelope":
        evidence["history_receipt"].pop("entry_digest")
    elif change == "no-execution-marker":
        evidence["gates"]["tests"].pop("execution_observed")
    elif change == "wrong-row":
        evidence["gates"]["tests"]["status"] = "FAIL"
    elif change == "wrong-subject":
        sha = "1" * 40
    else:
        evidence["provenance"]["target_dirty"] = True
    receipt = emit_lens_evidence(evidence, "eternity", sha)
    assert receipt["state"] == "UNOBSERVED"
    assert receipt["evidence_refs"] == []


def test_history_append_of_unexecuted_checks_is_not_a_measured_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, sha = _project(tmp_path)
    monkeypatch.delenv("HYODO_GATES_TRUST_ALL", raising=False)
    evidence = collect_dashboard_evidence(root)
    history = evidence["history_receipt"]
    assert isinstance(history, dict)
    assert history["persistence"] == "OBSERVED"
    receipt = emit_lens_evidence(evidence, "eternity", sha)
    assert receipt["state"] == "UNOBSERVED"
    assert "history_no_executed_gate" in receipt["residuals"]


def test_configuration_failure_is_not_an_executed_gate(tmp_path: Path) -> None:
    root, sha = _project(tmp_path, config="[malformed\n")
    evidence = json.loads(json.dumps(collect_dashboard_evidence(root)))
    assert evidence["gates"]["gates_config"]["status"] == "FAIL"
    receipt = emit_lens_evidence(evidence, "eternity", sha)
    assert receipt["state"] == "UNOBSERVED"
    assert receipt["evidence_refs"] == []


def test_append_after_a_row_without_newline_has_a_distinct_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, sha = _project(tmp_path)
    monkeypatch.setenv("HYODO_GATES_TRUST_ALL", "1")
    collect_dashboard_evidence(root)
    ledger = root / ".hyodo/history.jsonl"
    (first,) = ledger.read_bytes().splitlines()
    ledger.write_bytes(first)
    second = collect_dashboard_evidence(root)
    lines = ledger.read_bytes().splitlines()
    assert len(lines) == 2
    assert lines[0] == first
    (ref,) = emit_lens_evidence(second, "eternity", sha)["evidence_refs"]
    assert ref["digest"] == "sha256:" + hashlib.sha256(lines[1]).hexdigest()


def test_run_that_moved_to_another_clean_commit_cannot_certify_either_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, start = _project(
        tmp_path,
        config=(
            'schema = "hyodo.gates/v1"\n[gates.move]\npillar = "truth"\n'
            'command = "git switch --quiet moved"\n'
        ),
    )
    _git(root, "switch", "-qc", "moved")
    (root / "app.py").write_text("def answer():\n    return 41\n", encoding="utf-8")
    end = _commit(root)
    _git(root, "switch", "--quiet", "--detach", start)
    monkeypatch.setenv("HYODO_GATES_TRUST_ALL", "1")
    evidence = json.loads(json.dumps(collect_dashboard_evidence(root)))
    assert _git(root, "rev-parse", "HEAD") == end
    assert not _git(root, "status", "--short")
    assert evidence["gates"]["move"]["status"] == "PASS"
    for sha in (start, end):
        for lens in ("truth", "eternity"):
            receipt = emit_lens_evidence(evidence, lens, sha)
            assert receipt["state"] == "UNOBSERVED"
            assert receipt["evidence_refs"] == []


def test_a_same_named_gate_does_not_hide_local_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, sha = _project(
        tmp_path,
        config=(
            'schema = "hyodo.gates/v1"\n[gates."local:history-append"]\n'
            'pillar = "eternity"\ncommand = "true"\n'
        ),
    )
    monkeypatch.setenv("HYODO_GATES_TRUST_ALL", "1")
    receipt = emit_lens_evidence(collect_dashboard_evidence(root), "eternity", sha)
    assert receipt["state"] == "OBSERVED"
    assert {entry["kind"] for entry in receipt["evidence_refs"]} == {"gate", "history_receipt"}
    assert len(set(receipt["coverage"]["proxies_observed"])) == 2


def test_builtin_launch_denial_is_not_execution_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _ = _project(tmp_path)
    (root / ".hyodo/gates.toml").unlink()
    sha = _commit(root)
    monkeypatch.setattr("hyodo.cli.main._module_importable", lambda name, **_: name == "pyright")
    real_run = subprocess.run

    def deny_typecheck(args, *other, **kwargs):
        if "pyright" in args:
            raise PermissionError("test fixture denied the process launch")
        return real_run(args, *other, **kwargs)

    monkeypatch.setattr("hyodo.cli.main.subprocess.run", deny_typecheck)
    evidence = json.loads(json.dumps(collect_dashboard_evidence(root)))
    assert evidence["gates"]["typecheck"]["status"] == "FAIL"
    assert evidence["gates"]["typecheck"]["execution_observed"] is False
    receipt = emit_lens_evidence(evidence, "eternity", sha)
    assert receipt["state"] == "UNOBSERVED"
    assert receipt["evidence_refs"] == []
    assert "history_no_executed_gate" in receipt["residuals"]

    evidence["gates"]["typecheck"]["execution_observed"] = True
    receipt = emit_lens_evidence(evidence, "eternity", sha)
    assert receipt["state"] == "UNOBSERVED"
    assert "history_digest_unobserved" in receipt["residuals"]


def test_missing_pillar_is_not_an_explicit_unattributed_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _ = _project(tmp_path)
    (root / ".hyodo/gates.toml").unlink()
    (root / "scripts").mkdir()
    (root / "scripts/generate_sbom.py").write_text(
        "print('fixture SBOM check')\n", encoding="utf-8"
    )
    sha = _commit(root)
    monkeypatch.setattr("hyodo.cli.main._module_importable", lambda name, **_: False)
    evidence = json.loads(json.dumps(collect_dashboard_evidence(root)))
    assert evidence["gates"]["sbom"]["status"] == "PASS"
    assert evidence["gates"]["sbom"]["pillar"] is None
    assert evidence["gates"]["sbom"]["execution_observed"] is True
    assert emit_lens_evidence(evidence, "eternity", sha)["state"] == "OBSERVED"
    del evidence["gates"]["sbom"]["pillar"]
    receipt = emit_lens_evidence(evidence, "eternity", sha)
    assert receipt["state"] == "UNOBSERVED"
    assert receipt["evidence_refs"] == []


@pytest.mark.parametrize("destination", ["null_device", "external_file"])
def test_symlinked_ledger_is_not_an_observed_local_append(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, destination: str
) -> None:
    root, sha = _project(tmp_path)
    target = Path("/dev/null") if destination == "null_device" else tmp_path / "outside.jsonl"
    if destination == "external_file":
        target.write_bytes(b"")
    ledger = root / ".hyodo/history.jsonl"
    ledger.symlink_to(target)
    monkeypatch.setenv("HYODO_GATES_TRUST_ALL", "1")

    evidence = json.loads(json.dumps(collect_dashboard_evidence(root)))
    assert evidence["gates"]["tests"]["status"] == "PASS"
    assert target.read_bytes() == b""
    assert evidence["history_receipt"] == {"persistence": "UNOBSERVED"}
    receipt = emit_lens_evidence(evidence, "eternity", sha)
    assert receipt["state"] == "UNOBSERVED"
    assert receipt["evidence_refs"] == []


@pytest.mark.parametrize(("key", "value"), [("status", "BOGUS"), ("pillar", "unknown-lens")])
def test_malformed_gate_cannot_support_history_even_with_matching_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str, value: str
) -> None:
    root, sha = _project(tmp_path)
    monkeypatch.setenv("HYODO_GATES_TRUST_ALL", "1")
    evidence = json.loads(json.dumps(collect_dashboard_evidence(root)))
    evidence["gates"]["broken"] = {
        "status": "PASS",
        "pillar": "truth",
        "execution_observed": True,
        key: value,
    }
    digest = persist_history_receipt(root, evidence)
    assert digest is not None
    evidence["history_receipt"]["entry_digest"] = digest
    evidence_path = tmp_path / "dashboard.json"
    evidence_path.write_text(json.dumps(evidence), encoding="utf-8")

    result = CliRunner().invoke(
        app, ["lens-evidence", "emit", "--file", str(evidence_path), "--subject-sha", sha]
    )
    assert result.exit_code == 0, result.output
    receipt = next(row for row in json.loads(result.stdout) if row["lens"] == "eternity")
    assert receipt["state"] == "UNOBSERVED"
    assert receipt["evidence_refs"] == []


@pytest.mark.parametrize("schema", [None, "hyodo.dashboard-evidence/v1"])
def test_python_exporter_does_not_cite_history_from_unrecognized_envelope_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, schema: str | None
) -> None:
    root, sha = _project(tmp_path)
    monkeypatch.setenv("HYODO_GATES_TRUST_ALL", "1")
    evidence = json.loads(json.dumps(collect_dashboard_evidence(root)))
    assert emit_lens_evidence(evidence, "eternity", sha)["state"] == "OBSERVED"
    if schema is None:
        del evidence["schema_version"]
    else:
        evidence["schema_version"] = schema
    receipt = emit_lens_evidence(evidence, "eternity", sha)
    assert receipt["state"] == "UNOBSERVED"
    assert receipt["evidence_refs"] == []


@pytest.mark.parametrize("replacement_kind", ["symlink", "directory"])
@pytest.mark.parametrize("history_available", [True, False])
def test_gate_cannot_rebind_history_to_another_checkout_at_the_same_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replacement_kind: str, history_available: bool
) -> None:
    script = tmp_path / "swap_checkout.py"
    script.write_text(
        "import sys\nfrom pathlib import Path\n"
        "root = Path.cwd()\n"
        "sibling = root.with_name('replacement')\n"
        "root.rename(root.with_name('measured'))\n"
        "if sys.argv[1] == 'symlink':\n"
        "    root.symlink_to(sibling, target_is_directory=True)\n"
        "else:\n"
        "    sibling.rename(root)\n",
        encoding="utf-8",
    )
    command = shlex.join([sys.executable, str(script), replacement_kind])
    root, sha = _project(
        tmp_path,
        config=(
            'schema = "hyodo.gates/v1"\n[gates.swap]\npillar = "truth"\n'
            f"command = {json.dumps(command)}\n"
        ),
    )
    replacement = tmp_path / "replacement"
    _git(tmp_path, "clone", "--local", "--no-hardlinks", "--quiet", str(root), str(replacement))
    monkeypatch.setenv("HYODO_GATES_TRUST_ALL", "1")
    if not history_available:
        monkeypatch.setattr("hyodo.workspace_io._SUPPORTED", False)

    evidence = json.loads(json.dumps(collect_dashboard_evidence(root)))
    measured = tmp_path / "measured"
    assert _git(root, "rev-parse", "HEAD") == _git(measured, "rev-parse", "HEAD") == sha
    assert not _git(root, "status", "--short")
    assert evidence["gates"]["swap"]["status"] == "PASS"
    assert not (root / ".hyodo/history.jsonl").exists()
    assert not (measured / ".hyodo/history.jsonl").exists()
    assert evidence["history_receipt"] == {"persistence": "UNOBSERVED"}
    assert emit_lens_evidence(evidence, "eternity", sha)["evidence_refs"] == []
    assert emit_lens_evidence(evidence, "truth", sha)["state"] == "UNOBSERVED"


@pytest.mark.parametrize("failure_mode", ["unavailable", "search_only"])
def test_unavailable_history_pin_preserves_independently_bound_truth_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure_mode: str
) -> None:
    ancestor = tmp_path / "ancestor"
    ancestor.mkdir()
    root, sha = _project(ancestor)
    monkeypatch.setenv("HYODO_GATES_TRUST_ALL", "1")
    if failure_mode == "unavailable":
        monkeypatch.setattr("hyodo.workspace_io._SUPPORTED", False)
    else:
        if getattr(os, "geteuid", lambda: 0)() == 0:
            pytest.skip("search-only directory denial needs an unprivileged POSIX user")
        ancestor.chmod(0o111)

    try:
        with pin_history_root(root) as root_fd:
            assert root_fd is None
        assert _git(root, "rev-parse", "HEAD") == sha
        assert not _git(root, "status", "--short")
        evidence = json.loads(json.dumps(collect_dashboard_evidence(root)))
    finally:
        if failure_mode == "search_only":
            ancestor.chmod(0o700)

    assert evidence["gates"]["tests"]["status"] == "PASS"
    assert evidence["provenance"]["target_commit"] == sha
    assert evidence["provenance"]["target_dirty"] is False
    assert evidence["history_receipt"] == {"persistence": "UNOBSERVED"}
    assert not (root / ".hyodo/history.jsonl").exists()
    truth = emit_lens_evidence(evidence, "truth", sha)
    assert truth["state"] == "OBSERVED"
    (ref,) = truth["evidence_refs"]
    assert ref["kind"] == "gate"
    assert emit_lens_evidence(evidence, "eternity", sha)["state"] == "UNOBSERVED"


@pytest.mark.parametrize("complete", [False, True])
def test_history_readback_requires_a_whole_row_after_an_interleaved_append(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, complete: bool
) -> None:
    root, sha = _project(tmp_path)
    ledger = root / ".hyodo/history.jsonl"
    original = b'{"gates": {}}\n'
    interleaved = b'{"gates": {}, "competing": true}\n' if complete else b'{"interrupted":'
    ledger.write_bytes(original)
    monkeypatch.setenv("HYODO_GATES_TRUST_ALL", "1")
    normal_fdopen = os.fdopen

    @contextmanager
    def inject_writer(handle):
        with handle:
            original_write = handle.write

            def interleave(payload: bytes) -> int:
                with ledger.open("ab", buffering=0) as competing:
                    assert competing.write(interleaved) == len(interleaved)
                return original_write(payload)

            handle.write = interleave
            yield handle

    def fdopen(fd: int, mode: str = "r", *args, **kwargs):
        handle = normal_fdopen(fd, mode, *args, **kwargs)
        if mode == "r+b" and kwargs.get("buffering") == 0:
            return inject_writer(handle)
        return handle

    monkeypatch.setattr("hyodo.pillars.os.fdopen", fdopen)
    evidence = json.loads(json.dumps(collect_dashboard_evidence(root)))
    assert evidence["gates"]["tests"]["status"] == "PASS"
    written = ledger.read_bytes()
    assert written.startswith(original + interleaved)
    receipt = emit_lens_evidence(evidence, "eternity", sha)
    if complete:
        assert receipt["state"] == "OBSERVED"
        (ref,) = receipt["evidence_refs"]
        (_, _, row) = written.splitlines()
        assert ref["digest"] == "sha256:" + hashlib.sha256(row).hexdigest()
    else:
        assert evidence["history_receipt"] == {"persistence": "UNOBSERVED"}
        assert receipt["state"] == "UNOBSERVED"
        assert receipt["evidence_refs"] == []
