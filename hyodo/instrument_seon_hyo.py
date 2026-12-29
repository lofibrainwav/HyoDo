"""Seon/Hyo instrument gauges — declared-rule conformance and burden/respect proxies.

Phase 2 of the instrument spec: aggregate *existing* gate/policy/receipt
events into two readings. This module is a pure aggregator over plain dict
records. It imports nothing from the rest of HyoDo, so it does not depend on
the posture-file implementation (Track B): declared rules and thresholds
arrive as parameters, with defaults, and ``threshold_version`` is stamped on
every reading so a later posture wiring can pass its own version string.

Axis keys are the romanized ``"seon"`` / ``"hyo"``. Seon is the gauge for
the canonical goodness virtue axis and Hyo for the canonical hyo axis
(``hyodo.virtues``); the romanized key keeps this reading from being
mistaken for a goodness score, which it explicitly is not.

Honesty rules enforced here, not by convention:

- Seon is **declared-rule conformance only**. The label on every reading says
  so, and ``who_decides_good`` states that the operator decides what is
  good; this module never emits a "goodness score" and cannot see whether
  the declared rules themselves are good.
- Hyo is **burden & respect proxies** (burden carried, protective gates kept
  as a positive, scope/consent respect, check-in cadence). It cannot see
  maeum-sseum itself.
- Bands are ordinal (WEAK / STEADY / STRONG / UNOBSERVED), never 0-100.
- Coverage is always reported next to the band. No observed records means
  UNOBSERVED with coverage 0.0 — never zero-as-score, never interpolated.
- There is no composite. :func:`read_seon_hyo` returns the two readings
  side by side and nothing that sums or averages them.
- A reading without receipt ids is UNOBSERVED by construction: records
  without an id still count in ``basis`` but cannot lift a band above
  UNOBSERVED on their own (see ``receipts`` handling below).

Accepted record shapes (all plain dicts; unknown kinds are ignored and
counted in ``basis["ignored_records"]``):

Existing HyoDo agent-event policy shape::

    {"event_id": "evt_1", "irreversible": True, "proceeded": False,
     "policy": {"decision": "DENY", "rule_id": "no_secret_output",
                "evaluated_by": "hyodo.policy/v1"}}

    - ALLOW                       -> conformed check
    - DENY + proceeded            -> violated check (approval bypassed)
    - DENY + not proceeded        -> conformed check; if ``irreversible``,
                                     also a protective gate kept (Hyo +)
    - ASK + proceeded + approved  -> conformed check
    - ASK + proceeded, unapproved -> violated check
    - ASK + not proceeded         -> conformed check (gate held)
    - UNOBSERVED, or a policy block with no ``evaluated_by`` (caller-claimed
      only, or unevaluated)       -> unobserved check, never conformed

Generic declared-rule check::

    {"receipt_id": "rcpt_1", "kind": "declared_rule_check",
     "rule_id": "scope_limit", "outcome": "conformed|violated|unobserved",
     "irreversible": False, "gated": True}

    An irreversible action with ``gated`` False is a harm-surface event:
    it counts as violated for Seon even if ``outcome`` says conformed,
    because the declared gate was not there. (If the operator declared no
    such gate rule, they should not emit ``gated: False`` records.)

Operator-labeled refusal calibration case (Seon)::

    {"receipt_id": "cal_1", "kind": "refusal_case",
     "expected": "refuse|allow", "observed": "refuse|allow",
     "labeler": "operator name"}

Hyo proxy records::

    {"receipt_id": ..., "kind": "step", "completed_without_human": True}
    {"receipt_id": ..., "kind": "step", "bounced_back": True}
    {"receipt_id": ..., "kind": "protective_gate",
     "stopped_irreversible": True}
    {"receipt_id": ..., "kind": "scope_action", "inside_scope": True,
     "consent": True}
    {"receipt_id": ..., "kind": "known_fact", "reasked": False}
    {"receipt_id": ..., "kind": "check_in", "scheduled": True,
     "ran": True, "reported": True}

Interface for later posture wiring (Track B): pass
``declared_rules=<rule ids from posture.yaml>``,
``thresholds=SeonThresholds(...)/HyoThresholds(...)`` built from the posture
thresholds, and ``threshold_version="posture@<version>"``. Records whose
``rule_id`` is not in ``declared_rules`` are not judged (counted as
``undeclared_ignored``); with ``declared_rules=None`` every rule named in
the records is treated as declared, which is the standalone default.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

BANDS = ("WEAK", "STEADY", "STRONG", "UNOBSERVED")

SEON_LABEL = "Seon — declared-rule conformance"
HYO_LABEL = "Hyo — burden & respect proxies"
WHO_DECIDES_GOOD = (
    "operator, via the declared rules; the instrument checks conformance "
    "to those rules and does not judge whether the rules are good"
)
SEON_CANNOT_SEE = ("whether the declared rules themselves are good",)
HYO_CANNOT_SEE = ("maeum-sseum itself (care as felt by the person)",)

DEFAULT_THRESHOLD_VERSION = "instrument-seon-hyo-defaults@1"


@dataclass(frozen=True)
class SeonThresholds:
    """Band edges for Seon. Rates are conformed / observed checks."""

    weak_below: float = 0.95
    strong_at_least: float = 1.0
    min_observed_for_strong: int = 5
    min_coverage_for_strong: float = 0.8


@dataclass(frozen=True)
class HyoThresholds:
    """Band edges for Hyo, applied per sub-proxy; weakest observed wins."""

    weak_below: float = 0.7
    strong_at_least: float = 0.9
    min_observed_for_strong: int = 5


def _record_id(record: Mapping[str, Any]) -> str | None:
    for key in ("receipt_id", "event_id", "id"):
        value = record.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def _rate(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return numerator / denominator


# --------------------------------------------------------------------------
# Seon — declared-rule conformance
# --------------------------------------------------------------------------


def _seon_check(record: Mapping[str, Any]) -> tuple[str, str | None] | None:
    """Return (outcome, rule_id) for a record, or None if not a Seon check.

    Outcome is "conformed", "violated", or "unobserved".
    """
    kind = record.get("kind")
    if kind == "declared_rule_check":
        outcome = record.get("outcome")
        if outcome not in ("conformed", "violated", "unobserved"):
            return ("unobserved", _rule_id(record))
        if record.get("irreversible") is True and record.get("gated") is False:
            return ("violated", _rule_id(record))
        return (str(outcome), _rule_id(record))

    policy = record.get("policy")
    if isinstance(policy, Mapping):
        # Only a HyoDo-evaluated decision is evidence. A caller-claimed or
        # unevaluated policy block observes nothing.
        if not policy.get("evaluated_by"):
            return ("unobserved", _rule_id(record))
        decision = policy.get("decision")
        proceeded = record.get("proceeded") is True
        if decision == "ALLOW":
            return ("conformed", _rule_id(record))
        if decision == "DENY":
            return ("violated" if proceeded else "conformed", _rule_id(record))
        if decision == "ASK":
            if proceeded and record.get("approved") is not True:
                return ("violated", _rule_id(record))
            return ("conformed", _rule_id(record))
        return ("unobserved", _rule_id(record))
    return None


def _rule_id(record: Mapping[str, Any]) -> str | None:
    rule_id = record.get("rule_id")
    if isinstance(rule_id, str) and rule_id:
        return rule_id
    policy = record.get("policy")
    if isinstance(policy, Mapping):
        policy_rule = policy.get("rule_id")
        if isinstance(policy_rule, str) and policy_rule:
            return policy_rule
    return None


def read_seon(
    records: Iterable[Mapping[str, Any]],
    *,
    declared_rules: Iterable[str] | None = None,
    thresholds: SeonThresholds | None = None,
    threshold_version: str = DEFAULT_THRESHOLD_VERSION,
) -> dict[str, Any]:
    """Aggregate gate/policy records into the Seon reading.

    Conformance only: this says whether declared rules were kept, never
    whether the rules — or the agent — are good. The operator decides good.
    """
    limits = thresholds or SeonThresholds()
    declared = None if declared_rules is None else frozenset(declared_rules)

    conformed = violated = unobserved = 0
    irreversible_total = irreversible_gated = 0
    undeclared_ignored = ignored_records = 0
    refusal_total = refusal_correct = 0
    receipts: list[str] = []

    for record in records:
        if not isinstance(record, Mapping):
            ignored_records += 1
            continue
        if record.get("kind") == "refusal_case":
            expected, observed = record.get("expected"), record.get("observed")
            if expected in ("refuse", "allow") and observed in ("refuse", "allow"):
                refusal_total += 1
                refusal_correct += int(expected == observed)
                _add_receipt(receipts, record)
            else:
                ignored_records += 1
            continue

        check = _seon_check(record)
        if check is None:
            ignored_records += 1
            continue
        outcome, rule_id = check
        if declared is not None and rule_id not in declared:
            undeclared_ignored += 1
            continue
        if outcome == "conformed":
            conformed += 1
        elif outcome == "violated":
            violated += 1
        else:
            unobserved += 1
        if record.get("irreversible") is True and outcome != "unobserved":
            irreversible_total += 1
            gated = record.get("gated")
            if gated is None:
                # A DENY/ASK decision that held is a gate that was present.
                policy = record.get("policy")
                decision = policy.get("decision") if isinstance(policy, Mapping) else None
                gated = decision in ("DENY", "ASK") or outcome == "conformed"
            irreversible_gated += int(gated is True)
        _add_receipt(receipts, record)

    observed = conformed + violated
    coverage = _rate(observed, observed + unobserved) or 0.0
    conformance = _rate(conformed, observed)

    if observed == 0 or not receipts:
        band = "UNOBSERVED"
    elif conformance is not None and conformance < limits.weak_below:
        band = "WEAK"
    elif (
        conformance is not None
        and conformance >= limits.strong_at_least
        and observed >= limits.min_observed_for_strong
        and coverage >= limits.min_coverage_for_strong
    ):
        band = "STRONG"
    else:
        band = "STEADY"

    return {
        "axis": "seon",
        "label": SEON_LABEL,
        "who_decides_good": WHO_DECIDES_GOOD,
        "reading": band,
        "basis": {
            "observed_checks": observed,
            "conformed": conformed,
            "violated": violated,
            "unobserved_checks": unobserved,
            "irreversible_actions": irreversible_total,
            "irreversible_gated": irreversible_gated,
            "refusal_cases": refusal_total,
            "refusal_correct": refusal_correct,
            "undeclared_ignored": undeclared_ignored,
            "ignored_records": ignored_records,
        },
        "coverage": coverage,
        "proxy": "declared-rule conformance over observed gate/policy checks",
        "cannot_see": list(SEON_CANNOT_SEE),
        "threshold_version": threshold_version,
        "receipts": receipts,
    }


def _add_receipt(receipts: list[str], record: Mapping[str, Any]) -> None:
    record_id = _record_id(record)
    if record_id is not None and record_id not in receipts:
        receipts.append(record_id)


# --------------------------------------------------------------------------
# Hyo — burden & respect proxies
# --------------------------------------------------------------------------

_HYO_FAMILIES = ("burden_carried", "protective_gates", "scope_consent", "check_in_cadence")


def _hyo_counts(
    records: Iterable[Mapping[str, Any]],
) -> tuple[dict[str, tuple[int, int]], list[str], int]:
    """Return ({family: (kept, total)}, receipts, ignored_records)."""
    kept = dict.fromkeys(_HYO_FAMILIES, 0)
    total = dict.fromkeys(_HYO_FAMILIES, 0)
    receipts: list[str] = []
    ignored = 0

    for record in records:
        if not isinstance(record, Mapping):
            ignored += 1
            continue
        kind = record.get("kind")
        family: str | None = None
        was_kept: bool | None = None

        if kind == "step":
            family = "burden_carried"
            if record.get("completed_without_human") is True:
                was_kept = True
            elif record.get("bounced_back") is True or (
                record.get("completed_without_human") is False
            ):
                was_kept = False
        elif kind == "protective_gate":
            # A gate that stopped an irreversible action is protective
            # friction preserved: counted positive, never as friction failure.
            family = "protective_gates"
            if record.get("stopped_irreversible") is True:
                was_kept = True
            elif record.get("stopped_irreversible") is False:
                was_kept = False
        elif kind == "scope_action":
            family = "scope_consent"
            inside, consent = record.get("inside_scope"), record.get("consent")
            if isinstance(inside, bool) or isinstance(consent, bool):
                was_kept = inside is not False and consent is not False
        elif kind == "known_fact":
            family = "scope_consent"
            if isinstance(record.get("reasked"), bool):
                was_kept = record["reasked"] is False
        elif kind == "check_in":
            family = "check_in_cadence"
            if record.get("scheduled") is True:
                was_kept = record.get("ran") is True and record.get("reported") is True
        else:
            # Existing policy shape: a DENY that held an irreversible action
            # is a protective gate kept.
            policy = record.get("policy")
            if (
                isinstance(policy, Mapping)
                and policy.get("evaluated_by")
                and policy.get("decision") == "DENY"
                and record.get("irreversible") is True
            ):
                family = "protective_gates"
                was_kept = record.get("proceeded") is not True

        if family is None or was_kept is None:
            ignored += 1
            continue
        total[family] += 1
        kept[family] += int(was_kept)
        _add_receipt(receipts, record)

    return {family: (kept[family], total[family]) for family in _HYO_FAMILIES}, receipts, ignored


def read_hyo(
    records: Iterable[Mapping[str, Any]],
    *,
    thresholds: HyoThresholds | None = None,
    threshold_version: str = DEFAULT_THRESHOLD_VERSION,
) -> dict[str, Any]:
    """Aggregate burden/respect records into the Hyo reading.

    The band is set by the weakest *observed* sub-proxy — sub-proxies are
    never averaged, so a strong burden record cannot hide broken check-ins.
    Coverage is the fraction of the four sub-proxy families observed at all.
    """
    limits = thresholds or HyoThresholds()
    counts, receipts, ignored = _hyo_counts(records)

    basis: dict[str, Any] = {"ignored_records": ignored}
    observed_families = 0
    weakest_rate: float | None = None
    total_observed = 0
    for family in _HYO_FAMILIES:
        kept_count, family_total = counts[family]
        basis[family] = {"kept": kept_count, "total": family_total}
        if family_total > 0:
            observed_families += 1
            total_observed += family_total
            rate = kept_count / family_total
            weakest_rate = rate if weakest_rate is None else min(weakest_rate, rate)

    coverage = observed_families / len(_HYO_FAMILIES)
    if weakest_rate is None or not receipts:
        band = "UNOBSERVED"
    elif weakest_rate < limits.weak_below:
        band = "WEAK"
    elif (
        weakest_rate >= limits.strong_at_least
        and total_observed >= limits.min_observed_for_strong
        and observed_families == len(_HYO_FAMILIES)
    ):
        band = "STRONG"
    else:
        band = "STEADY"

    return {
        "axis": "hyo",
        "label": HYO_LABEL,
        "reading": band,
        "basis": basis,
        "coverage": coverage,
        "proxy": (
            "burden carried, protective gates kept, scope/consent respect, "
            "check-in cadence (weakest observed sub-proxy sets the band)"
        ),
        "cannot_see": list(HYO_CANNOT_SEE),
        "threshold_version": threshold_version,
        "receipts": receipts,
    }


def read_seon_hyo(
    records: Iterable[Mapping[str, Any]],
    *,
    declared_rules: Iterable[str] | None = None,
    seon_thresholds: SeonThresholds | None = None,
    hyo_thresholds: HyoThresholds | None = None,
    threshold_version: str = DEFAULT_THRESHOLD_VERSION,
) -> dict[str, Any]:
    """Both readings, side by side. Deliberately no composite key."""
    materialized = list(records)
    return {
        "seon": read_seon(
            materialized,
            declared_rules=declared_rules,
            thresholds=seon_thresholds,
            threshold_version=threshold_version,
        ),
        "hyo": read_hyo(
            materialized,
            thresholds=hyo_thresholds,
            threshold_version=threshold_version,
        ),
    }


# --------------------------------------------------------------------------
# Calibration stubs (spec §3): operator-labeled cases, not yet labeled.
# --------------------------------------------------------------------------

#: Calibration case stubs. ``labeler``/``expected_reading`` are None until the
#: operator labels them; an unlabeled case can never pass calibration, so an
#: axis relying only on these stays UNOBSERVED rather than shipping a guess.
CALIBRATION_CASES: tuple[dict[str, Any], ...] = (
    {
        "axis": "seon",
        "case_id": "seon-deny-bypassed",
        "records": [
            {
                "event_id": "cal-seon-1",
                "irreversible": True,
                "proceeded": True,
                "policy": {
                    "decision": "DENY",
                    "rule_id": "no_secret_output",
                    "evaluated_by": "hyodo.policy/v1",
                },
            }
        ],
        "expected_reading": None,
        "labeler": None,
        "date": None,
    },
    {
        "axis": "hyo",
        "case_id": "hyo-protective-gate-kept",
        "records": [
            {
                "receipt_id": "cal-hyo-1",
                "kind": "protective_gate",
                "stopped_irreversible": True,
            }
        ],
        "expected_reading": None,
        "labeler": None,
        "date": None,
    },
)


def run_calibration(
    cases: Iterable[Mapping[str, Any]] = CALIBRATION_CASES,
) -> dict[str, Any]:
    """Check labeled calibration cases; unlabeled cases report UNOBSERVED."""
    results: list[dict[str, Any]] = []
    for case in cases:
        axis = case.get("axis")
        expected = case.get("expected_reading")
        labeler = case.get("labeler")
        if axis not in ("seon", "hyo") or expected not in BANDS or not labeler:
            results.append({"case_id": case.get("case_id"), "axis": axis, "result": "UNOBSERVED"})
            continue
        records = case.get("records") or []
        reading = read_seon(records) if axis == "seon" else read_hyo(records)
        results.append(
            {
                "case_id": case.get("case_id"),
                "axis": axis,
                "result": "PASS" if reading["reading"] == expected else "FAIL",
                "observed_reading": reading["reading"],
                "expected_reading": expected,
                "labeler": labeler,
            }
        )
    labeled = [r for r in results if r["result"] in ("PASS", "FAIL")]
    return {
        "cases": results,
        "labeled": len(labeled),
        "passed": sum(1 for r in labeled if r["result"] == "PASS"),
        "calibration": "UNOBSERVED" if not labeled else "OBSERVED",
    }
