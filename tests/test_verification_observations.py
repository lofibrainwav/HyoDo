"""Regression tests through the real exact-candidate caller."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from hyodo import verification_observations as observations
from hyodo.independent_verifier import verify_exact_candidate
from hyodo.nameplate import build_nameplate

WHEN = "2026-12-14T09:00:00+00:00"


@dataclass
class Harness:
    root: Path
    artifacts: Path
    sha: str
    plate: dict[str, Any]
    report: dict[str, Any]
    manifest: dict[str, Any]

    def save(self, raw: bytes | None = None) -> None:
        data = raw if raw is not None else json.dumps(self.report).encode()
        (self.artifacts / "check.json").write_bytes(data)
        self.manifest["checks"][0]["source"]["sha256"] = hashlib.sha256(data).hexdigest()

    def verify(self, **kwargs: Any) -> dict[str, Any]:
        options = {
            "root": self.root,
            "expected_artifact_sha": self.sha,
            "verifier_nameplate": self.plate,
            "evidence": {"verification": self.manifest},
            "artifact_root": self.artifacts,
            "observed_at": WHEN,
        }
        options.update(kwargs)
        return verify_exact_candidate(**options)


@pytest.fixture
def harness(tmp_path: Path) -> Harness:
    root = tmp_path / "candidate"
    artifacts = tmp_path / "artifacts"
    root.mkdir()
    artifacts.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(
        ["git", "-C", str(root), "config", "user.email", "test@example.invalid"], check=True
    )
    subprocess.run(["git", "-C", str(root), "config", "user.name", "test"], check=True)
    baseline = b"def test_baseline():\n    assert 1 + 1 == 2\n"
    (root / "test_baseline.py").write_bytes(baseline)
    subprocess.run(["git", "-C", str(root), "add", "test_baseline.py"], check=True)
    subprocess.run(["git", "-C", str(root), "commit", "-qm", "candidate"], check=True)
    sha = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
    plate = build_nameplate(
        actor_id="verifier-01",
        role="verifier",
        repo="example/HyoDo",
        exact_artifact_sha=sha,
        observed_at=WHEN,
        runtime={
            "host": "test-host",
            "provider": "test-provider",
            "model": "test-model",
            "mode": "read-only",
            "session_id": "verifier-session",
            "github_actor": "UNOBSERVED",
            "actor_id": "verifier-01",
        },
    )
    (artifacts / "baseline.py").write_bytes(baseline)
    report = {
        "schema_version": observations.CHECK_OBSERVATION_SCHEMA_VERSION,
        "check_id": "unit",
        "exact_artifact_sha": sha,
        "evaluator_nameplate": copy.deepcopy(plate),
        "provenance": {
            "authorship": "HUMAN",
            "baseline": {"path": "baseline.py", "sha256": hashlib.sha256(baseline).hexdigest()},
        },
        "result": {
            "command": ["python", "-m", "pytest", "test_baseline.py"],
            "exit_code": 0,
            "passed": 1,
            "failed": 0,
            "skipped": 0,
        },
    }
    manifest = {
        "schema_version": observations.VERIFICATION_OBSERVATIONS_SCHEMA_VERSION,
        "exact_artifact_sha": sha,
        "checks": [{"check_id": "unit", "source": {"path": "check.json", "sha256": "0" * 64}}],
    }
    result = Harness(root, artifacts, sha, plate, report, manifest)
    result.save()
    return result


def _reasons(result: dict[str, Any]) -> str:
    return "\n".join(result["residuals"])


def test_real_process_result_is_bound_and_read_only(harness: Harness) -> None:
    command = [sys.executable, "-c", "assert 1 + 1 == 2"]
    process = subprocess.run(command, check=False, capture_output=True)
    harness.report["result"]["command"] = command
    harness.report["result"]["exit_code"] = process.returncode
    harness.save()
    before = {path.name: path.read_bytes() for path in harness.artifacts.iterdir()}
    evidence = {"verification": copy.deepcopy(harness.manifest)}
    result = harness.verify(evidence=evidence)

    assert process.returncode == 0
    assert result["verdict"] == "PASS"
    assert result["isolation_scope"] == "CONTRACT_LEVEL"
    summary = result["evidence"]["verification_summary"]
    assert summary["scope"] == "HOST_REPORTED"
    assert summary["verdict"] == "PASS"
    assert (
        summary["checks"][0]["baseline_sha256"]
        == harness.report["provenance"]["baseline"]["sha256"]
    )
    assert summary["checks"][0]["evaluator_actor_id"] == "verifier-01"
    assert summary["checks"][0]["host"] == "test-host"
    assert summary["checks"][0]["observed_at"] == WHEN
    assert "reported_process_execution_unproven" in result["residuals"]
    assert "reported_authorship_unproven" in result["residuals"]
    assert "process_credential_isolation_unproven" in result["residuals"]
    assert evidence == {"verification": harness.manifest}
    assert result["evidence"]["verification"] == evidence["verification"]
    assert before == {path.name: path.read_bytes() for path in harness.artifacts.iterdir()}
    assert not (harness.root / ".hyodo").exists()


def test_legacy_factory_evidence_keeps_contract_only_pass(harness: Harness) -> None:
    evidence = {"checks": {"handoff": "observed"}, "verify_exit_code": 0}
    result = harness.verify(evidence=evidence, artifact_root=None)
    assert result["verdict"] == "PASS"
    assert result["isolation_scope"] == "CONTRACT_LEVEL"
    assert result["evidence"] == evidence
    assert "verification_observations_unobserved" in result["residuals"]


def test_self_asserted_summary_is_rejected_and_preserved(harness: Harness) -> None:
    evidence = {
        "verification": harness.manifest,
        "verification_summary": {"verdict": "PASS", "scope": "ENFORCED"},
    }
    before = copy.deepcopy(evidence)
    result = harness.verify(evidence=evidence)
    assert result["verdict"] == "BLOCK"
    assert result["evidence"] == before
    assert evidence == before
    assert "verification_summary_reserved" in result["residuals"]


@pytest.mark.parametrize(
    "value",
    [None, True, [], "PASS", {}, {"verified_in_running_env": True}],
)
def test_malformed_opt_in_cannot_reuse_legacy_pass(harness: Harness, value: Any) -> None:
    result = harness.verify(evidence={"verification": value})
    assert result["verdict"] == "BLOCK"


def test_empty_checks_are_unobserved(harness: Harness) -> None:
    harness.manifest["checks"] = []
    result = harness.verify()
    assert result["verdict"] == "UNOBSERVED"
    assert "verification_checks_unobserved" in result["residuals"]


def test_document_cannot_choose_artifact_root(harness: Harness) -> None:
    harness.manifest["artifact_root"] = str(harness.artifacts)
    assert harness.verify()["verdict"] == "BLOCK"


def test_artifact_root_must_be_supplied_by_host(harness: Harness) -> None:
    result = harness.verify(artifact_root=None)
    assert result["verdict"] == "UNOBSERVED"
    assert "verification_artifact_root_unobserved" in result["residuals"]


@pytest.mark.parametrize("authorship", ["HUMAN", "AI", "MIXED"])
def test_known_authorship_remains_host_reported(harness: Harness, authorship: str) -> None:
    harness.report["provenance"]["authorship"] = authorship
    harness.save()
    result = harness.verify()
    assert result["verdict"] == "PASS"
    assert result["evidence"]["verification_summary"]["checks"][0]["authorship"] == authorship
    assert "reported_authorship_unproven" in result["residuals"]


@pytest.mark.parametrize("field", ["authorship", "baseline"])
def test_unknown_origin_is_not_inferred_from_unmodified_files(harness: Harness, field: str) -> None:
    harness.report["provenance"][field] = "UNOBSERVED"
    harness.save()
    result = harness.verify()
    assert result["verdict"] == "UNOBSERVED"
    assert f"{field}_unobserved" in _reasons(result)


def test_failure_dominates_unknown_provenance(harness: Harness) -> None:
    command = [sys.executable, "-c", "raise SystemExit(7)"]
    process = subprocess.run(command, check=False, capture_output=True)
    harness.report["result"].update(
        command=command, exit_code=process.returncode, passed=0, failed=1
    )
    harness.report["provenance"]["authorship"] = "UNOBSERVED"
    harness.save()
    result = harness.verify()
    assert process.returncode == 7
    assert result["verdict"] == "BLOCK"
    assert "check_failed" in _reasons(result)
    assert "authorship_unobserved" in _reasons(result)


@pytest.mark.parametrize(("field", "value"), [("exit_code", 1), ("failed", 1)])
def test_either_failure_signal_blocks(harness: Harness, field: str, value: int) -> None:
    harness.report["result"][field] = value
    harness.save()
    assert harness.verify()["verdict"] == "BLOCK"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("exit_code", False),
        ("exit_code", "0"),
        ("exit_code", 0.0),
        ("passed", True),
        ("passed", "1"),
        ("failed", -1),
        ("skipped", None),
        ("command", []),
        ("command", "pytest"),
    ],
)
def test_wrong_result_types_never_pass(harness: Harness, field: str, value: Any) -> None:
    harness.report["result"][field] = value
    harness.save()
    result = harness.verify()
    assert result["verdict"] == "BLOCK"
    assert "check_result_invalid" in _reasons(result)


@pytest.mark.parametrize("skipped", [0, 5])
def test_exit_zero_without_executed_checks_is_unobserved(harness: Harness, skipped: int) -> None:
    harness.report["result"].update(passed=0, skipped=skipped)
    harness.save()
    result = harness.verify()
    assert result["verdict"] == "UNOBSERVED"
    assert "executed_checks_unobserved" in _reasons(result)


@pytest.mark.parametrize("target", ["manifest", "report", "nameplate"])
def test_every_candidate_binding_is_checked(harness: Harness, target: str) -> None:
    if target == "manifest":
        harness.manifest["exact_artifact_sha"] = "b" * 40
    elif target == "report":
        harness.report["exact_artifact_sha"] = "b" * 40
    else:
        harness.report["evaluator_nameplate"]["exact_artifact_sha"] = "b" * 40
    harness.save()
    assert harness.verify()["verdict"] == "BLOCK"


def test_candidate_head_change_blocks_even_with_valid_artifacts(harness: Harness) -> None:
    subprocess.run(
        ["git", "-C", str(harness.root), "commit", "--allow-empty", "-qm", "new candidate"],
        check=True,
    )
    result = harness.verify()
    assert result["verdict"] == "BLOCK"
    assert "exact_artifact_sha_mismatch" in result["residuals"]


@pytest.mark.parametrize("field", ["actor_id", "session_id", "host", "repo"])
def test_evaluator_identity_must_match(harness: Harness, field: str) -> None:
    harness.report["evaluator_nameplate"][field] = "other"
    harness.save()
    result = harness.verify()
    assert result["verdict"] == "BLOCK"
    assert f"evaluator_{field}_mismatch" in _reasons(result)


@pytest.mark.parametrize("field", ["actor_id", "session_id", "host"])
def test_unknown_evaluator_fact_is_unobserved(harness: Harness, field: str) -> None:
    harness.report["evaluator_nameplate"][field] = "UNOBSERVED"
    harness.save()
    result = harness.verify()
    assert result["verdict"] == "UNOBSERVED"


def test_missing_observation_time_is_invalid_under_existing_nameplate_schema(
    harness: Harness,
) -> None:
    harness.report["evaluator_nameplate"]["observed_at"] = "UNOBSERVED"
    harness.save()
    result = harness.verify()
    assert result["verdict"] == "BLOCK"
    assert "evaluator_nameplate_invalid" in _reasons(result)


@pytest.mark.parametrize("field", ["evaluator_nameplate", "provenance", "result"])
@pytest.mark.parametrize("value", [None, True, [], "observed"])
def test_wrong_observation_types_fail_closed(harness: Harness, field: str, value: Any) -> None:
    harness.report[field] = value
    harness.save()
    assert harness.verify()["verdict"] == "BLOCK"


def test_naive_observation_time_is_unobserved(harness: Harness) -> None:
    harness.report["evaluator_nameplate"]["observed_at"] = "2026-12-14T09:00:00"
    harness.save()
    assert harness.verify()["verdict"] == "UNOBSERVED"


@pytest.mark.parametrize("name", ["check.json", "baseline.py"])
def test_original_bytes_must_match_full_digest(harness: Harness, name: str) -> None:
    (harness.artifacts / name).write_bytes(b"tampered")
    result = harness.verify()
    assert result["verdict"] == "BLOCK"
    assert "digest_mismatch" in _reasons(result)


@pytest.mark.parametrize("name", ["check.json", "baseline.py"])
def test_missing_source_is_unobserved(harness: Harness, name: str) -> None:
    (harness.artifacts / name).unlink()
    result = harness.verify()
    assert result["verdict"] == "UNOBSERVED"
    assert "source_unobserved" in _reasons(result)


@pytest.mark.parametrize(
    "path",
    [
        "../check.json",
        "/etc/passwd",
        "sub/../../check.json",
        "./check.json",
        "sub//check.json",
        "a\\b",
        "a\x00b",
    ],
)
def test_unsafe_reference_paths_are_rejected(harness: Harness, path: str) -> None:
    harness.manifest["checks"][0]["source"]["path"] = path
    result = harness.verify()
    assert result["verdict"] == "BLOCK"
    assert "verification_check_reference_invalid" in result["residuals"]


@pytest.mark.parametrize("target_inside", [True, False])
def test_artifact_symlinks_are_not_followed(harness: Harness, target_inside: bool) -> None:
    original = harness.artifacts / "check.json"
    target = (
        harness.artifacts / "other.json" if target_inside else harness.root.parent / "outside.json"
    )
    original.rename(target)
    original.symlink_to(target)
    result = harness.verify()
    assert result["verdict"] == "BLOCK"
    assert "source_unsafe_or_unreadable" in _reasons(result)


def test_artifact_root_symlink_is_not_followed(harness: Harness) -> None:
    link = harness.root.parent / "artifact-link"
    link.symlink_to(harness.artifacts, target_is_directory=True)
    result = harness.verify(artifact_root=link)
    assert result["verdict"] == "UNOBSERVED"


def test_pinned_root_cannot_be_redirected_after_open(harness: Harness, monkeypatch: Any) -> None:
    original_open = observations.open_workspace_file
    moved = harness.artifacts.with_name("original-artifacts")
    redirected = False

    def swap_root(root: Path, relative: Path, flags: int, **kwargs: Any) -> int:
        nonlocal redirected
        if not redirected:
            redirected = True
            harness.artifacts.rename(moved)
            harness.artifacts.mkdir()
            (harness.artifacts / "check.json").write_bytes(b"redirected")
        return original_open(root, relative, flags, **kwargs)

    monkeypatch.setattr(observations, "open_workspace_file", swap_root)
    result = harness.verify()
    assert redirected
    assert result["verdict"] == "PASS"
    assert (harness.artifacts / "check.json").read_bytes() == b"redirected"


def test_fifo_is_rejected_without_waiting_for_a_writer(harness: Harness) -> None:
    source = harness.artifacts / "check.json"
    source.unlink()
    os.mkfifo(source)
    result = harness.verify()
    assert result["verdict"] == "BLOCK"
    assert "source_not_regular" in _reasons(result)


def test_artifact_size_is_bounded(harness: Harness, monkeypatch: Any) -> None:
    monkeypatch.setattr(observations, "MAX_ARTIFACT_BYTES", 128)
    result = harness.verify()
    assert result["verdict"] == "BLOCK"
    assert "source_too_large" in _reasons(result)


@pytest.mark.parametrize("raw", [b"null", b"[]", b"true", b'{"a":1,"a":2}', b"NaN", b"{"])
def test_invalid_json_source_is_not_evidence(harness: Harness, raw: bytes) -> None:
    harness.save(raw)
    assert harness.verify()["verdict"] == "BLOCK"


def test_duplicate_check_ids_block(harness: Harness) -> None:
    harness.manifest["checks"].append(copy.deepcopy(harness.manifest["checks"][0]))
    assert harness.verify()["verdict"] == "BLOCK"


def test_failed_check_is_not_hidden_by_a_second_success(harness: Harness) -> None:
    harness.report["result"]["failed"] = 1
    harness.save()
    successful = copy.deepcopy(harness.report)
    successful["check_id"] = "second"
    successful["result"]["failed"] = 0
    data = json.dumps(successful).encode()
    (harness.artifacts / "second.json").write_bytes(data)
    harness.manifest["checks"].append(
        {
            "check_id": "second",
            "source": {"path": "second.json", "sha256": hashlib.sha256(data).hexdigest()},
        }
    )
    result = harness.verify()
    assert result["verdict"] == "BLOCK"
    assert [check["verdict"] for check in result["evidence"]["verification_summary"]["checks"]] == [
        "BLOCK",
        "PASS",
    ]


def test_reported_command_is_never_executed(harness: Harness) -> None:
    marker = harness.root.parent / "must-not-exist"
    harness.report["result"]["command"] = ["touch", str(marker)]
    harness.save()
    result = harness.verify()
    assert not marker.exists()
    assert result["evidence"]["verification_summary"]["scope"] == "HOST_REPORTED"
    assert "reported_process_execution_unproven" in result["residuals"]


def test_public_schemas_accept_inputs_and_unchanged_outer_envelope(harness: Harness) -> None:
    schema_dir = Path(__file__).parents[1] / "schemas"
    registry: Registry = Registry()
    schemas = {}
    for name in [
        "verification-observations-v1",
        "check-observation-v1",
        "independent-verifier-v1",
        "agent-nameplate-v1",
    ]:
        schema = json.loads((schema_dir / f"{name}.schema.json").read_text())
        schemas[name] = schema
        registry = registry.with_resource(schema["$id"], Resource.from_contents(schema))
    for name, payload in [
        ("verification-observations-v1", harness.manifest),
        ("check-observation-v1", harness.report),
        ("independent-verifier-v1", harness.verify()),
    ]:
        Draft202012Validator(schemas[name], registry=registry).validate(payload)


@pytest.mark.parametrize("role", [[], {}])
def test_original_evaluator_role_type_is_rejected(harness: Harness, role: object) -> None:
    harness.report["evaluator_nameplate"]["role"] = role
    harness.save()
    result = harness.verify()
    assert result["verdict"] == "BLOCK"
    assert "evaluator_nameplate_invalid" in _reasons(result)
    assert "invalid_field:role" in _reasons(result)


def test_unencodable_baseline_path_is_blocked(harness: Harness) -> None:
    harness.report["provenance"]["baseline"]["path"] = chr(0xD800)
    harness.save()
    result = harness.verify()
    assert result["verdict"] == "BLOCK"
    assert "baseline_source_unsafe_or_unreadable" in _reasons(result)
