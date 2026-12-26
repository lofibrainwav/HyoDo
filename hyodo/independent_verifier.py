"""Read-only, exact-artifact independent verifier attestation.

The verifier produces evidence about a candidate. It cannot push, merge,
authorize, or turn a missing observation into a pass.
"""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from hyodo.nameplate import UNOBSERVED, validate_nameplate_for_artifact
from hyodo.provenance import clean_git_env
from hyodo.verification_observations import assess_verification_observations

INDEPENDENT_VERIFIER_SCHEMA_VERSION = "hyodo.independent-verifier/v1"
VERDICTS = frozenset({"PASS", "BLOCK", "UNOBSERVED"})


def _git(
    root: Path, *args: str, input_text: str | None = None, empty_exit_one: bool = False
) -> str | None:
    """Run a read-only git query and return stdout, or None when unobserved."""
    try:
        result = subprocess.run(
            ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(root), *args],
            check=False,
            capture_output=True,
            # Bytes, because text mode would change a carriage return in a file name.
            input=None if input_text is None else os.fsencode(input_text),
            timeout=5,
            env=clean_git_env(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode == 1 and empty_exit_one:
        return ""
    return os.fsdecode(result.stdout).strip() if result.returncode == 0 else None


def _contains_forbidden_input(value: Any) -> bool:
    if isinstance(value, Mapping):
        forbidden = {"builder_verdict", "authority", "approval", "merge"}
        return any(
            key in forbidden or _contains_forbidden_input(item) for key, item in value.items()
        )
    if isinstance(value, list):
        return any(_contains_forbidden_input(item) for item in value)
    return False


def _status_without_repository_programs(root: Path) -> str | None:
    """Avoid status paths that may invoke clean/process filters or submodule Git.

    Configuration and attributes are observations, not executable input. A
    configured but unused global filter does not block an unrelated checkout.
    This does not establish isolation from concurrent changes by another actor.
    """
    # Comparing HEAD with the index reads no work file and runs no filter, so a
    # staged change is known even where the rest of the state stays unobserved.
    staged_change = _git(
        root,
        "diff-index",
        "--cached",
        "--name-only",
        "-z",
        "--ignore-submodules=none",
        "HEAD",
        "--",
    )
    if staged_change is None or staged_change:
        return staged_change
    config = _git(
        root,
        "config",
        "--null",
        "--get-regexp",
        r"^filter\..*\.(clean|process)$",
        empty_exit_one=True,
    )
    staged = _git(root, "ls-files", "--stage", "-z")
    if config is None or staged is None:
        return None
    filters: set[str] = set()
    for entry in config.split("\0"):
        if not entry:
            continue
        key, separator, value = entry.partition("\n")
        match = re.fullmatch(r"filter\.(.+)\.(?:clean|process)", key)
        if not separator or match is None:
            return None
        if value:
            filters.add(match.group(1))
    paths: list[str] = []
    for entry in staged.split("\0"):
        if not entry:
            continue
        metadata, separator, path = entry.partition("\t")
        if not separator or len(metadata.split()) != 3:
            return None
        if metadata.split()[0] == "160000":
            return None
        paths.append(path)
    if filters and paths:
        attributes = _git(
            root, "check-attr", "-z", "--stdin", "filter", input_text="\0".join(paths) + "\0"
        )
        if attributes is None:
            return None
        fields = attributes.split("\0")
        if fields and fields[-1] == "":
            fields.pop()
        if len(fields) != len(paths) * 3 or any(
            fields[index] != "filter" for index in range(1, len(fields), 3)
        ):
            return None
        if any(fields[index] in filters for index in range(2, len(fields), 3)):
            return None
    return _git(root, "status", "--porcelain", "--ignore-submodules=all")


def observe_candidate(root: Path) -> dict[str, Any]:
    """Read the candidate checkout without changing it."""
    head = _git(root, "rev-parse", "HEAD")
    status = _status_without_repository_programs(root)
    return {
        "head_sha": head or UNOBSERVED,
        "worktree": "CLEAN" if status == "" else "DIRTY" if status is not None else UNOBSERVED,
    }


def verify_exact_candidate(
    *,
    root: Path,
    expected_artifact_sha: str,
    verifier_nameplate: Mapping[str, Any],
    evidence: Mapping[str, Any],
    observed_at: str | None = None,
    artifact_root: Path | None = None,
) -> dict[str, Any]:
    """Return a blind, read-only attestation for one exact candidate SHA.

    ``evidence`` is supplied by the harness and must not contain a builder
    verdict or authority claim. The verifier never accepts either as input.
    An optional ``verification`` block is consumed against original artifacts
    under the host-selected ``artifact_root``. Opaque legacy evidence retains
    its contract-only meaning; it cannot establish successful check execution.
    """
    observed = observe_candidate(root)
    reasons: list[str] = []
    head = observed["head_sha"]
    if head == UNOBSERVED:
        reasons.append("candidate_head_unobserved")
    elif head != expected_artifact_sha:
        reasons.append("exact_artifact_sha_mismatch")
    if observed["worktree"] == "DIRTY":
        reasons.append("candidate_worktree_dirty")
    elif observed["worktree"] == UNOBSERVED:
        reasons.append("candidate_worktree_unobserved")

    nameplate_ok, nameplate_reasons, normalized = validate_nameplate_for_artifact(
        verifier_nameplate, expected_artifact_sha
    )
    if not nameplate_ok or normalized is None:
        reasons.extend(nameplate_reasons)
    if normalized is not None and normalized["role"] != "verifier":
        reasons.append("verifier_role_required")
    if normalized is not None and normalized["actor_id"] == UNOBSERVED:
        reasons.append("verifier_actor_unobserved")
    if normalized is not None and normalized["session_id"] == UNOBSERVED:
        reasons.append("verifier_session_unobserved")

    if not isinstance(evidence, Mapping) or not evidence:
        reasons.append("verification_evidence_unobserved")
    elif _contains_forbidden_input(evidence):
        reasons.append("authority_or_builder_input_forbidden")
    if isinstance(evidence, Mapping) and "verification_summary" in evidence:
        reasons.append("verification_summary_reserved")

    unobserved_reasons = {
        "candidate_head_unobserved",
        "candidate_worktree_unobserved",
        "verifier_actor_unobserved",
        "verifier_session_unobserved",
        "verification_evidence_unobserved",
    }
    if any(reason in unobserved_reasons for reason in reasons):
        verdict = "UNOBSERVED"
    elif reasons:
        verdict = "BLOCK"
    else:
        verdict = "PASS"
    output_evidence = dict(evidence) if isinstance(evidence, Mapping) else {}
    observation_residuals: list[str] = []
    if "verification" in output_evidence and "verification_summary" not in output_evidence:
        summary = assess_verification_observations(
            output_evidence["verification"],
            expected_artifact_sha=expected_artifact_sha,
            verifier_nameplate=normalized or verifier_nameplate,
            artifact_root=artifact_root,
        )
        output_evidence["verification_summary"] = summary
        reasons.extend(summary["reasons"])
        observation_residuals.extend(summary["residuals"])
        # A reported failure must remain a block even when provenance is unknown.
        if summary["verdict"] == "BLOCK":
            verdict = "BLOCK"
        elif summary["verdict"] == "UNOBSERVED" and verdict != "BLOCK":
            verdict = "UNOBSERVED"
    else:
        observation_residuals.append("verification_observations_unobserved")

    return {
        "schema_version": INDEPENDENT_VERIFIER_SCHEMA_VERSION,
        "verdict": verdict,
        "isolation_scope": "CONTRACT_LEVEL",
        "target": {"exact_artifact_sha": expected_artifact_sha},
        "observed": observed,
        "verifier_nameplate": dict(normalized or verifier_nameplate),
        "evidence": output_evidence,
        "residuals": [
            *reasons,
            "process_credential_isolation_unproven",
            *observation_residuals,
        ],
        "observed_at": observed_at or datetime.now(timezone.utc).isoformat(),
    }


__all__ = [
    "INDEPENDENT_VERIFIER_SCHEMA_VERSION",
    "VERDICTS",
    "observe_candidate",
    "verify_exact_candidate",
]
