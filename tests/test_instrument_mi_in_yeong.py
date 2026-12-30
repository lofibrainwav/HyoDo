"""Mi/In/Yeong gauges: spec+verdicts, friction, continuity.

Contract under test: the last three axes leave UNOBSERVED only with
records, receipts, and passing calibration. Mi's two sub-proxies are
shown separately and never merged; In reads stronger as friction drops;
Yeong reads continuity evidence, never eternity. No composite anywhere.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hyodo.cli.dispatch import app as cli_app
from hyodo.instrument import instrument_payload, read_instrument
from hyodo.instrument_mi_in_yeong import (
    load_calibration,
    read_in,
    read_mi,
    read_mi_in_yeong,
    read_yeong,
    run_calibration,
)
from hyodo.posture import PostureError, default_posture, parse_posture

REPO_ROOT = Path(__file__).resolve().parent.parent


def _spec(receipt_id: str, outcome: str = "pass") -> dict:
    return {"receipt_id": receipt_id, "kind": "spec_conformance", "outcome": outcome}


def _verdict(receipt_id: str, verdict: str = "accept", **kwargs: object) -> dict:
    record = {
        "receipt_id": receipt_id,
        "kind": "human_verdict",
        "verdict": verdict,
        "labeler": "operator",
    }
    record.update(kwargs)
    return record


def _by_axis(readings):
    return {reading.axis: reading for reading in readings}


# --- Mi --------------------------------------------------------------------


def test_mi_blank_without_records() -> None:
    reading = read_mi([])
    assert reading["reading"] == "UNOBSERVED"
    assert reading["coverage"] == 0.0
    assert reading["basis"]["spec_conformance"]["total"] == 0
    assert reading["basis"]["human_verdicts"]["total"] == 0


def test_mi_sub_proxies_shown_separately_never_merged() -> None:
    records = [_spec(f"s{i}") for i in range(3)] + [_verdict(f"v{i}") for i in range(2)]
    reading = read_mi(records)
    assert reading["reading"] == "STRONG"
    assert reading["coverage"] == 1.0
    assert reading["basis"]["spec_conformance"] == {
        "passed": 3,
        "failed": 0,
        "unobserved": 0,
        "total": 3,
    }
    verdicts = reading["basis"]["human_verdicts"]
    assert verdicts["accepted"] == 2
    assert verdicts["rejected"] == 0
    assert verdicts["labelers"] == ["operator"]
    assert "score" not in reading
    assert "composite" not in reading


def test_mi_spec_perfect_but_rejected_reads_weak() -> None:
    records = [
        _spec("s1"),
        _spec("s2"),
        _verdict("v1", "reject", reason_tags=["overflow"]),
        _verdict("v2", "reject"),
    ]
    reading = read_mi(records)
    # Weakest observed sub-proxy sets the band; spec passes cannot hide
    # the operator's rejects, and the reason tags stay visible.
    assert reading["reading"] == "WEAK"
    assert reading["basis"]["human_verdicts"]["reason_tags"] == {"overflow": 1}


def test_mi_unlabeled_verdicts_are_not_evidence() -> None:
    records = [
        {"receipt_id": "v1", "kind": "human_verdict", "verdict": "accept"},
        {"receipt_id": "v2", "kind": "human_verdict", "verdict": "accept", "labeler": " "},
    ]
    reading = read_mi(records)
    assert reading["reading"] == "UNOBSERVED"
    assert reading["basis"]["human_verdicts"]["total"] == 0
    assert reading["basis"]["human_verdicts"]["unlabeled_ignored"] == 2
    assert reading["receipts"] == []


def test_mi_single_sub_proxy_caps_below_strong() -> None:
    reading = read_mi([_spec(f"s{i}") for i in range(6)])
    assert reading["reading"] == "STEADY"
    assert reading["coverage"] == 0.5


def test_mi_records_without_receipts_stay_unobserved() -> None:
    records = [{"kind": "spec_conformance", "outcome": "pass"} for _ in range(6)]
    assert read_mi(records)["reading"] == "UNOBSERVED"


# --- In --------------------------------------------------------------------


def _task(receipt_id: str, decisions: int) -> dict:
    return {
        "receipt_id": receipt_id,
        "kind": "task_friction",
        "decisions_demanded": decisions,
    }


def test_in_blank_without_records() -> None:
    reading = read_in([])
    assert reading["reading"] == "UNOBSERVED"
    assert reading["coverage"] == 0.0
    assert reading["basis"]["decisions_per_task"] is None


def test_in_low_friction_reads_strong() -> None:
    records = [
        _task("t1", 1),
        _task("t2", 0),
        {"receipt_id": "r1", "kind": "re_ask_check", "reasked_decided": False},
        {"receipt_id": "r2", "kind": "re_ask_check", "reasked_decided": False},
        {"receipt_id": "d1", "kind": "report_delivery", "stacked": False},
    ]
    reading = read_in(records)
    assert reading["reading"] == "STRONG"
    assert reading["coverage"] == 1.0
    assert reading["basis"]["decisions_demanded"] == 1
    assert reading["basis"]["decisions_per_task"] == 0.5


def test_in_decision_heavy_reads_weak() -> None:
    records = [
        _task("t1", 4),
        _task("t2", 3),
        {"receipt_id": "r1", "kind": "re_ask"},
        {"receipt_id": "d1", "kind": "stacked_report"},
    ]
    reading = read_in(records)
    assert reading["reading"] == "WEAK"
    assert reading["basis"]["decisions_per_task"] == 3.5
    assert reading["basis"]["re_asks_of_decided"] == 1
    assert reading["basis"]["stacked_reports"] == 1


def test_in_average_decisions_caps_strong() -> None:
    # Kept-rate is healthy (4 of 5 tasks within budget) but the average
    # decision load is above the strong ceiling: STEADY, not STRONG.
    records = [_task(f"t{i}", 1) for i in range(4)] + [_task("t9", 6)]
    records += [
        {"receipt_id": "r1", "kind": "re_ask_check", "reasked_decided": False},
        {"receipt_id": "d1", "kind": "report_delivery", "stacked": False},
    ]
    reading = read_in(records)
    assert reading["basis"]["decisions_per_task"] == 2.0
    assert reading["reading"] == "STEADY"


def test_in_rejects_malformed_decision_counts() -> None:
    records = [
        {"receipt_id": "t1", "kind": "task_friction", "decisions_demanded": -1},
        {"receipt_id": "t2", "kind": "task_friction", "decisions_demanded": True},
        {"receipt_id": "t3", "kind": "task_friction", "decisions_demanded": "many"},
    ]
    reading = read_in(records)
    assert reading["reading"] == "UNOBSERVED"
    assert reading["basis"]["tasks"] == 0
    assert reading["basis"]["ignored_records"] == 3


# --- Yeong -----------------------------------------------------------------


def test_yeong_blank_without_records() -> None:
    reading = read_yeong([])
    assert reading["reading"] == "UNOBSERVED"
    assert reading["coverage"] == 0.0


def test_yeong_continuity_reads_strong() -> None:
    records = [
        {"receipt_id": "l1", "kind": "ledger_check", "outcome": "intact"},
        {"receipt_id": "l2", "kind": "ledger_check", "outcome": "intact"},
        {
            "receipt_id": "d1",
            "kind": "decision_retrieval",
            "retrievable": True,
            "rationale_present": True,
        },
        {"receipt_id": "s1", "kind": "still_true_check", "outcome": "pass"},
        {"receipt_id": "s2", "kind": "still_true_check", "outcome": "pass"},
    ]
    reading = read_yeong(records)
    assert reading["reading"] == "STRONG"
    assert reading["coverage"] == 1.0
    assert reading["basis"]["hash_breaks"] == 0


def test_yeong_hash_break_and_lost_rationale_read_weak() -> None:
    records = [
        {"receipt_id": "l1", "kind": "hash_break"},
        {"receipt_id": "l2", "kind": "ledger_check", "outcome": "intact"},
        {
            "receipt_id": "d1",
            "kind": "decision_retrieval",
            "retrievable": True,
            "rationale_present": False,
        },
        {"receipt_id": "s1", "kind": "still_true_check", "outcome": "pass"},
    ]
    reading = read_yeong(records)
    assert reading["reading"] == "WEAK"
    assert reading["basis"]["hash_breaks"] == 1
    assert reading["basis"]["decisions_retrievable_with_rationale"] == 0


def test_yeong_unobserved_checks_do_not_count_as_passes() -> None:
    records = [
        {"receipt_id": "l1", "kind": "ledger_check", "outcome": "unobserved"},
        {"receipt_id": "s1", "kind": "still_true_check", "outcome": "unobserved"},
    ]
    reading = read_yeong(records)
    assert reading["reading"] == "UNOBSERVED"
    assert reading["basis"]["ledger_unobserved"] == 1
    assert reading["basis"]["still_true_unobserved"] == 1


# --- Calibration -----------------------------------------------------------


@pytest.mark.parametrize("axis", ["mi", "in", "yeong"])
def test_calibration_seed_cases_all_pass(axis: str) -> None:
    cases = load_calibration(REPO_ROOT / "calibration" / axis / "cases.yaml")
    summary = run_calibration(cases, axis=axis)
    assert summary["calibration"] == "OBSERVED"
    assert summary["failed"] == 0
    assert summary["labeled"] == summary["passed"] >= 3


def test_builtin_calibration_passes_for_all_axes() -> None:
    summary = run_calibration()
    assert summary["calibration"] == "OBSERVED"
    assert summary["passed"] == summary["labeled"] == 9


def test_axis_without_calibration_stays_unobserved() -> None:
    records = [_spec(f"s{i}") for i in range(3)] + [_verdict(f"v{i}") for i in range(2)]
    reading = read_mi(records, calibration_cases=())
    assert reading["reading"] == "UNOBSERVED"
    assert reading["basis"]["calibration"]["result"] == "UNOBSERVED"
    assert "calibration" in reading["reason"]


def test_axis_with_failing_calibration_stays_unobserved() -> None:
    wrong = [
        {
            "axis": "in",
            "name": "labelled-wrong-on-purpose",
            "expected": "STRONG",
            "labeler": "operator",
            "records": [_task("t1", 9)],
        }
    ]
    reading = read_in([_task("t1", 0)], calibration_cases=wrong)
    assert reading["reading"] == "UNOBSERVED"
    assert reading["basis"]["calibration"]["failed"] == 1


def test_unlabeled_calibration_never_passes() -> None:
    cases = [{"axis": "yeong", "name": "x", "expected": "STRONG", "records": []}]
    summary = run_calibration(cases, axis="yeong")
    assert summary["calibration"] == "UNOBSERVED"
    assert summary["labeled"] == 0


def test_read_mi_in_yeong_has_no_composite() -> None:
    panel = read_mi_in_yeong([])
    assert set(panel) == {"mi", "in", "yeong"}
    assert all(reading["reading"] == "UNOBSERVED" for reading in panel.values())


# --- Panel wiring ----------------------------------------------------------


def _events() -> list[dict]:
    return [
        _spec("s1"),
        _spec("s2"),
        _spec("s3"),
        _verdict("v1"),
        _verdict("v2"),
        _task("t1", 1),
        _task("t2", 0),
        {"receipt_id": "r1", "kind": "re_ask_check", "reasked_decided": False},
        {"receipt_id": "r2", "kind": "re_ask_check", "reasked_decided": False},
        {"receipt_id": "d1", "kind": "report_delivery", "stacked": False},
        {"receipt_id": "l1", "kind": "ledger_check", "outcome": "intact"},
        {"receipt_id": "l2", "kind": "ledger_check", "outcome": "intact"},
        {
            "receipt_id": "g1",
            "kind": "decision_retrieval",
            "retrievable": True,
            "rationale_present": True,
        },
        {"receipt_id": "c1", "kind": "still_true_check", "outcome": "pass"},
        {"receipt_id": "c2", "kind": "still_true_check", "outcome": "pass"},
    ]


def test_panel_wires_mi_in_yeong_from_records() -> None:
    posture = default_posture()
    readings = _by_axis(read_instrument(posture, mi_in_yeong_records=_events()))
    for axis in ("beauty", "benevolence", "eternity"):
        assert readings[axis].reading == "STRONG"
        assert readings[axis].coverage == 1.0
        assert readings[axis].receipts
        assert readings[axis].threshold_version == posture.threshold_version
        assert readings[axis].basis["calibration"]["result"] == "OBSERVED"
        # One shared events file: other axes' records are not ignored noise.
        assert readings[axis].basis["ignored_records"] == 0
    assert readings["beauty"].label.startswith("Mi Beauty")
    assert readings["benevolence"].label.startswith("In Humanity")
    assert readings["eternity"].label.startswith("Yeong Eternity")


def test_panel_blank_without_mi_in_yeong_records() -> None:
    readings = _by_axis(read_instrument(default_posture()))
    for axis in ("beauty", "benevolence", "eternity"):
        assert readings[axis].reading == "UNOBSERVED"
        assert readings[axis].coverage == 0.0
        assert readings[axis].reason


def test_panel_payload_still_has_no_composite() -> None:
    payload = instrument_payload(read_instrument(default_posture(), mi_in_yeong_records=_events()))
    assert len(payload["gauges"]) == 6
    assert "composite" not in payload
    assert "score" not in payload


@pytest.mark.parametrize("axis", ["beauty", "benevolence", "eternity"])
def test_unknown_posture_threshold_name_rejected(axis: str) -> None:
    axes = {
        key: ({"thresholds": {"bogus": 0.5}} if key == axis else {})
        for key in ("truth", "goodness", "beauty", "benevolence", "hyo", "eternity")
    }
    posture = parse_posture({"version": "t1", "labeler": "test", "axes": axes})
    with pytest.raises(PostureError):
        read_instrument(posture)


def test_posture_thresholds_move_the_band() -> None:
    axes = {
        key: (
            {"thresholds": {"weak_below": 0.99, "strong_at_least": 1.0}} if key == "beauty" else {}
        )
        for key in ("truth", "goodness", "beauty", "benevolence", "hyo", "eternity")
    }
    posture = parse_posture({"version": "t1", "labeler": "test", "axes": axes})
    records = [_spec(f"s{i}") for i in range(4)] + [_spec("s9", "fail")]
    records += [_verdict(f"v{i}") for i in range(4)]
    readings = _by_axis(read_instrument(posture, mi_in_yeong_records=records))
    # Spec rate 0.8 is STEADY under defaults, WEAK under this posture.
    assert readings["beauty"].reading == "WEAK"


def test_cli_events_feed_mi_in_yeong_gauges(tmp_path: Path) -> None:
    events = tmp_path / "events.jsonl"
    events.write_text(
        "\n".join(json.dumps(record) for record in _events()) + "\n",
        encoding="utf-8",
    )
    result = CliRunner().invoke(
        cli_app,
        ["instrument", "--root", str(tmp_path), "--events", str(events), "--json"],
    )
    assert result.exit_code == 0, result.output
    gauges = {g["axis"]: g for g in json.loads(result.output)["gauges"]}
    for axis in ("beauty", "benevolence", "eternity"):
        assert gauges[axis]["reading"] == "STRONG"
        assert gauges[axis]["receipts"]
