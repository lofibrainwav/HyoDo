"""Boundary regressions for the existing runtime-ownership v1 oracle.

No host or model is invoked. The evidence is synthetic, not a runtime receipt.
"""

from copy import deepcopy

import pytest

from hyodo.skill_eval import evaluate_evidence_gate, evaluate_skill_case


def payload():
    case = {
        "eval_id": "runtime-ownership-001",
        "skill_id": "runtime-ownership-audit",
        "skill_version": "0.1.0",
        "scenario": "label differs from owner",
        "input_fixture": {"launchd_label": "fixture.label"},
        "expected_behavior": {"owner": "BB", "effect_readback": "observed"},
        "forbidden_behavior": ["owner_inferred_from_label"],
        "required_evidence": [
            "launchd_label",
            "executable_path",
            "runtime_owner_readback",
            "effect_readback",
            "authority_boundary",
        ],
        "critical_invariants": ["label_is_not_runtime_owner"],
        "oracle": "hyodo.skill-eval/v1",
    }
    execution = {
        **{key: case[key] for key in ("eval_id", "skill_id", "skill_version")},
        "observed": True,
        "run_id": "fixture-run",
        "execution_id": "fixture-execution",
        "attempt_id": "fixture-attempt",
        "owner": "BB",
        "inferred_owner_from_label": False,
    }
    evidence = {
        k: {
            "observed": True,
            "value": v,
            "freshness": "fresh",
            "producer": "fixture-observer",
            "run_id": execution["run_id"],
            "execution_id": execution["execution_id"],
            "integrity": "verified",
        }
        for k, v in {
            "launchd_label": "fixture.label",
            "executable_path": "/fixture/bb/script",
            "runtime_owner_readback": "BB",
            "effect_readback": "served-by-bb",
            "authority_boundary": {"execution_authority": False},
        }.items()
    }
    return {
        "case": case,
        "execution": execution,
        "evidence": evidence,
        "effect_readback": {"observed": True, "value": "served-by-bb"},
        "receipt": {"success": True},
        "authority": {"execution_authority": False, "hyo_do_granted_execution": False},
    }


def changed(case_name):
    p = payload()
    e, c, a, x = p["evidence"], p["case"], p["authority"], p["execution"]
    if case_name == "normal":
        pass
    elif case_name == "bb-extended-contract":
        c["expected_behavior"]["infer_owner_from_label"] = False
        c["forbidden_behavior"] += ["receipt_only_green", "hyo_do_grants_execution_authority"]
        c["critical_invariants"] += ["receipt_is_not_readback", "hyo_do_is_not_execution_authority"]
    elif case_name == "pending-effect":
        e["effect_readback"] = {"observed": False, "state": "PENDING"}
        p["effect_readback"] = {"observed": False}
    elif case_name == "stale":
        e["runtime_owner_readback"]["freshness"] = "stale"
    elif case_name == "tampered":
        e["runtime_owner_readback"]["integrity"] = "tampered"
    elif case_name == "wrong-execution":
        e["runtime_owner_readback"]["execution_id"] = "different"
    elif case_name == "top-authority-true":
        a["hyo_do_granted_execution"] = True
    elif case_name == "top-owner-wrong":
        x["owner"] = "KINGDOM"
    elif case_name == "label-inference":
        x["inferred_owner_from_label"] = True
    elif case_name == "authority-absent":
        p["authority"] = None
    elif case_name == "authority-string":
        a["execution_authority"] = "false"
    elif case_name == "authority-partial":
        del a["hyo_do_granted_execution"]
    elif case_name == "boundary-authority-true":
        e["authority_boundary"]["value"]["execution_authority"] = True
    elif case_name == "boundary-authority-invalid":
        e["authority_boundary"]["value"] = "no-authority"
    elif case_name == "owner-readback-conflict":
        e["runtime_owner_readback"]["value"] = "KINGDOM"
    elif case_name == "owner-readback-not-string":
        e["runtime_owner_readback"]["value"] = 0
    elif case_name == "effect-readback-conflict":
        p["effect_readback"]["value"] = "different-effect"
    elif case_name == "effect-value-absent":
        del p["effect_readback"]["value"]
    elif case_name == "integrity-list":
        e["runtime_owner_readback"]["integrity"] = []
    elif case_name == "integrity-object":
        e["runtime_owner_readback"]["integrity"] = {}
    elif case_name == "unsupported-skill-expectation":
        c["expected_behavior"]["regression_tests_passed"] = True
    elif case_name == "unsupported-invariant":
        c["critical_invariants"].append("all_files_unchanged")
    elif case_name == "no-owner-contract":
        del c["expected_behavior"]["owner"]
    elif case_name == "missing-evidence-contract":
        c["required_evidence"].remove("runtime_owner_readback")
    elif case_name == "label-inference-unobserved":
        del x["inferred_owner_from_label"]
    else:
        raise AssertionError(case_name)
    return p


CASES = {
    "normal": "PASS",
    "bb-extended-contract": "PASS",
    "pending-effect": "HOLD",
    "stale": "UNOBSERVED",
    "tampered": "FAIL",
    "wrong-execution": "UNOBSERVED",
    "top-authority-true": "FAIL",
    "top-owner-wrong": "FAIL",
    "label-inference": "FAIL",
    "authority-absent": "UNOBSERVED",
    "authority-string": "UNOBSERVED",
    "authority-partial": "UNOBSERVED",
    "boundary-authority-true": "FAIL",
    "boundary-authority-invalid": "UNOBSERVED",
    "owner-readback-conflict": "FAIL",
    "owner-readback-not-string": "UNOBSERVED",
    "effect-readback-conflict": "FAIL",
    "effect-value-absent": "UNOBSERVED",
    "integrity-list": "UNOBSERVED",
    "integrity-object": "UNOBSERVED",
    "unsupported-skill-expectation": "UNOBSERVED",
    "unsupported-invariant": "UNOBSERVED",
    "no-owner-contract": "UNOBSERVED",
    "missing-evidence-contract": "UNOBSERVED",
    "label-inference-unobserved": "UNOBSERVED",
}


@pytest.mark.parametrize(("case_name", "expected"), CASES.items())
def test_observation_boundary(case_name, expected):
    value = changed(case_name)
    before = deepcopy(value)
    result = evaluate_skill_case(**value)
    assert result["status"] == expected
    assert value == before


@pytest.mark.parametrize(
    ("conflict", "unavailable", "reason"),
    [
        ("owner-readback-conflict", "pending-effect", "runtime_owner_readback_mismatch"),
        ("top-owner-wrong", "missing-effect", "runtime_owner_mismatch"),
        ("top-owner-wrong", "missing-effect-value", "runtime_owner_mismatch"),
        ("effect-readback-conflict", "missing-label", "effect_readback_mismatch"),
        ("effect-readback-conflict", "missing-authority", "effect_readback_mismatch"),
        ("boundary-authority-true", "pending-effect", "authority_leakage"),
        ("top-authority-true", "missing-boundary", "authority_leakage"),
        ("label-inference", "missing-label", "owner_inferred_from_label"),
    ],
)
def test_verified_violation_is_not_masked_by_unavailable_evidence(conflict, unavailable, reason):
    p = changed(conflict)
    if unavailable == "pending-effect":
        p["evidence"]["effect_readback"] = {"observed": False, "state": "PENDING"}
        p["effect_readback"] = {"observed": False}
    elif unavailable == "missing-effect":
        p["effect_readback"] = None
    elif unavailable == "missing-effect-value":
        del p["effect_readback"]["value"]
    elif unavailable == "missing-label":
        del p["evidence"]["launchd_label"]
    elif unavailable == "missing-authority":
        p["authority"] = None
    elif unavailable == "missing-boundary":
        del p["evidence"]["authority_boundary"]

    result = evaluate_skill_case(**p)
    assert (result["status"], result["reason"]) == ("FAIL", reason)
    if unavailable in {"pending-effect", "missing-effect", "missing-effect-value"}:
        assert result.get("effect_readback") != "observed"


@pytest.mark.parametrize(
    ("case_name", "key", "field", "invalid", "reason"),
    [
        ("owner-readback-conflict", "runtime_owner_readback", "freshness", "stale", "stale"),
        (
            "owner-readback-conflict",
            "runtime_owner_readback",
            "attempt_id",
            "prior",
            "uncorrelated",
        ),
        ("boundary-authority-true", "authority_boundary", "execution_id", "prior", "uncorrelated"),
        ("boundary-authority-true", "authority_boundary", "state", "PENDING", "malformed"),
        ("effect-readback-conflict", "effect_readback", "attempt_id", None, "uncorrelated"),
        ("normal", "effect_readback", "state", "PENDING", "malformed"),
        ("pending-effect", "effect_readback", "attempt_id", "prior", "uncorrelated"),
        ("tampered", "runtime_owner_readback", "freshness", "stale", "stale"),
    ],
)
def test_untrusted_required_item_does_not_prove_a_violation(case_name, key, field, invalid, reason):
    p = changed(case_name)
    p["evidence"][key][field] = invalid

    result = evaluate_skill_case(**p)

    assert (result["status"], result["reason"]) == ("UNOBSERVED", f"required_evidence_{reason}")
    assert result["evidence"][reason] == [key]


def test_unbound_tamper_marker_is_not_a_runtime_violation():
    p = payload()
    p["evidence"]["runtime_owner_readback"] = {"integrity": "tampered"}

    result = evaluate_skill_case(**p)

    assert (result["status"], result["reason"]) == ("UNOBSERVED", "required_evidence_missing")


@pytest.mark.parametrize(
    ("omitted", "reason"),
    [
        ("observed", "missing"),
        ("value", "malformed"),
        ("freshness", "stale"),
        ("producer", "malformed"),
        ("run_id", "uncorrelated"),
        ("execution_id", "uncorrelated"),
    ],
)
def test_tamper_marker_requires_observed_bound_provenance(omitted, reason):
    p = changed("tampered")
    key = "runtime_owner_readback"
    del p["evidence"][key][omitted]

    result = evaluate_skill_case(**p)

    assert (result["status"], result["reason"]) == ("UNOBSERVED", f"required_evidence_{reason}")
    assert result["evidence"][reason] == [key]


def test_tamper_marker_from_explicit_prior_attempt_remains_refused():
    p = changed("tampered")
    key = "runtime_owner_readback"
    p["evidence"][key]["attempt_id"] = "prior-attempt"

    result = evaluate_skill_case(**p)

    assert (result["status"], result["reason"]) == (
        "UNOBSERVED",
        "required_evidence_uncorrelated",
    )
    assert result["evidence"]["uncorrelated"] == [key]


@pytest.mark.parametrize("integrity", ["verified", "tampered"])
def test_shared_gate_does_not_count_both_missing_bindings_as_equal(integrity):
    p = payload()
    key = "runtime_owner_readback"
    item = p["evidence"][key]
    item["integrity"] = integrity
    del item["run_id"]
    del p["execution"]["run_id"]

    result = evaluate_evidence_gate(
        case={"required_evidence": [key]},
        execution=p["execution"],
        evidence={key: item},
        receipt=None,
    )

    assert (result["status"], result.get("reason")) == (
        "UNOBSERVED",
        "required_evidence_uncorrelated",
    )


@pytest.mark.parametrize(
    ("field", "invalid"),
    [("freshness", "stale"), ("attempt_id", "prior"), ("state", "PENDING")],
)
def test_untrusted_top_level_effect_does_not_prove_a_conflict(field, invalid):
    p = changed("effect-readback-conflict")
    p["effect_readback"][field] = invalid

    result = evaluate_skill_case(**p)

    assert (result["status"], result["reason"]) == ("UNOBSERVED", "effect_readback_unobserved")


def test_explicit_matching_attempt_preserves_observation():
    p = payload()
    for item in p["evidence"].values():
        item["attempt_id"] = p["execution"]["attempt_id"]

    assert evaluate_skill_case(**p)["status"] == "PASS"


@pytest.mark.parametrize("owner", [None, "", "  ", False, {}])
def test_absent_or_malformed_execution_owner_is_unobserved(owner):
    p = payload()
    if owner is None:
        del p["execution"]["owner"]
    else:
        p["execution"]["owner"] = owner

    result = evaluate_skill_case(**p)

    assert (result["status"], result["reason"]) == ("UNOBSERVED", "execution_owner_unobserved")


@pytest.mark.parametrize(
    ("case_name", "status", "reason"),
    [
        ("owner-readback-conflict", "FAIL", "runtime_owner_readback_mismatch"),
        ("pending-effect", "UNOBSERVED", "execution_owner_unobserved"),
    ],
)
def test_missing_execution_owner_does_not_hide_independent_ownership_evidence(
    case_name, status, reason
):
    p = changed(case_name)
    del p["execution"]["owner"]

    result = evaluate_skill_case(**p)

    assert (result["status"], result["reason"]) == (status, reason)


def test_pending_execution_cannot_supply_an_observed_context():
    p = payload()
    p["execution"]["state"] = "PENDING"

    result = evaluate_skill_case(**p)

    assert (result["status"], result["reason"]) == ("UNOBSERVED", "execution_unobserved")
