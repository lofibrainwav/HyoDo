"""Operator-declared posture: the norm layer the instrument reads, never contains.

Three layers stay separate in code:

- story (why it is called HyoDo) lives in docs only;
- posture (Jin-seon-mi-in-hyo-yeong, truth first) is operator-owned, versioned, and
  declared in ``posture.yaml`` -- this module only loads and validates it;
- measurement (evidence state per axis) lives in the gauge modules
  (:mod:`hyodo.jin`, :mod:`hyodo.instrument`).

The instrument does not measure the values. It measures evidence for claims
about the values, per axis, against thresholds the operator declared here.
Unknown keys are rejected rather than ignored: a typo'd threshold that
silently falls back to a default would be a false reading waiting to happen.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any

import yaml

from hyodo.virtues import CANONICAL_VIRTUE_KEYS

POSTURE_SCHEMA_VERSION = "posture-v1"

# What each axis explicitly cannot see. A reading never claims more than its
# proxy; these lists ride along on every gauge so the blank stays labelled.
DEFAULT_CANNOT_SEE: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "truth": ("advice quality", "design judgment", "sincerity"),
        "goodness": ("whether the declared rules themselves are good",),
        "beauty": ("beauty itself; only declared-spec conformance and human verdicts",),
        "benevolence": ("whether reduced friction was kind or manipulative",),
        "hyo": ("maeum-sseum itself; only burden and respect proxies",),
        "eternity": ("yeongwon itself; only continuity evidence",),
    }
)

_TOP_LEVEL_KEYS = frozenset({"schema_version", "version", "labeler", "axes"})
_AXIS_KEYS = frozenset({"declared_rules", "cannot_see", "thresholds"})


class PostureError(ValueError):
    """A posture file that cannot be trusted as declared."""


@dataclass(frozen=True)
class AxisPosture:
    """One axis of the declared posture."""

    key: str
    declared_rules: tuple[str, ...] = ()
    cannot_see: tuple[str, ...] = ()
    # Operator-declared numeric thresholds, validated to [0, 1] except counts
    # the gauge module interprets. Kept generic so later axes (Seon/Hyo/...) can
    # declare thresholds without a schema change; each gauge validates the
    # names it consumes and rejects the rest.
    thresholds: Mapping[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class Posture:
    """The full declared posture: six axes, a version, and who labelled it."""

    version: str
    labeler: str
    axes: tuple[AxisPosture, ...]

    @property
    def threshold_version(self) -> str:
        """Stamp recorded on every reading taken under this posture."""
        return f"posture@{self.version}"

    def axis(self, key: str) -> AxisPosture:
        """Declared posture for one axis key; unknown keys raise KeyError."""
        for axis in self.axes:
            if axis.key == key:
                return axis
        raise KeyError(f"unknown axis: {key!r}")


def _require_str(data: Mapping[str, Any], name: str) -> str:
    value = data.get(name)
    if not isinstance(value, str) or not value.strip():
        raise PostureError(f"posture.{name} must be a non-empty string")
    return value


def _str_tuple(value: Any, where: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise PostureError(f"{where} must be a list of strings")
    return tuple(value)


def _thresholds(value: Any, where: str) -> Mapping[str, float]:
    if value is None:
        return MappingProxyType({})
    if not isinstance(value, Mapping):
        raise PostureError(f"{where} must be a mapping of name to number")
    parsed: dict[str, float] = {}
    for name, raw in value.items():
        if not isinstance(name, str) or isinstance(raw, bool) or not isinstance(raw, int | float):
            raise PostureError(f"{where}.{name} must be a number")
        parsed[name] = float(raw)
    return MappingProxyType(parsed)


def parse_posture(data: Any) -> Posture:
    """Validate already-parsed posture data. Raises PostureError, never guesses."""
    if not isinstance(data, Mapping):
        raise PostureError("posture must be a mapping")
    unknown = set(data) - _TOP_LEVEL_KEYS
    if unknown:
        raise PostureError(f"unknown posture keys: {sorted(unknown)}")
    schema = data.get("schema_version", POSTURE_SCHEMA_VERSION)
    if schema != POSTURE_SCHEMA_VERSION:
        raise PostureError(f"unsupported posture schema_version: {schema!r}")
    version = _require_str(data, "version")
    labeler = _require_str(data, "labeler")
    raw_axes = data.get("axes")
    if not isinstance(raw_axes, Mapping):
        raise PostureError("posture.axes must be a mapping of the six canonical axes")
    if set(raw_axes) != set(CANONICAL_VIRTUE_KEYS):
        raise PostureError(
            "posture.axes must declare exactly the six canonical axes "
            f"{list(CANONICAL_VIRTUE_KEYS)}, got {sorted(raw_axes)}"
        )
    axes: list[AxisPosture] = []
    for key in CANONICAL_VIRTUE_KEYS:
        raw = raw_axes[key] or {}
        if not isinstance(raw, Mapping):
            raise PostureError(f"posture.axes.{key} must be a mapping")
        unknown_axis = set(raw) - _AXIS_KEYS
        if unknown_axis:
            raise PostureError(f"unknown keys in posture.axes.{key}: {sorted(unknown_axis)}")
        cannot_see = _str_tuple(raw.get("cannot_see"), f"posture.axes.{key}.cannot_see")
        axes.append(
            AxisPosture(
                key=key,
                declared_rules=_str_tuple(
                    raw.get("declared_rules"), f"posture.axes.{key}.declared_rules"
                ),
                cannot_see=cannot_see or DEFAULT_CANNOT_SEE[key],
                thresholds=_thresholds(raw.get("thresholds"), f"posture.axes.{key}.thresholds"),
            )
        )
    return Posture(version=version, labeler=labeler, axes=tuple(axes))


def load_posture(path: Path) -> Posture:
    """Load and validate an operator-owned ``posture.yaml``."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise PostureError(f"could not read posture file {path}: {exc}") from exc
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise PostureError(f"posture file {path} is not valid YAML: {exc}") from exc
    return parse_posture(data)


def default_posture() -> Posture:
    """Builtin defaults, labelled as such -- never passed off as declared.

    Used only when the operator has not supplied a ``posture.yaml``. The
    labeler field says so on every reading taken under it.
    """
    return parse_posture(
        {
            "schema_version": POSTURE_SCHEMA_VERSION,
            "version": "builtin-1",
            "labeler": "none (builtin defaults, not operator-declared)",
            "axes": {
                "truth": {
                    "thresholds": {
                        "min_observed": 3,
                        "steady_match_rate": 0.8,
                        "strong_match_rate": 0.95,
                        "max_stale_rate": 0.1,
                    }
                },
                "goodness": {},
                "beauty": {},
                "benevolence": {},
                "hyo": {},
                "eternity": {},
            },
        }
    )


__all__ = [
    "DEFAULT_CANNOT_SEE",
    "POSTURE_SCHEMA_VERSION",
    "AxisPosture",
    "Posture",
    "PostureError",
    "default_posture",
    "load_posture",
    "parse_posture",
]
