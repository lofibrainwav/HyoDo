"""Seon/Hyo gauges wired into the instrument panel (Mi/In/Yeong: own file).

Wiring is not evidence: with no event records both gauges read
UNOBSERVED; with records they read their bands under the posture
threshold version, on the canonical goodness/hyo axes.
"""

from __future__ import annotations

import pytest

from hyodo.instrument import instrument_payload, read_instrument
from hyodo.posture import PostureError, default_posture, parse_posture


def _policy(event_id: str, decision: str, **kwargs: object) -> dict:
    record = {
        "event_id": event_id,
        "proceeded": False,
        "irreversible": False,
        "policy": {
            "decision": decision,
            "rule_id": "no_secret_output",
            "evaluated_by": "hyodo.policy/v1",
        },
    }
    record.update(kwargs)
    return record


def _by_axis(readings):
    return {reading.axis: reading for reading in readings}


def test_wired_gauges_blank_without_records() -> None:
    readings = _by_axis(read_instrument(default_posture()))
    for axis in ("goodness", "hyo"):
        assert readings[axis].reading == "UNOBSERVED"
        assert readings[axis].coverage == 0.0
        assert readings[axis].reason
    # Mi/In/Yeong stay blank without their records too; nothing interpolated.
    for axis in ("beauty", "benevolence", "eternity"):
        assert readings[axis].reading == "UNOBSERVED"


def test_seon_and_hyo_read_from_event_records() -> None:
    events = [_policy(f"evt_{i}", "ALLOW") for i in range(5)]
    events += [
        {"receipt_id": "step_1", "kind": "step", "completed_without_human": True},
        {
            "receipt_id": "gate_1",
            "kind": "protective_gate",
            "stopped_irreversible": True,
        },
        {
            "receipt_id": "scope_1",
            "kind": "scope_action",
            "inside_scope": True,
            "consent": True,
        },
        {
            "receipt_id": "check_1",
            "kind": "check_in",
            "scheduled": True,
            "ran": True,
            "reported": True,
        },
    ]
    posture = default_posture()
    readings = _by_axis(read_instrument(posture, seon_hyo_records=events))
    seon = readings["goodness"]
    assert seon.reading == "STRONG"
    assert seon.label == "Seon Goodness — declared-rule conformance"
    assert "who_decides_good" in seon.basis
    assert seon.threshold_version == posture.threshold_version
    assert seon.receipts
    hyo = readings["hyo"]
    assert hyo.reading in ("STEADY", "STRONG")
    assert hyo.coverage == 1.0
    assert hyo.receipts


def test_seon_violation_reads_weak_not_hidden() -> None:
    events = [_policy("evt_1", "DENY", proceeded=True)]
    readings = _by_axis(read_instrument(default_posture(), seon_hyo_records=events))
    assert readings["goodness"].reading == "WEAK"


def test_payload_has_no_composite_and_six_gauges() -> None:
    payload = instrument_payload(read_instrument(default_posture()))
    assert len(payload["gauges"]) == 6
    assert "composite" not in payload
    assert "score" not in payload


def test_unknown_posture_threshold_name_rejected() -> None:
    posture = parse_posture(
        {
            "version": "t1",
            "labeler": "test",
            "axes": {
                "truth": {},
                "goodness": {"thresholds": {"bogus": 0.5}},
                "beauty": {},
                "benevolence": {},
                "hyo": {},
                "eternity": {},
            },
        }
    )
    with pytest.raises(PostureError):
        read_instrument(posture)
