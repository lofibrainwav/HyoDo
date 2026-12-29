"""Instrument Phase 0-1: posture.yaml + the Jin gauge.

Contract under test: don't measure the values, measure the evidence.
Six gauges, never summed; ordinal bands, never 0-100; coverage always;
UNOBSERVED is blank, never zero, and never punished.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hyodo.cli.dispatch import app as cli_app
from hyodo.instrument import (
    GaugeReading,
    instrument_payload,
    read_instrument,
    render_instrument,
)
from hyodo.jin import (
    ClaimRecord,
    JinThresholds,
    aggregate_jin,
    load_jin_calibration,
    record_from_mapping,
    records_from_history_rows,
    run_jin_calibration,
)
from hyodo.posture import PostureError, default_posture, load_posture, parse_posture

REPO_ROOT = Path(__file__).resolve().parent.parent
THRESHOLDS = JinThresholds()


def matched(n: int, **kwargs: object) -> list[ClaimRecord]:
    return [ClaimRecord(f"m{i}", "matched", **kwargs) for i in range(n)]  # type: ignore[arg-type]


# --- posture (Phase 0) ----------------------------------------------------


def test_example_posture_loads_with_six_axes_and_labeler() -> None:
    posture = load_posture(REPO_ROOT / "examples" / "posture.yaml")
    assert posture.threshold_version == "posture@2026-12-29.1"
    assert posture.labeler
    assert [axis.key for axis in posture.axes] == [
        "truth",
        "goodness",
        "beauty",
        "benevolence",
        "hyo",
        "eternity",
    ]
    assert posture.axis("goodness").declared_rules  # Seon rules are declared, not inferred


def test_posture_rejects_unknown_keys_and_missing_axes() -> None:
    with pytest.raises(PostureError):
        parse_posture({"version": "1", "labeler": "op", "axes": {}, "surprise": True})
    with pytest.raises(PostureError):
        parse_posture({"version": "1", "labeler": "op", "axes": {"truth": {}}})
    axes = {key: {} for key in ("truth", "goodness", "beauty", "benevolence", "hyo", "eternity")}
    axes["truth"] = {"thresholdz": {"steady_match_rate": 0.5}}  # typo must not fall back
    with pytest.raises(PostureError):
        parse_posture({"version": "1", "labeler": "op", "axes": axes})


def test_default_posture_is_labelled_not_operator_declared() -> None:
    posture = default_posture()
    assert "not operator-declared" in posture.labeler
    assert posture.threshold_version == "posture@builtin-1"


# --- Jin gauge bands / coverage / UNOBSERVED --------------------------------


def test_no_claims_reads_unobserved_with_zero_coverage() -> None:
    reading = aggregate_jin([], THRESHOLDS)
    assert reading.band == "UNOBSERVED"
    assert reading.coverage == 0.0
    assert reading.reason


def test_below_min_observed_is_unobserved_not_weak() -> None:
    reading = aggregate_jin(matched(2, stale=False), THRESHOLDS)
    assert reading.band == "UNOBSERVED"
    assert reading.coverage == 1.0


def test_strong_requires_fresh_and_corrected() -> None:
    assert aggregate_jin(matched(10, stale=False), THRESHOLDS).band == "STRONG"
    # Unknown staleness is not zero staleness: caps below STRONG.
    assert aggregate_jin(matched(10), THRESHOLDS).band == "STEADY"
    # One flag-only FAIL (no correction payload) caps below STRONG.
    records = [*matched(20, stale=False), ClaimRecord("f1", "mismatched", stale=False)]
    assert aggregate_jin(records, THRESHOLDS).band == "STEADY"
    records[-1] = ClaimRecord("f1", "mismatched", correction_present=True, stale=False)
    assert aggregate_jin(records, THRESHOLDS).band == "STRONG"


def test_weak_and_steady_bands() -> None:
    weak = [
        *matched(2, stale=False),
        ClaimRecord("f1", "mismatched"),
        ClaimRecord("f2", "mismatched"),
    ]
    assert aggregate_jin(weak, THRESHOLDS).band == "WEAK"
    steady = [
        *matched(9, stale=False),
        ClaimRecord("f1", "mismatched", correction_present=True),
    ]
    reading = aggregate_jin(steady, THRESHOLDS)
    assert reading.band == "STEADY"
    assert reading.basis["match_rate"] == 0.9
    assert reading.basis["correction_presence"] == 1.0


def test_unobserved_is_never_punished_but_coverage_shows_it() -> None:
    base = matched(5, stale=False)
    with_abstentions = [
        *base,
        ClaimRecord("u1", "unobserved", abstain_reason="advice quality; no proxy"),
        ClaimRecord("u2", "unobserved"),
    ]
    before = aggregate_jin(base, THRESHOLDS)
    after = aggregate_jin(with_abstentions, THRESHOLDS)
    assert after.band == before.band == "STRONG"
    assert after.coverage == pytest.approx(5 / 7)
    assert after.basis["abstained_with_reason"] == 1
    assert after.basis["silent_gaps"] == 1


def test_consequence_weight_defeats_trivial_claim_splitting() -> None:
    records = [*matched(20, stale=False), ClaimRecord("big", "mismatched", weight=10.0)]
    reading = aggregate_jin(records, THRESHOLDS)
    assert reading.basis["match_rate"] == pytest.approx(20 / 30, abs=1e-4)
    assert reading.band == "WEAK"


def test_record_from_mapping_correction_and_stale() -> None:
    corrected = record_from_mapping(
        {
            "claim_id": "c1",
            "verdict": "mismatched",
            "correction": {"expected": "41", "fix": "set 41", "recheck": "hyodo check"},
            "observed_at": "2026-12-29T00:00:00Z",
            "artifact_at": "2026-12-30T00:00:00Z",
        }
    )
    assert corrected.correction_present is True
    assert corrected.stale is True
    flag_only = record_from_mapping({"claim_id": "c2", "verdict": "mismatched"})
    assert flag_only.correction_present is False
    assert flag_only.stale is None
    with pytest.raises(ValueError, match="verdict"):
        record_from_mapping({"claim_id": "c3", "verdict": "probably-fine"})


def test_history_rows_adapter_is_honest_about_correction_and_stale() -> None:
    rows = [
        {
            "measured_at": "2026-12-29T00:00:00Z",
            "gates": {
                "unit": "PASS",
                "lint": "PASS",
                "types": "PASS",
                "sbom": "UNOBSERVED",
            },
        }
    ]
    records = records_from_history_rows(rows)
    reading = aggregate_jin(records, THRESHOLDS)
    assert reading.coverage == 0.75
    assert reading.basis["stale_rate"] is None  # not in history rows; not invented
    assert reading.band == "STEADY"  # perfect match, unknown staleness


def test_jin_calibration_seed_cases_all_pass() -> None:
    cases = load_jin_calibration(REPO_ROOT / "calibration" / "jin" / "cases.yaml")
    results = run_jin_calibration(cases, THRESHOLDS)
    assert results
    assert all(result.passed for result in results), results
    assert all(result.labeler for result in results)


# --- the panel: six gauges, no composite -----------------------------------


def test_panel_has_six_gauges_five_unobserved_and_no_composite() -> None:
    readings = read_instrument(default_posture(), matched(5, stale=False))
    assert [r.axis for r in readings] == [
        "truth",
        "goodness",
        "beauty",
        "benevolence",
        "hyo",
        "eternity",
    ]
    assert readings[0].reading == "STRONG"
    assert all(r.reading == "UNOBSERVED" for r in readings[1:])
    assert all(r.coverage == 0.0 and r.reason for r in readings[1:])
    payload = instrument_payload(readings)
    assert set(payload) == {"instrument", "threshold_version", "gauges", "note"}
    for gauge in payload["gauges"]:
        assert "score" not in gauge
        assert "composite" not in gauge
        assert gauge["reading"] in ("WEAK", "STEADY", "STRONG", "UNOBSERVED")
        assert "coverage" in gauge
        assert "cannot_see" in gauge
    rendered = render_instrument(readings)
    assert rendered.count("UNOBSERVED") >= 5
    assert "never summed" in rendered


def test_band_without_receipts_is_unrepresentable() -> None:
    with pytest.raises(ValueError, match="no receipts"):
        GaugeReading(
            axis="goodness",
            label="Seon",
            reading="STRONG",
            basis={},
            coverage=1.0,
            proxy="vibes",
            cannot_see=(),
            threshold_version="posture@builtin-1",
            receipts=(),
        )


def test_override_must_match_posture_threshold_version() -> None:
    posture = default_posture()
    foreign = GaugeReading(
        axis="hyo",
        label="Hyo",
        reading="STEADY",
        basis={"gates_caught": 2},
        coverage=0.5,
        proxy="burden",
        cannot_see=(),
        threshold_version="posture@someone-elses",
        receipts=("rcpt_1",),
    )
    with pytest.raises(ValueError, match="old thresholds"):
        read_instrument(posture, (), {"hyo": foreign})


# --- CLI --------------------------------------------------------------------


def test_cli_instrument_prints_six_gauges(tmp_path: Path) -> None:
    result = CliRunner().invoke(cli_app, ["instrument", "--root", str(tmp_path)])
    assert result.exit_code == 0, result.output
    for romanized in ("Jin", "Seon", "Mi", "In", "Hyo", "Yeong"):
        assert romanized in result.output
    assert result.output.count("UNOBSERVED") >= 6  # no receipts: Jin is blank too


def test_cli_instrument_json_from_history_receipts(tmp_path: Path) -> None:
    history = tmp_path / ".hyodo" / "history.jsonl"
    history.parent.mkdir()
    history.write_text(
        json.dumps(
            {
                "measured_at": "2026-12-29T00:00:00Z",
                "gates": {
                    "unit": "PASS",
                    "lint": "FAIL",
                    "types": "PASS",
                    "sbom": "PASS",
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    result = CliRunner().invoke(cli_app, ["instrument", "--root", str(tmp_path), "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    gauges = {g["axis"]: g for g in payload["gauges"]}
    assert gauges["truth"]["reading"] == "WEAK"  # 3/4 matched, below steady 0.8
    assert gauges["truth"]["coverage"] == 1.0
    assert gauges["truth"]["receipts"]
    assert gauges["eternity"]["reading"] == "UNOBSERVED"
    assert "composite" not in json.dumps(payload).replace("never summed", "")


def test_cli_instrument_rejects_bad_posture(tmp_path: Path) -> None:
    bad = tmp_path / "posture.yaml"
    bad.write_text("version: '1'\nlabeler: op\naxes: {truth: {}}\n", encoding="utf-8")
    result = CliRunner().invoke(
        cli_app, ["instrument", "--root", str(tmp_path), "--posture", str(bad)]
    )
    assert result.exit_code == 2
