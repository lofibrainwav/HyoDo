"""The instrument panel: six gauges side by side, never summed.

Like a car dashboard -- fuel, temperature, speed: different units, read
together, never added into one number. There is no composite score and no
radar chart, enforced here in the data model rather than by convention:
:class:`GaugeReading` has no score field, and the payload has no aggregate
key to fill in later.

Three gauges are live: Jin (:mod:`hyodo.jin`), Seon and Hyo
(:mod:`hyodo.instrument_seon_hyo`, wired in here). The other three read
UNOBSERVED -- honestly blank, not zero, not interpolated. That blank is the
honesty proof, not a gap to hide: an axis leaves UNOBSERVED only when a
calibrated proxy exists for it. A live gauge with no records also reads
UNOBSERVED; wiring is not evidence.

Interface for later axes (In/Yeong/Mi): produce a :class:`GaugeReading`
for your axis and pass it via ``readings_override`` to
:func:`read_instrument`. Do not sum, average, or rank readings against each
other inside this module; weakest-axis/support narration belongs to the
display layer and must cite receipts.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from hyodo.instrument_seon_hyo import HyoThresholds, SeonThresholds, read_hyo, read_seon
from hyodo.jin import Band, ClaimRecord, aggregate_jin, jin_thresholds
from hyodo.posture import Posture, PostureError
from hyodo.virtues import VIRTUE_CONTRACT

# Display labels name the proxy, never the virtue itself: the instrument
# cannot know goodness, beauty, or eternity, and the label must not pretend
# otherwise on the reading itself.
AXIS_LABELS: Mapping[str, str] = {
    "truth": "Jin Truth — claim-observation match",
    "goodness": "Seon Goodness — declared-rule conformance",
    "beauty": "Mi Beauty — declared-spec conformance + human verdicts",
    "benevolence": "In Humanity — cognitive-friction proxies",
    "hyo": "Hyo Care — burden & respect proxies",
    "eternity": "Yeong Eternity — continuity evidence",
}

JIN_PROXY = "claim-observation match rate, correction presence, stale rate"
SEON_PROXY = "declared-rule conformance over observed gate/policy checks"
HYO_PROXY = "burden carried, protective gates, scope/consent, check-in cadence"
NO_PROXY_YET = "none yet (no calibrated proxy; axis stays blank)"


@dataclass(frozen=True)
class GaugeReading:
    """One gauge: an ordinal band with basis, coverage, and receipts.

    A reading without receipts is UNOBSERVED by construction -- enforced in
    ``__post_init__`` so no caller can fabricate a band from thin air.
    """

    axis: str
    label: str
    reading: Band
    basis: Mapping[str, Any]
    coverage: float
    proxy: str
    cannot_see: tuple[str, ...]
    threshold_version: str
    receipts: tuple[str, ...] = ()
    reason: str | None = None

    def __post_init__(self) -> None:
        if self.axis not in AXIS_LABELS:
            raise ValueError(f"unknown gauge axis: {self.axis!r}")
        if not 0.0 <= self.coverage <= 1.0:
            raise ValueError(f"coverage must be within [0, 1], got {self.coverage}")
        if self.reading != "UNOBSERVED" and not self.receipts:
            raise ValueError(
                f"{self.axis} reading {self.reading} has no receipts; "
                "a reading without receipts is UNOBSERVED by construction"
            )

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready gauge reading; no composite field, by construction."""
        return {
            "axis": self.axis,
            "label": self.label,
            "reading": self.reading,
            "basis": dict(self.basis),
            "coverage": round(self.coverage, 4),
            "proxy": self.proxy,
            "cannot_see": list(self.cannot_see),
            "threshold_version": self.threshold_version,
            "receipts": list(self.receipts),
            "reason": self.reason,
        }


def _unobserved(posture: Posture, axis: str, reason: str) -> GaugeReading:
    return GaugeReading(
        axis=axis,
        label=AXIS_LABELS[axis],
        reading="UNOBSERVED",
        basis={},
        coverage=0.0,
        proxy=NO_PROXY_YET,
        cannot_see=posture.axis(axis).cannot_see,
        threshold_version=posture.threshold_version,
        receipts=(),
        reason=reason,
    )


_SEON_THRESHOLD_NAMES = frozenset(
    {"weak_below", "strong_at_least", "min_observed_for_strong", "min_coverage_for_strong"}
)
_HYO_THRESHOLD_NAMES = frozenset({"weak_below", "strong_at_least", "min_observed_for_strong"})


def _seon_thresholds(posture: Posture) -> SeonThresholds:
    """Seon band edges from the posture goodness axis, rejecting unknowns."""
    declared = posture.axis("goodness").thresholds
    unknown = set(declared) - _SEON_THRESHOLD_NAMES
    if unknown:
        raise PostureError(f"unknown goodness threshold names: {sorted(unknown)}")
    defaults = SeonThresholds()
    return SeonThresholds(
        weak_below=declared.get("weak_below", defaults.weak_below),
        strong_at_least=declared.get("strong_at_least", defaults.strong_at_least),
        min_observed_for_strong=int(
            declared.get("min_observed_for_strong", defaults.min_observed_for_strong)
        ),
        min_coverage_for_strong=declared.get(
            "min_coverage_for_strong", defaults.min_coverage_for_strong
        ),
    )


def _hyo_thresholds(posture: Posture) -> HyoThresholds:
    """Hyo band edges from the posture hyo axis, rejecting unknowns."""
    declared = posture.axis("hyo").thresholds
    unknown = set(declared) - _HYO_THRESHOLD_NAMES
    if unknown:
        raise PostureError(f"unknown hyo threshold names: {sorted(unknown)}")
    defaults = HyoThresholds()
    return HyoThresholds(
        weak_below=declared.get("weak_below", defaults.weak_below),
        strong_at_least=declared.get("strong_at_least", defaults.strong_at_least),
        min_observed_for_strong=int(
            declared.get("min_observed_for_strong", defaults.min_observed_for_strong)
        ),
    )


def _from_seon_hyo(
    posture: Posture, axis: str, raw: Mapping[str, Any], proxy: str
) -> GaugeReading:
    """Adapt a Seon/Hyo aggregator dict onto the canonical panel axis.

    The aggregators key themselves ``seon``/``hyo``; the panel keys are
    ``goodness``/``hyo``. The label, cannot-see list, and threshold version
    come from the posture, so the reading states whose norm it was read
    under. ``who_decides_good`` rides in the basis when present.
    """
    basis = dict(raw["basis"])
    if "who_decides_good" in raw:
        basis["who_decides_good"] = raw["who_decides_good"]
    band = raw["reading"]
    return GaugeReading(
        axis=axis,
        label=AXIS_LABELS[axis],
        reading=band,
        basis=basis,
        coverage=float(raw["coverage"]),
        proxy=proxy,
        cannot_see=posture.axis(axis).cannot_see,
        threshold_version=posture.threshold_version,
        receipts=tuple(raw["receipts"]),
        reason=(
            "no observed records for this gauge yet; blank is the honest reading"
            if band == "UNOBSERVED"
            else None
        ),
    )


def read_instrument(
    posture: Posture,
    jin_records: Sequence[ClaimRecord] = (),
    readings_override: Mapping[str, GaugeReading] | None = None,
    seon_hyo_records: Iterable[Mapping[str, Any]] = (),
) -> tuple[GaugeReading, ...]:
    """Read all six gauges under the declared posture, in canonical order.

    Jin is aggregated from ``jin_records``; Seon (goodness) and Hyo from
    ``seon_hyo_records`` (gate/policy/step/check-in event dicts, see
    :mod:`hyodo.instrument_seon_hyo`). With no records those gauges read
    UNOBSERVED -- wired, but blank until evidence exists. Remaining axes
    read UNOBSERVED unless a later-phase aggregator supplies its reading
    through ``readings_override`` (keyed by canonical axis key, threshold
    version must match this posture -- stale-threshold readings are not
    silently re-read). Overrides win over the built-in aggregators.

    Posture ``declared_rules`` are prose norms, not rule ids, so they are
    not used to filter records; who decides good is stated on the Seon
    reading instead. Band edges may be declared per axis in posture
    ``thresholds``.
    """
    overrides = dict(readings_override or {})
    unknown = set(overrides) - set(AXIS_LABELS)
    if unknown:
        raise ValueError(f"readings_override has unknown axes: {sorted(unknown)}")
    for axis, reading in overrides.items():
        if reading.axis != axis:
            raise ValueError(f"readings_override[{axis!r}] carries axis {reading.axis!r}")
        if reading.threshold_version != posture.threshold_version:
            raise ValueError(
                f"{axis} reading was taken under {reading.threshold_version}, "
                f"not {posture.threshold_version}; old readings keep old thresholds"
            )
    jin = aggregate_jin(jin_records, jin_thresholds(posture))
    events = list(seon_hyo_records)
    seon = _from_seon_hyo(
        posture,
        "goodness",
        read_seon(
            events,
            thresholds=_seon_thresholds(posture),
            threshold_version=posture.threshold_version,
        ),
        SEON_PROXY,
    )
    hyo = _from_seon_hyo(
        posture,
        "hyo",
        read_hyo(
            events,
            thresholds=_hyo_thresholds(posture),
            threshold_version=posture.threshold_version,
        ),
        HYO_PROXY,
    )
    wired = {"goodness": seon, "hyo": hyo}
    readings: list[GaugeReading] = []
    for virtue in VIRTUE_CONTRACT:
        axis = virtue.key
        if axis in overrides:
            readings.append(overrides[axis])
        elif axis in wired:
            readings.append(wired[axis])
        elif axis == "truth":
            readings.append(
                GaugeReading(
                    axis=axis,
                    label=AXIS_LABELS[axis],
                    reading=jin.band,
                    basis=jin.basis,
                    coverage=jin.coverage,
                    proxy=JIN_PROXY,
                    cannot_see=posture.axis(axis).cannot_see,
                    threshold_version=posture.threshold_version,
                    receipts=jin.receipts,
                    reason=jin.reason,
                )
            )
        else:
            readings.append(
                _unobserved(
                    posture,
                    axis,
                    "no calibrated proxy for this axis yet; blank is the honest reading",
                )
            )
    return tuple(readings)


def instrument_payload(readings: Sequence[GaugeReading]) -> dict[str, Any]:
    """Machine-readable panel. Deliberately has no composite/aggregate key."""
    versions = {r.threshold_version for r in readings}
    return {
        "instrument": "hyodo-instrument-v1",
        "threshold_version": versions.pop() if len(versions) == 1 else sorted(versions),
        "gauges": [r.to_dict() for r in readings],
        "note": (
            "Six gauges, read side by side, never summed. Bands are ordinal, "
            "not 0-100. UNOBSERVED is blank, not zero, and is never punished."
        ),
    }


def render_instrument(readings: Sequence[GaugeReading]) -> str:
    """Human-readable panel: band + coverage + basis, per gauge."""
    lines = ["HyoDo instrument — six gauges, never summed", ""]
    for reading in readings:
        basis = " ".join(f"{k}={v}" for k, v in reading.basis.items())
        line = f"{reading.label}\n  {reading.reading}  coverage={reading.coverage:.2f}"
        if basis:
            line += f"  basis: {basis}"
        lines.append(line)
        if reading.reason:
            lines.append(f"  reason: {reading.reason}")
        lines.append(f"  proxy: {reading.proxy}")
        lines.append(f"  cannot see: {', '.join(reading.cannot_see)}")
    lines.append("")
    lines.append(
        "Bands are ordinal (WEAK/STEADY/STRONG/UNOBSERVED), not scores. "
        "UNOBSERVED is blank, not zero, and is never punished. "
        f"Thresholds: {readings[0].threshold_version if readings else 'unknown'}."
    )
    return "\n".join(lines)


__all__ = [
    "AXIS_LABELS",
    "HYO_PROXY",
    "JIN_PROXY",
    "SEON_PROXY",
    "NO_PROXY_YET",
    "GaugeReading",
    "instrument_payload",
    "read_instrument",
    "render_instrument",
]
