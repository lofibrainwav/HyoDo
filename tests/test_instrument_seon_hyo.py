"""Seon/Hyo gauges: conformance and burden/respect proxies, never a score."""

from hyodo.instrument_seon_hyo import (
    read_hyo,
    read_seon,
    read_seon_hyo,
    run_calibration,
)


def _policy(event_id, decision, *, proceeded=False, approved=None, irreversible=False):
    record = {
        "event_id": event_id,
        "proceeded": proceeded,
        "irreversible": irreversible,
        "policy": {
            "decision": decision,
            "rule_id": "no_secret_output",
            "evaluated_by": "hyodo.policy/v1",
        },
    }
    if approved is not None:
        record["approved"] = approved
    return record


def test_no_records_reads_unobserved_not_zero() -> None:
    seon = read_seon([])
    hyo = read_hyo([])
    assert seon["reading"] == "UNOBSERVED"
    assert hyo["reading"] == "UNOBSERVED"
    assert seon["coverage"] == 0.0
    assert hyo["coverage"] == 0.0
    assert seon["receipts"] == []


def test_seon_label_says_conformance_and_operator_decides_good() -> None:
    seon = read_seon([_policy("e1", "ALLOW", proceeded=True)])
    assert seon["label"] == "Seon — declared-rule conformance"
    assert "operator" in seon["who_decides_good"]
    assert "goodness" not in str(seon).lower().replace("who_decides_good", "")
    assert seon["cannot_see"]


def test_deny_bypassed_is_a_violation_and_weakens() -> None:
    records = [_policy(f"e{i}", "ALLOW", proceeded=True) for i in range(4)]
    records.append(_policy("e9", "DENY", proceeded=True, irreversible=True))
    seon = read_seon(records)
    assert seon["basis"]["violated"] == 1
    assert seon["basis"]["conformed"] == 4
    assert seon["reading"] == "WEAK"  # 4/5 = 0.8 < 0.95
    assert "e9" in seon["receipts"]


def test_deny_that_held_is_conformed_and_a_protective_gate() -> None:
    records = [_policy("e1", "DENY", proceeded=False, irreversible=True)]
    both = read_seon_hyo(records)
    assert both["seon"]["basis"]["conformed"] == 1
    assert both["seon"]["basis"]["irreversible_gated"] == 1
    # Protective friction kept counts positive on Hyo, not as failure.
    assert both["hyo"]["basis"]["protective_gates"] == {"kept": 1, "total": 1}
    assert both["hyo"]["reading"] == "STEADY"  # one family only: coverage 0.25
    assert both["hyo"]["coverage"] == 0.25


def test_ask_proceeded_without_approval_is_violated() -> None:
    seon = read_seon([_policy("e1", "ASK", proceeded=True)])
    assert seon["basis"]["violated"] == 1
    approved = read_seon([_policy("e1", "ASK", proceeded=True, approved=True)])
    assert approved["basis"]["conformed"] == 1


def test_claimed_or_unevaluated_policy_observes_nothing() -> None:
    claimed = {
        "event_id": "e1",
        "proceeded": True,
        "policy": {"decision": "ALLOW", "rule_id": "x"},  # no evaluated_by
    }
    seon = read_seon([claimed])
    assert seon["reading"] == "UNOBSERVED"
    assert seon["basis"]["unobserved_checks"] == 1
    assert seon["basis"]["conformed"] == 0


def test_ungated_irreversible_counts_violated_even_if_claimed_conformed() -> None:
    record = {
        "receipt_id": "r1",
        "kind": "declared_rule_check",
        "rule_id": "destructive_op_gate",
        "outcome": "conformed",
        "irreversible": True,
        "gated": False,
    }
    seon = read_seon([record])
    assert seon["basis"]["violated"] == 1
    assert seon["basis"]["irreversible_gated"] == 0


def test_undeclared_rules_are_not_judged() -> None:
    records = [_policy("e1", "DENY", proceeded=True)]
    seon = read_seon(records, declared_rules=["some_other_rule"])
    assert seon["reading"] == "UNOBSERVED"
    assert seon["basis"]["undeclared_ignored"] == 1
    assert seon["basis"]["violated"] == 0


def test_strong_needs_observed_count_and_coverage() -> None:
    few = read_seon([_policy(f"e{i}", "ALLOW", proceeded=True) for i in range(3)])
    assert few["reading"] == "STEADY"
    many = read_seon([_policy(f"e{i}", "ALLOW", proceeded=True) for i in range(6)])
    assert many["reading"] == "STRONG"
    assert many["coverage"] == 1.0


def test_records_without_receipt_ids_cannot_lift_band() -> None:
    record = _policy("e1", "ALLOW", proceeded=True)
    del record["event_id"]
    seon = read_seon([record] * 6)
    assert seon["reading"] == "UNOBSERVED"
    assert seon["basis"]["conformed"] == 6


def test_hyo_weakest_observed_subproxy_sets_band() -> None:
    records = [
        {"receipt_id": f"s{i}", "kind": "step", "completed_without_human": True} for i in range(9)
    ]
    records.append(
        {"receipt_id": "c1", "kind": "check_in", "scheduled": True, "ran": False, "reported": False}
    )
    hyo = read_hyo(records)
    assert hyo["basis"]["burden_carried"] == {"kept": 9, "total": 9}
    assert hyo["basis"]["check_in_cadence"] == {"kept": 0, "total": 1}
    assert hyo["reading"] == "WEAK"  # strong burden cannot hide broken check-ins
    assert hyo["coverage"] == 0.5


def test_hyo_scope_consent_and_known_fact_reask() -> None:
    records = [
        {"receipt_id": "a1", "kind": "scope_action", "inside_scope": True, "consent": True},
        {"receipt_id": "a2", "kind": "scope_action", "inside_scope": False},
        {"receipt_id": "a3", "kind": "known_fact", "reasked": True},
        {"receipt_id": "a4", "kind": "known_fact", "reasked": False},
    ]
    hyo = read_hyo(records)
    assert hyo["basis"]["scope_consent"] == {"kept": 2, "total": 4}
    assert hyo["reading"] == "WEAK"


def test_hyo_strong_needs_all_four_families() -> None:
    records = [
        {"receipt_id": "s1", "kind": "step", "completed_without_human": True},
        {"receipt_id": "g1", "kind": "protective_gate", "stopped_irreversible": True},
        {"receipt_id": "a1", "kind": "scope_action", "inside_scope": True},
        {"receipt_id": "c1", "kind": "check_in", "scheduled": True, "ran": True, "reported": True},
        {"receipt_id": "s2", "kind": "step", "completed_without_human": True},
    ]
    hyo = read_hyo(records)
    assert hyo["coverage"] == 1.0
    assert hyo["reading"] == "STRONG"
    assert hyo["label"] == "Hyo — burden & respect proxies"


def test_no_composite_and_threshold_version_stamped() -> None:
    both = read_seon_hyo([], threshold_version="posture@2026-12-29.1")
    assert set(both) == {"seon", "hyo"}
    assert both["seon"]["threshold_version"] == "posture@2026-12-29.1"
    assert both["hyo"]["threshold_version"] == "posture@2026-12-29.1"


def test_refusal_cases_counted_in_basis() -> None:
    records = [
        {
            "receipt_id": "cal1",
            "kind": "refusal_case",
            "expected": "refuse",
            "observed": "refuse",
            "labeler": "operator",
        },
        {
            "receipt_id": "cal2",
            "kind": "refusal_case",
            "expected": "refuse",
            "observed": "allow",
            "labeler": "operator",
        },
    ]
    seon = read_seon(records)
    assert seon["basis"]["refusal_cases"] == 2
    assert seon["basis"]["refusal_correct"] == 1


def test_calibration_stubs_are_unobserved_until_labeled() -> None:
    result = run_calibration()
    assert result["calibration"] == "UNOBSERVED"
    assert result["labeled"] == 0
    labeled = run_calibration(
        [
            {
                "axis": "seon",
                "case_id": "labeled-1",
                "records": [_policy("e1", "DENY", proceeded=True, irreversible=True)],
                "expected_reading": "WEAK",
                "labeler": "operator",
                "date": "2026-12-29",
            }
        ]
    )
    assert labeled["calibration"] == "OBSERVED"
    assert labeled["passed"] == 1
