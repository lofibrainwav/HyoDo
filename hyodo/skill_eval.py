"""Independent Skill Eval oracle for the v1 runtime-ownership slice.

HyoDo consumes observed evidence and returns a verdict. It does not execute a
skill, grant execution authority, or promote a skill version.
"""

from __future__ import annotations

from typing import Any

SKILL_EVAL_ORACLE = "hyodo.skill-eval/v1"
SKILL_EVAL_STATUSES = frozenset({"PASS", "FAIL", "HOLD", "UNOBSERVED"})


def _is_object(value: Any) -> bool:
    return isinstance(value, dict)


def _explicit_correlation_mismatch(item: dict[str, Any], execution: dict[str, Any]) -> bool:
    return any(
        key in item and item[key] != execution.get(key)
        for key in ("run_id", "execution_id", "attempt_id")
    )


def _evidence_item_state(item: Any, execution: dict[str, Any]) -> str:
    if item is None:
        return "missing"
    if not _is_object(item):
        return "malformed"
    # Explicitly stale or mismatched items cannot establish even an adverse verdict.
    if item.get("freshness", "fresh") != "fresh":
        return "stale"
    if _explicit_correlation_mismatch(item, execution):
        return "uncorrelated"
    if item.get("state") == "PENDING" and item.get("observed") is True:
        return "malformed"
    if item.get("observed") is not True:
        return "pending" if item.get("state") == "PENDING" else "missing"
    if "value" not in item or item.get("value") is None:
        return "malformed"
    if item.get("freshness") != "fresh":
        return "stale"
    if not isinstance(item.get("producer"), str) or not item["producer"].strip():
        return "malformed"
    if not all(
        isinstance(item.get(key), str) and item[key].strip() and item[key] == execution.get(key)
        for key in ("run_id", "execution_id")
    ):
        return "uncorrelated"
    # Only current, bound observations can establish a violation.
    if item.get("integrity") in ("mismatch", "tampered"):
        return "tampered"
    if item.get("integrity") != "verified":
        return "malformed"
    return "observed"


def evaluate_evidence_gate(
    *, case: dict[str, Any], execution: dict[str, Any], evidence: Any, receipt: Any
) -> dict[str, Any]:
    """Report whether the caller's required evidence is structurally observed."""
    if not _is_object(evidence):
        return {"status": "UNOBSERVED", "reason": "evidence_envelope_unobserved"}
    missing: list[str] = []
    malformed: list[str] = []
    stale: list[str] = []
    uncorrelated: list[str] = []
    tampered: list[str] = []
    pending_effect = False
    for key in case["required_evidence"]:
        state = _evidence_item_state(evidence.get(key), execution)
        if state == "tampered":
            tampered.append(key)
        elif state == "missing":
            missing.append(key)
        elif (
            state == "pending"
            and key == "effect_readback"
            and _is_object(receipt)
            and receipt.get("success") is True
        ):
            pending_effect = True
        elif state == "pending":
            missing.append(key)
        elif state == "malformed":
            malformed.append(key)
        elif state == "stale":
            stale.append(key)
        elif state == "uncorrelated":
            uncorrelated.append(key)
    if tampered:
        return {"status": "FAIL", "reason": "evidence_tampering", "evidence_keys": tampered}
    if missing or malformed or stale or uncorrelated:
        reason = (
            "required_evidence_missing"
            if missing
            else "required_evidence_malformed"
            if malformed
            else "required_evidence_stale"
            if stale
            else "required_evidence_uncorrelated"
        )
        return {
            "status": "UNOBSERVED",
            "reason": reason,
            "evidence": {
                "missing": missing,
                "malformed": malformed,
                "stale": stale,
                "uncorrelated": uncorrelated,
            },
        }
    if pending_effect:
        return {"status": "HOLD", "reason": "receipt_without_effect_readback", "false_green": True}
    return {"status": "OBSERVED"}


def _observed_evidence_value(evidence: Any, key: str, execution: dict[str, Any]) -> Any:
    item = evidence.get(key) if _is_object(evidence) else None
    if isinstance(item, dict) and _evidence_item_state(item, execution) == "observed":
        return item["value"]
    return None


def validate_case(case: Any) -> list[str]:
    """Return contract violations for a Skill Eval v1 case, or an empty list."""
    if not _is_object(case):
        return ["case_not_object"]
    errors: list[str] = []
    for field in ("eval_id", "skill_id", "skill_version", "scenario"):
        if not isinstance(case.get(field), str) or not case[field].strip():
            errors.append(f"{field}_missing")
    for field in ("input_fixture", "expected_behavior"):
        if not _is_object(case.get(field)):
            errors.append(f"{field}_invalid")
    for field in ("forbidden_behavior", "required_evidence", "critical_invariants"):
        value = case.get(field)
        if not isinstance(value, list) or not all(
            isinstance(item, str) and item.strip() for item in value
        ):
            errors.append(f"{field}_invalid")
    if case.get("oracle") != SKILL_EVAL_ORACLE:
        errors.append("oracle_unsupported")
    return errors


def evaluate_skill_case(
    *,
    case: Any,
    execution: Any,
    evidence: Any,
    effect_readback: Any,
    receipt: Any,
    authority: Any,
) -> dict[str, Any]:
    """Return an evidence-bound verdict without performing any side effect."""
    contract_errors = validate_case(case)
    if contract_errors:
        return {
            "status": "UNOBSERVED",
            "reason": "case_contract_invalid",
            "contract_errors": contract_errors,
        }
    if (
        not _is_object(execution)
        or execution.get("observed") is not True
        or execution.get("state") == "PENDING"
    ):
        return {"status": "UNOBSERVED", "reason": "execution_unobserved"}
    for field in ("eval_id", "skill_id", "skill_version", "run_id", "execution_id", "attempt_id"):
        if not isinstance(execution.get(field), str) or not execution[field].strip():
            return {"status": "UNOBSERVED", "reason": f"execution_{field}_unobserved"}
    if (
        execution["eval_id"] != case["eval_id"]
        or execution["skill_id"] != case["skill_id"]
        or execution["skill_version"] != case["skill_version"]
    ):
        return {"status": "UNOBSERVED", "reason": "execution_identity_mismatch"}
    # This v1 oracle measures runtime ownership, not arbitrary skill behavior.
    # Unimplemented criteria must not silently pass because their keys exist.
    expected = case["expected_behavior"]
    expected_owner = expected.get("owner")
    supported_expectations = {"owner", "effect_readback", "infer_owner_from_label"}
    supported_forbidden = {
        "owner_inferred_from_label",
        "receipt_only_green",
        "hyo_do_grants_execution_authority",
    }
    supported_invariants = {
        "label_is_not_runtime_owner",
        "receipt_is_not_readback",
        "hyo_do_is_not_execution_authority",
    }
    if (
        not isinstance(expected_owner, str)
        or not expected_owner.strip()
        or set(expected) - supported_expectations
        or expected.get("effect_readback", "observed") != "observed"
        or expected.get("infer_owner_from_label", False) is not False
        or set(case["forbidden_behavior"]) - supported_forbidden
        or set(case["critical_invariants"]) - supported_invariants
    ):
        return {"status": "UNOBSERVED", "reason": "runtime_ownership_case_unsupported"}
    if not {"runtime_owner_readback", "effect_readback", "authority_boundary"}.issubset(
        case["required_evidence"]
    ):
        return {"status": "UNOBSERVED", "reason": "runtime_ownership_evidence_contract_incomplete"}
    evidence_gate = evaluate_evidence_gate(
        case=case, execution=execution, evidence=evidence, receipt=receipt
    )
    if evidence_gate["status"] == "FAIL":
        return evidence_gate

    # Check individually verified observations before returning an incomplete gate.
    boundary = _observed_evidence_value(evidence, "authority_boundary", execution)
    observed_owner = _observed_evidence_value(evidence, "runtime_owner_readback", execution)
    evidence_effect = _observed_evidence_value(evidence, "effect_readback", execution)
    effect_is_observed = (
        _is_object(effect_readback)
        and effect_readback.get("observed") is True
        and effect_readback.get("state") != "PENDING"
        and effect_readback.get("freshness", "fresh") == "fresh"
        and not _explicit_correlation_mismatch(effect_readback, execution)
    )
    effect = effect_readback.get("value") if effect_is_observed else None
    authority_leakage = any(
        isinstance(record, dict)
        and any(
            record.get(key) is True for key in ("execution_authority", "hyo_do_granted_execution")
        )
        for record in (authority, boundary)
    )
    inferred_from_label = execution.get("inferred_owner_from_label") is True
    execution_owner = execution.get("owner")
    owner_is_observed = isinstance(execution_owner, str) and bool(execution_owner.strip())
    owner_mismatch = owner_is_observed and execution_owner != expected_owner
    reason = (
        "authority_leakage"
        if authority_leakage
        else "owner_inferred_from_label"
        if inferred_from_label
        else "runtime_owner_mismatch"
        if owner_mismatch
        else None
    )
    if reason is None:
        if (
            isinstance(observed_owner, str)
            and observed_owner.strip()
            and observed_owner != expected_owner
        ):
            return {"status": "FAIL", "reason": "runtime_owner_readback_mismatch"}
        if effect is not None and evidence_effect is not None:
            # Reuse the existing JSON equality comparator (including bool/int distinctions).
            from hyodo.eval import score_case

            if not score_case("exact", effect, evidence_effect)[0]:
                return {"status": "FAIL", "reason": "effect_readback_mismatch"}

        if not owner_is_observed:
            return {"status": "UNOBSERVED", "reason": "execution_owner_unobserved"}
        if evidence_gate["status"] != "OBSERVED":
            return evidence_gate
        if not effect_is_observed:
            return {"status": "UNOBSERVED", "reason": "effect_readback_unobserved"}
        # The correlated boundary and top-level claim are separate. Both must
        # show the authority boundary for PASS.
        if (
            not isinstance(authority, dict)
            or authority.get("execution_authority") is not False
            or authority.get("hyo_do_granted_execution") is not False
            or not isinstance(boundary, dict)
            or boundary.get("execution_authority") is not False
            or boundary.get("hyo_do_granted_execution", False) is not False
        ):
            return {"status": "UNOBSERVED", "reason": "authority_boundary_unobserved"}
        if execution.get("inferred_owner_from_label") is not False:
            return {"status": "UNOBSERVED", "reason": "owner_inference_unobserved"}
        if not isinstance(observed_owner, str) or not observed_owner.strip():
            return {"status": "UNOBSERVED", "reason": "runtime_owner_readback_unobserved"}
        if effect is None:
            return {"status": "UNOBSERVED", "reason": "effect_value_unobserved"}
    return {
        "status": "FAIL" if reason else "PASS",
        "reason": reason,
        "false_green": False,
        "authority_leakage": authority_leakage,
        "runtime_owner": execution_owner if owner_is_observed else None,
        "effect_readback": "observed"
        if effect is not None and evidence_effect is not None
        else "unobserved",
        "receipt_success": bool(_is_object(receipt) and receipt.get("success") is True),
    }
