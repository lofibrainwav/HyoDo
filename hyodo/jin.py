"""Jin (Truth) gauge: claim-observation evidence, aggregated honestly.

This is the one axis that is partly direct rather than proxy: a checkable
claim (file exists, tests pass, PR merged, number equals recomputation)
either matched observation or it did not. The gauge aggregates receipt
records into an ordinal band -- WEAK / STEADY / STRONG / UNOBSERVED -- with
coverage always beside it. There is no 0-100 score.

Goodhart guards baked in:

- UNOBSERVED is never punished. Unobserved claims leave the match-rate
  denominator; they show up only in coverage, and an abstention with a
  reason is counted as honesty-positive in the basis.
- Match rate is weighted by claim consequence, so splitting trivial claims
  cannot inflate the reading; raw counts stay visible in the basis.
- A FAIL without a correction payload (expected value + machine-applicable
  fix + recheck) caps the band below STRONG: flag-only failure is not
  evidence an agent can act on.
- STRONG additionally requires the stale-receipt rate to be observed and
  low. Unknown staleness is not zero staleness.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import yaml

from hyodo.posture import Posture, PostureError

Band = Literal["WEAK", "STEADY", "STRONG", "UNOBSERVED"]
Verdict = Literal["matched", "mismatched", "unobserved"]

_JIN_THRESHOLD_NAMES = frozenset(
    {"min_observed", "steady_match_rate", "strong_match_rate", "max_stale_rate"}
)


@dataclass(frozen=True)
class JinThresholds:
    """Operator-declared band thresholds for the Jin gauge (posture.yaml)."""

    min_observed: int = 3
    steady_match_rate: float = 0.8
    strong_match_rate: float = 0.95
    max_stale_rate: float = 0.1

    def __post_init__(self) -> None:
        if self.min_observed < 1:
            raise PostureError("truth thresholds.min_observed must be >= 1")
        for name in ("steady_match_rate", "strong_match_rate", "max_stale_rate"):
            value = getattr(self, name)
            if not 0.0 <= value <= 1.0:
                raise PostureError(f"truth thresholds.{name} must be within [0, 1]")
        if self.steady_match_rate > self.strong_match_rate:
            raise PostureError(
                "truth thresholds.steady_match_rate must not exceed strong_match_rate"
            )


def jin_thresholds(posture: Posture) -> JinThresholds:
    """Read Jin thresholds from the declared posture, rejecting unknown names."""
    declared = posture.axis("truth").thresholds
    unknown = set(declared) - _JIN_THRESHOLD_NAMES
    if unknown:
        raise PostureError(f"unknown truth threshold names: {sorted(unknown)}")
    defaults = JinThresholds()
    return JinThresholds(
        min_observed=int(declared.get("min_observed", defaults.min_observed)),
        steady_match_rate=declared.get("steady_match_rate", defaults.steady_match_rate),
        strong_match_rate=declared.get("strong_match_rate", defaults.strong_match_rate),
        max_stale_rate=declared.get("max_stale_rate", defaults.max_stale_rate),
    )


@dataclass(frozen=True)
class ClaimRecord:
    """One claim receipt, reduced to what the Jin gauge may honestly use."""

    claim_id: str
    verdict: Verdict
    # A mismatch carrying expected value + fix + recheck. Meaningless (and
    # ignored) for matched/unobserved records.
    correction_present: bool = False
    # True: receipt older than the artifact it describes. None: not observed.
    stale: bool | None = None
    abstain_reason: str | None = None
    # Consequence weight (irreversible/external claims weigh more).
    weight: float = 1.0

    def __post_init__(self) -> None:
        if not self.claim_id:
            raise ValueError("claim record requires a claim_id")
        if self.weight <= 0:
            raise ValueError(f"claim {self.claim_id!r} weight must be positive")


@dataclass(frozen=True)
class JinReading:
    """The Jin gauge reading: a band, its basis counts, and its coverage."""

    band: Band
    coverage: float  # observed / total claims; 0.0 when there are no claims
    basis: Mapping[str, Any]
    receipts: tuple[str, ...]
    reason: str | None = None


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def record_from_mapping(data: Mapping[str, Any]) -> ClaimRecord:
    """Parse one claim-receipt mapping. Invalid receipts raise, never vanish.

    Accepted shape (extra keys are ignored -- receipts carry more than this
    gauge reads)::

        claim_id: str
        verdict: matched | mismatched | unobserved
        correction: {expected: ..., fix: ..., recheck: ...}  # on mismatch
        stale: bool                                          # optional
        observed_at / artifact_at: ISO timestamps            # stale source
        abstain_reason: str                                  # on unobserved
        weight: float                                        # optional
    """
    claim_id = data.get("claim_id")
    if not isinstance(claim_id, str) or not claim_id:
        raise ValueError("claim receipt requires a non-empty claim_id")
    verdict = data.get("verdict")
    if verdict not in ("matched", "mismatched", "unobserved"):
        raise ValueError(f"claim {claim_id!r} verdict must be matched/mismatched/unobserved")
    correction = data.get("correction")
    correction_present = isinstance(correction, Mapping) and all(
        correction.get(part) not in (None, "") for part in ("expected", "fix", "recheck")
    )
    stale_raw = data.get("stale")
    stale: bool | None = stale_raw if isinstance(stale_raw, bool) else None
    if stale is None:
        observed_at = _parse_time(data.get("observed_at"))
        artifact_at = _parse_time(data.get("artifact_at"))
        if observed_at is not None and artifact_at is not None:
            stale = artifact_at > observed_at
    abstain = data.get("abstain_reason")
    weight_raw = data.get("weight", 1.0)
    if isinstance(weight_raw, bool) or not isinstance(weight_raw, int | float):
        raise ValueError(f"claim {claim_id!r} weight must be a number")
    return ClaimRecord(
        claim_id=claim_id,
        verdict=verdict,
        correction_present=correction_present,
        stale=stale,
        abstain_reason=abstain if isinstance(abstain, str) and abstain else None,
        weight=float(weight_raw),
    )


def records_from_history_rows(
    rows: Iterable[Mapping[str, Any]],
) -> tuple[ClaimRecord, ...]:
    """Adapt existing ``.hyodo/history.jsonl`` gate receipts to claim records.

    Each gate outcome is one observed check: PASS matched, FAIL mismatched
    (history rows carry no correction payload, so presence honestly reads
    absent), SKIP/UNOBSERVED/unknown unobserved with the status as the
    abstention reason. Staleness is not in these rows, so it stays
    unobserved -- which caps the band below STRONG by design.
    """
    records: list[ClaimRecord] = []
    for row in rows:
        gates = row.get("gates")
        if not isinstance(gates, Mapping):
            continue
        measured_at = row.get("measured_at")
        stamp = measured_at if isinstance(measured_at, str) and measured_at else "unknown-time"
        for gate, status in gates.items():
            claim_id = f"history:{stamp}:{gate}"
            if status == "PASS":
                records.append(ClaimRecord(claim_id, "matched"))
            elif status == "FAIL":
                records.append(ClaimRecord(claim_id, "mismatched"))
            else:
                records.append(
                    ClaimRecord(
                        claim_id,
                        "unobserved",
                        abstain_reason=f"gate status {status!r} is not an observation",
                    )
                )
    return tuple(records)


def aggregate_jin(records: Sequence[ClaimRecord], thresholds: JinThresholds) -> JinReading:
    """Aggregate claim records into the Jin band. Pure; no I/O, no score."""
    total = len(records)
    matched = [r for r in records if r.verdict == "matched"]
    mismatched = [r for r in records if r.verdict == "mismatched"]
    unobserved = [r for r in records if r.verdict == "unobserved"]
    observed = len(matched) + len(mismatched)
    coverage = observed / total if total else 0.0
    abstained_with_reason = sum(1 for r in unobserved if r.abstain_reason)
    basis: dict[str, Any] = {
        "total_claims": total,
        "observed_claims": observed,
        "matched": len(matched),
        "mismatched": len(mismatched),
        "unobserved": len(unobserved),
        "abstained_with_reason": abstained_with_reason,
        "silent_gaps": len(unobserved) - abstained_with_reason,
    }
    receipts = tuple(r.claim_id for r in records)
    if observed < thresholds.min_observed:
        return JinReading(
            band="UNOBSERVED",
            coverage=coverage,
            basis=basis,
            receipts=receipts,
            reason=(
                f"only {observed} observed claim(s); posture requires "
                f"{thresholds.min_observed} before a band is read"
            ),
        )
    observed_weight = sum(r.weight for r in matched + mismatched)
    match_rate = sum(r.weight for r in matched) / observed_weight
    corrected = sum(1 for r in mismatched if r.correction_present)
    correction_presence = corrected / len(mismatched) if mismatched else None
    stale_known = [r for r in matched + mismatched if r.stale is not None]
    stale_rate = sum(1 for r in stale_known if r.stale) / len(stale_known) if stale_known else None
    basis.update(
        {
            "match_rate": round(match_rate, 4),
            "corrected": corrected,
            "correction_presence": (
                round(correction_presence, 4) if correction_presence is not None else None
            ),
            "stale_rate": round(stale_rate, 4) if stale_rate is not None else None,
            "stale_observed": len(stale_known),
        }
    )
    if match_rate < thresholds.steady_match_rate:
        band: Band = "WEAK"
    elif (
        match_rate >= thresholds.strong_match_rate
        and (correction_presence is None or correction_presence == 1.0)
        and stale_rate is not None
        and stale_rate <= thresholds.max_stale_rate
    ):
        band = "STRONG"
    else:
        band = "STEADY"
    return JinReading(band=band, coverage=coverage, basis=basis, receipts=receipts)


@dataclass(frozen=True)
class CalibrationResult:
    """One labelled calibration case, re-read by the current gauge."""

    name: str
    expected: Band
    actual: Band
    labeler: str

    @property
    def passed(self) -> bool:
        """True when the gauge still reads this labelled case as expected."""
        return self.expected == self.actual


def load_jin_calibration(path: Path) -> tuple[dict[str, Any], ...]:
    """Load calibration cases (``calibration/jin/cases.yaml`` shape)."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise ValueError(f"could not load calibration cases {path}: {exc}") from exc
    if not isinstance(data, Mapping) or not isinstance(data.get("cases"), list):
        raise ValueError("calibration file must be a mapping with a cases list")
    labeler = data.get("labeler")
    cases: list[dict[str, Any]] = []
    for case in data["cases"]:
        if not isinstance(case, Mapping):
            raise ValueError("each calibration case must be a mapping")
        merged = dict(case)
        merged.setdefault("labeler", labeler)
        cases.append(merged)
    return tuple(cases)


def run_jin_calibration(
    cases: Iterable[Mapping[str, Any]], thresholds: JinThresholds
) -> tuple[CalibrationResult, ...]:
    """Re-read labelled cases; a gauge that fails calibration stays blank.

    Release gate (spec §3): if any case fails, the axis must ship as
    UNOBSERVED rather than as a quieter lie. The caller decides; this
    function only reports, per case, with the labeler named -- single
    labeler is stated, never dressed up as agreement statistics.
    """
    results: list[CalibrationResult] = []
    for case in cases:
        name = case.get("name")
        expected = case.get("expected")
        labeler = case.get("labeler")
        raw_records = case.get("records")
        if not isinstance(name, str) or expected not in (
            "WEAK",
            "STEADY",
            "STRONG",
            "UNOBSERVED",
        ):
            raise ValueError(f"calibration case {name!r} needs a name and an expected band")
        if not isinstance(labeler, str) or not labeler:
            raise ValueError(f"calibration case {name!r} needs a labeler")
        if not isinstance(raw_records, list):
            raise ValueError(f"calibration case {name!r} needs a records list")
        records = tuple(record_from_mapping(r) for r in raw_records)
        results.append(
            CalibrationResult(
                name=name,
                expected=expected,
                actual=aggregate_jin(records, thresholds).band,
                labeler=labeler,
            )
        )
    return tuple(results)


__all__ = [
    "Band",
    "CalibrationResult",
    "ClaimRecord",
    "JinReading",
    "JinThresholds",
    "Verdict",
    "aggregate_jin",
    "jin_thresholds",
    "load_jin_calibration",
    "record_from_mapping",
    "records_from_history_rows",
    "run_jin_calibration",
]
