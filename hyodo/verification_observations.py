"""Validate opt-in, artifact-bound check observations without executing them.

The host selects a dedicated artifact root. Evidence cannot select that root.
Matching bytes bind a host report to its source; they do not authenticate its
author or prove that the reported process ran.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, TypedDict

from hyodo.nameplate import UNOBSERVED, validate_nameplate_for_artifact
from hyodo.workspace_io import open_workspace_file, open_workspace_root

VERIFICATION_OBSERVATIONS_SCHEMA_VERSION = "hyodo.verification-observations/v1"
CHECK_OBSERVATION_SCHEMA_VERSION = "hyodo.check-observation/v1"
VERIFICATION_SUMMARY_SCHEMA_VERSION = "hyodo.verification-summary/v1"
MAX_ARTIFACT_BYTES = 1024 * 1024
MAX_CHECKS = 100
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_CHECK_ID = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
_AUTHORSHIPS = frozenset({"HUMAN", "AI", "MIXED", UNOBSERVED})
Verdict = Literal["PASS", "BLOCK", "UNOBSERVED"]


class ArtifactReference(TypedDict):
    """A root-relative artifact path and the exact SHA-256 of its bytes."""

    path: str
    sha256: str


class CheckReference(TypedDict):
    """A unique check identifier linked to one original observation artifact."""

    check_id: str
    source: ArtifactReference


class VerificationObservations(TypedDict):
    """The host-selected check references for one exact candidate."""

    schema_version: str
    exact_artifact_sha: str
    checks: list[CheckReference]


class CheckProvenance(TypedDict):
    """Reported test authorship and the original baseline artifact reference."""

    authorship: Literal["HUMAN", "AI", "MIXED", "UNOBSERVED"]
    baseline: ArtifactReference | Literal["UNOBSERVED"]


class CheckResult(TypedDict):
    """Reported command outcome and observed test counts."""

    command: list[str]
    exit_code: int
    passed: int
    failed: int
    skipped: int


class CheckObservation(TypedDict):
    """One original host report with evaluator, provenance, and result fields."""

    schema_version: str
    check_id: str
    exact_artifact_sha: str
    evaluator_nameplate: dict[str, Any]
    provenance: CheckProvenance
    result: CheckResult


class CheckSummary(TypedDict):
    """Normalized findings for an individual original check artifact."""

    check_id: str
    verdict: Verdict
    source_sha256: str
    baseline_sha256: str
    authorship: str
    evaluator_actor_id: str
    host: str
    observed_at: str
    reasons: list[str]


class VerificationSummary(TypedDict):
    """Aggregate host-reported findings and their remaining trust limitations."""

    schema_version: str
    scope: Literal["HOST_REPORTED"]
    verdict: Verdict
    checks: list[CheckSummary]
    reasons: list[str]
    residuals: list[str]


class _ArtifactError(Exception):
    def __init__(self, reason: str, *, unobserved: bool = False) -> None:
        self.reason = reason
        self.unobserved = unobserved


def _fields(value: Any, required: set[str]) -> bool:
    return isinstance(value, dict) and set(value) == required


def _reference(value: Any) -> bool:
    if not _fields(value, {"path", "sha256"}):
        return False
    path, digest = value["path"], value["sha256"]
    return (
        isinstance(path, str)
        and 0 < len(path) <= 512
        and all(ord(character) >= 32 for character in path)
        and "\\" not in path
        and all(part not in {"", ".", ".."} for part in path.split("/"))
        and not Path(path).is_absolute()
        and isinstance(digest, str)
        and _SHA256.fullmatch(digest) is not None
    )


def _read_artifact(root: Path, root_fd: int, source: ArtifactReference) -> bytes:
    """Bound regular-file reads beneath a pinned root, including the leaf."""
    try:
        fd = open_workspace_file(
            root,
            Path(source["path"]),
            os.O_RDONLY | os.O_NONBLOCK,
            root_fd=root_fd,
        )
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise _ArtifactError("source_not_regular")
            if info.st_size > MAX_ARTIFACT_BYTES:
                raise _ArtifactError("source_too_large")
            data = stream.read(MAX_ARTIFACT_BYTES + 1)
    except FileNotFoundError as exc:
        raise _ArtifactError("source_unobserved", unobserved=True) from exc
    except (OSError, UnicodeError) as exc:
        raise _ArtifactError("source_unsafe_or_unreadable") from exc
    if len(data) > MAX_ARTIFACT_BYTES:
        raise _ArtifactError("source_too_large")
    if hashlib.sha256(data).hexdigest() != source["sha256"]:
        raise _ArtifactError("source_digest_mismatch")
    return data


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate JSON member")
        value[key] = item
    return value


def _reject_constant(value: str) -> None:
    raise ValueError("non-finite JSON number")


def _observed_time(value: Any) -> bool:
    if not isinstance(value, str) or value == UNOBSERVED:
        return False
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return parsed.utcoffset() is not None


def _result_valid(value: Any) -> bool:
    if not _fields(value, {"command", "exit_code", "passed", "failed", "skipped"}):
        return False
    command = value["command"]
    return (
        isinstance(command, list)
        and 0 < len(command) <= 128
        and all(isinstance(part, str) and 0 < len(part) <= 4096 for part in command)
        and type(value["exit_code"]) is int
        and all(
            type(value[key]) is int and value[key] >= 0 for key in ("passed", "failed", "skipped")
        )
    )


def _check(
    reference: CheckReference,
    *,
    root: Path,
    root_fd: int,
    expected_artifact_sha: str,
    verifier_nameplate: Mapping[str, Any],
) -> CheckSummary:
    reasons: list[str] = []
    unknown: list[str] = []
    summary: CheckSummary = {
        "check_id": reference["check_id"],
        "verdict": "UNOBSERVED",
        "source_sha256": reference["source"]["sha256"],
        "baseline_sha256": UNOBSERVED,
        "authorship": UNOBSERVED,
        "evaluator_actor_id": UNOBSERVED,
        "host": UNOBSERVED,
        "observed_at": UNOBSERVED,
        "reasons": [],
    }
    try:
        data = _read_artifact(root, root_fd, reference["source"])
        observation = json.loads(
            data, object_pairs_hook=_unique_object, parse_constant=_reject_constant
        )
        if observation is None:
            reasons.append("observation_shape_invalid")
    except _ArtifactError as exc:
        (unknown if exc.unobserved else reasons).append(exc.reason)
        observation = None
    except (ValueError, UnicodeError, RecursionError):
        reasons.append("source_json_invalid")
        observation = None

    if observation is not None:
        if not _fields(
            observation,
            {
                "schema_version",
                "check_id",
                "exact_artifact_sha",
                "evaluator_nameplate",
                "provenance",
                "result",
            },
        ):
            reasons.append("observation_shape_invalid")
        else:
            if observation["schema_version"] != CHECK_OBSERVATION_SCHEMA_VERSION:
                reasons.append("observation_version_invalid")
            if observation["check_id"] != reference["check_id"]:
                reasons.append("check_id_mismatch")
            if observation["exact_artifact_sha"] != expected_artifact_sha:
                reasons.append("exact_artifact_sha_mismatch")

            valid, plate_reasons, plate = validate_nameplate_for_artifact(
                observation["evaluator_nameplate"], expected_artifact_sha
            )
            if not valid or plate is None:
                reasons.append("evaluator_nameplate_invalid")
                reasons.extend(plate_reasons)
            else:
                for key in ("actor_id", "session_id", "host", "repo"):
                    if plate[key] == UNOBSERVED:
                        unknown.append(f"evaluator_{key}_unobserved")
                    elif plate[key] != verifier_nameplate.get(key):
                        reasons.append(f"evaluator_{key}_mismatch")
                if plate["role"] != "verifier":
                    reasons.append("evaluator_role_invalid")
                if not _observed_time(plate["observed_at"]):
                    unknown.append("evaluator_time_unobserved")
                summary["evaluator_actor_id"] = plate["actor_id"]
                summary["host"] = plate["host"]
                summary["observed_at"] = plate["observed_at"]

            provenance = observation["provenance"]
            if (
                not _fields(provenance, {"authorship", "baseline"})
                or not isinstance(provenance["authorship"], str)
                or provenance["authorship"] not in _AUTHORSHIPS
            ):
                reasons.append("provenance_invalid")
            else:
                summary["authorship"] = provenance["authorship"]
                if provenance["authorship"] == UNOBSERVED:
                    unknown.append("authorship_unobserved")
                baseline = provenance["baseline"]
                if baseline == UNOBSERVED:
                    unknown.append("baseline_unobserved")
                elif not _reference(baseline):
                    reasons.append("baseline_reference_invalid")
                else:
                    try:
                        _read_artifact(root, root_fd, baseline)
                    except _ArtifactError as exc:
                        (unknown if exc.unobserved else reasons).append(f"baseline_{exc.reason}")
                    else:
                        summary["baseline_sha256"] = baseline["sha256"]

            result = observation["result"]
            if not _result_valid(result):
                reasons.append("check_result_invalid")
            elif result["exit_code"] != 0 or result["failed"] > 0:
                reasons.append("check_failed")
            elif result["passed"] == 0:
                unknown.append("executed_checks_unobserved")

    summary["verdict"] = "BLOCK" if reasons else "UNOBSERVED" if unknown else "PASS"
    summary["reasons"] = [*reasons, *unknown]
    return summary


def assess_verification_observations(
    raw: Any,
    *,
    expected_artifact_sha: str,
    verifier_nameplate: Mapping[str, Any],
    artifact_root: Path | None,
) -> VerificationSummary:
    """Consume original artifacts for the exact candidate, without running code.

    A PASS means the supplied host reports are structurally valid, bound to
    matching files and this candidate, and report nonempty successful checks.
    It does not establish process execution, authorship, independence, or the
    completeness of the host-selected check set.
    """
    summary: VerificationSummary = {
        "schema_version": VERIFICATION_SUMMARY_SCHEMA_VERSION,
        "scope": "HOST_REPORTED",
        "verdict": "UNOBSERVED",
        "checks": [],
        "reasons": [],
        "residuals": [
            "reported_process_execution_unproven",
            "reported_authorship_unproven",
            "required_check_set_host_owned",
        ],
    }
    if (
        not _fields(raw, {"schema_version", "exact_artifact_sha", "checks"})
        or raw["schema_version"] != VERIFICATION_OBSERVATIONS_SCHEMA_VERSION
        or not isinstance(raw["checks"], list)
        or len(raw["checks"]) > MAX_CHECKS
    ):
        summary["verdict"] = "BLOCK"
        summary["reasons"] = ["verification_observations_invalid"]
        return summary
    if raw["exact_artifact_sha"] != expected_artifact_sha:
        summary["verdict"] = "BLOCK"
        summary["reasons"] = ["verification_artifact_sha_mismatch"]
        return summary
    if not raw["checks"]:
        summary["reasons"] = ["verification_checks_unobserved"]
        return summary
    identifiers: set[str] = set()
    for check in raw["checks"]:
        if (
            not _fields(check, {"check_id", "source"})
            or not isinstance(check["check_id"], str)
            or not _CHECK_ID.fullmatch(check["check_id"])
            or check["check_id"] in identifiers
            or not _reference(check["source"])
        ):
            summary["verdict"] = "BLOCK"
            summary["reasons"] = ["verification_check_reference_invalid"]
            return summary
        identifiers.add(check["check_id"])
    if artifact_root is None:
        summary["reasons"] = ["verification_artifact_root_unobserved"]
        return summary
    try:
        root, root_fd = open_workspace_root(artifact_root)
    except OSError:
        summary["reasons"] = ["verification_artifact_root_unavailable"]
        return summary
    try:
        summary["checks"] = [
            _check(
                check,
                root=root,
                root_fd=root_fd,
                expected_artifact_sha=expected_artifact_sha,
                verifier_nameplate=verifier_nameplate,
            )
            for check in raw["checks"]
        ]
    finally:
        os.close(root_fd)
    verdicts = {check["verdict"] for check in summary["checks"]}
    summary["verdict"] = (
        "BLOCK" if "BLOCK" in verdicts else "UNOBSERVED" if "UNOBSERVED" in verdicts else "PASS"
    )
    summary["reasons"] = [
        f"verification_check:{check['check_id']}:{reason}"
        for check in summary["checks"]
        for reason in check["reasons"]
    ]
    return summary
