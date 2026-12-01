"""Human-side friction events and a deterministic friction score.

Agent-emitted traces (``hyodo.agent-event/v1``) describe friction the agents
report about themselves. This module counts friction the *human* experiences,
from evidence an independent observer can re-check:

- ``re_explanation``: the human had to explain again something already given.
- ``duplicate_approval``: the human was asked again for an approval that an
  earlier approval already covered.
- ``context_loss``: an agent lost a path, setting, decision or method that the
  canon already recorded.
- ``runtime_abandon``: work sat queued or unanswered past a threshold.

Every event must carry raw pointers (message ids, request ids, timestamps), so
anyone can re-open the evidence. An event without them is rejected, never
counted. The observer that records an event must not be the actor whose work
caused it, compared trimmed and case-insensitive, and must not appear as an
actor anywhere in the same file.

``CLEAN`` needs positive evidence that someone looked: a
``hyodo.human-friction-observation/v1`` envelope naming the observer, the
window, the sources scanned and the event count. An empty file without one is
``UNOBSERVED``, never ``CLEAN``.

A landed events file can also be bound to the land receipt KINGDOM already
writes (``land-receipts.jsonl``): the file's SHA-256 must equal the receipt's
``target_sha256``, the receipt must be a live, read-back ``MATCH`` whose sources
are ``FRESH`` and (when a maximum age is given) recent. Any miss makes the
reading ``UNOBSERVED``, never ``CLEAN``, and never an unqualified score.

HyoDo validates pointers by shape only. Re-opening them and keeping the events
file append-only are the host's job. The score is a review signal only; it
never grants or denies execution authority.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

HUMAN_FRICTION_EVENT_SCHEMA = "hyodo.human-friction-event/v1"
HUMAN_FRICTION_SCORE_SCHEMA = "hyodo.human-friction-score/v1"
HUMAN_FRICTION_OBSERVATION_SCHEMA = "hyodo.human-friction-observation/v1"

# Default weights. A host may pass its own; HyoDo does not own the host's lens.
DEFAULT_WEIGHTS: dict[str, float] = {
    "re_explanation": 2.0,
    "duplicate_approval": 1.5,
    "context_loss": 3.0,
    "runtime_abandon": 2.5,
}

# Required evidence pointers per type. The first key identifies the event.
REQUIRED_EVIDENCE: dict[str, tuple[str, ...]] = {
    "re_explanation": ("message_ref", "repeats_ref"),
    "duplicate_approval": ("request_ref", "prior_request_ref", "covering_approval_ref"),
    "context_loss": ("message_ref", "lost_canon_ref"),
    "runtime_abandon": ("item_ref", "last_change_at", "observed_at", "threshold_seconds"),
}
EVENT_KEYS = frozenset({"schema", "type", "observed_by", "actor", "evidence", "note"})
ENVELOPE_KEYS = frozenset(
    {"schema", "observed_by", "window_start", "window_end", "sources_scanned", "event_count"}
)
MAX_REF_LENGTH = 300


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _is_ref(value: Any) -> bool:
    return isinstance(value, str) and 0 < len(value.strip()) <= MAX_REF_LENGTH


def _identity(value: Any) -> str | None:
    return value.strip().casefold() if _is_ref(value) else None


def validate_envelope(envelope: Any) -> str | None:
    """Return None when the observation envelope is valid, else the reason."""
    if (
        not isinstance(envelope, dict)
        or envelope.get("schema") != HUMAN_FRICTION_OBSERVATION_SCHEMA
    ):
        return "envelope_schema_mismatch"
    if set(envelope) != ENVELOPE_KEYS:
        return "envelope_fields_mismatch"
    if _identity(envelope["observed_by"]) is None:
        return "envelope_observer_missing"
    start, end = _parse_time(envelope["window_start"]), _parse_time(envelope["window_end"])
    if start is None or end is None or end < start:
        return "envelope_window_invalid"
    sources = envelope["sources_scanned"]
    if not isinstance(sources, list) or not sources or not all(_is_ref(src) for src in sources):
        return "envelope_sources_invalid"
    count = envelope["event_count"]
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        return "envelope_count_invalid"
    return None


def validate_event(event: Any) -> tuple[str | None, str | None]:
    """Return (event_key, None) when valid, else (None, reason)."""
    if not isinstance(event, dict):
        return None, "not_object"
    if event.get("schema") != HUMAN_FRICTION_EVENT_SCHEMA:
        return None, "schema_mismatch"
    unknown = set(event) - EVENT_KEYS
    if unknown:
        return None, "unsupported_field"
    kind = event.get("type")
    if kind not in REQUIRED_EVIDENCE:
        return None, "unknown_type"
    observer, actor = event.get("observed_by"), event.get("actor")
    if not isinstance(observer, str) or not isinstance(actor, str):
        return None, "observer_or_actor_missing"
    if not _is_ref(observer) or not _is_ref(actor):
        return None, "observer_or_actor_missing"
    if _identity(observer) == _identity(actor):
        return None, "observer_is_actor"
    if "note" in event and not isinstance(event["note"], str):
        return None, "note_not_text"
    evidence = event.get("evidence")
    if not isinstance(evidence, dict) or set(evidence) != set(REQUIRED_EVIDENCE[kind]):
        return None, "evidence_fields_mismatch"

    if kind == "runtime_abandon":
        if not _is_ref(evidence["item_ref"]):
            return None, "evidence_ref_invalid"
        last_change = _parse_time(evidence["last_change_at"])
        observed = _parse_time(evidence["observed_at"])
        threshold = evidence["threshold_seconds"]
        if last_change is None or observed is None:
            return None, "timestamp_invalid"
        if isinstance(threshold, bool) or not isinstance(threshold, int) or threshold <= 0:
            return None, "threshold_invalid"
        if (observed - last_change).total_seconds() < threshold:
            return None, "below_threshold"
        return f"{kind}:{evidence['item_ref'].strip()}:{evidence['last_change_at']}", None

    refs = [evidence[key] for key in REQUIRED_EVIDENCE[kind]]
    if not all(_is_ref(ref) for ref in refs):
        return None, "evidence_ref_invalid"
    if len({ref.strip() for ref in refs}) != len(refs):
        return None, "evidence_refs_not_distinct"
    return f"{kind}:{refs[0].strip()}", None


def score_events(
    events: list[Any],
    weights: dict[str, float] | None = None,
    envelope: Any = None,
) -> dict[str, Any]:
    """Count valid events once each and compute the weighted friction score.

    ``CLEAN`` needs a valid observation envelope whose ``event_count`` matches
    the events given. A positive score stays ``FRICTION`` even when some events
    are unreadable; ``partial`` then says the count may be low.
    """
    weights = dict(DEFAULT_WEIGHTS if weights is None else weights)
    if set(weights) != set(DEFAULT_WEIGHTS) or not all(
        isinstance(w, (int, float)) and not isinstance(w, bool) and w >= 0 for w in weights.values()
    ):
        raise ValueError("weights must give a non-negative number for each of the four types")

    actors = {_identity(event.get("actor")) for event in events if isinstance(event, dict)} - {None}
    counts = dict.fromkeys(DEFAULT_WEIGHTS, 0)
    accepted: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, event in enumerate(events):
        key, reason = validate_event(event)
        if key is not None and _identity(event["observed_by"]) in actors:
            key, reason = None, "observer_is_actor_elsewhere"
        if key is None:
            rejected.append({"index": index, "reason": reason})
            continue
        if key in seen:
            rejected.append({"index": index, "reason": "duplicate_event"})
            continue
        seen.add(key)
        counts[event["type"]] += 1
        accepted.append({"index": index, "type": event["type"], "evidence": event["evidence"]})

    if envelope is None:
        rejected.append({"envelope": True, "reason": "no_observation_envelope"})
    else:
        envelope_reason = validate_envelope(envelope)
        if envelope_reason is None and _identity(envelope["observed_by"]) in actors:
            envelope_reason = "envelope_observer_is_actor"
        if envelope_reason is None and envelope["event_count"] != len(events):
            envelope_reason = "envelope_count_mismatch"
        if envelope_reason is not None:
            rejected.append({"envelope": True, "reason": envelope_reason})

    score = round(sum(weights[kind] * counts[kind] for kind in counts), 4)
    partial = any(r["reason"] != "duplicate_event" for r in rejected)
    if score > 0:
        state = "FRICTION"
    elif partial:
        state = "UNOBSERVED"  # missing or unreadable evidence never folds into CLEAN
    else:
        state = "CLEAN"
    return {
        "schema": HUMAN_FRICTION_SCORE_SCHEMA,
        "state": state,
        "score": score,
        "partial": partial,
        "counts": counts,
        "weights": weights,
        "accepted": accepted,
        "rejected": rejected,
        "authority": {"grants_execution": False, "review_signal_only": True},
    }


def parse_events_text(text: str) -> tuple[list[Any], Any, list[dict[str, Any]]]:
    """Parse JSONL text into (events, envelope, unreadable lines).

    A line whose schema is the observation schema is the envelope; a second
    one is unreadable, since two envelopes cannot both describe the file. A
    line that cannot be parsed at all (including pathological nesting or
    integers) is unreadable, never an error that stops the reading.
    """
    events: list[Any] = []
    envelope: Any = None
    unreadable: list[dict[str, Any]] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except (ValueError, RecursionError):  # JSONDecodeError is a ValueError
            unreadable.append({"line": line_no, "reason": "invalid_json"})
            continue
        if isinstance(item, dict) and item.get("schema") == HUMAN_FRICTION_OBSERVATION_SCHEMA:
            if envelope is not None:
                unreadable.append({"line": line_no, "reason": "multiple_envelopes"})
                continue
            envelope = item
            continue
        events.append(item)
    return events, envelope, unreadable


def read_events(path: Path) -> tuple[list[Any], Any, list[dict[str, Any]]]:
    """Read a JSONL file into (events, envelope, unreadable lines)."""
    return parse_events_text(path.read_text(encoding="utf-8"))


def weights_for_types(types: list[str]) -> dict[str, float]:
    """Default weights with every type outside *types* set to zero.

    A host can split the four types across lenses and score each lens from the
    same events file. Every event is still validated, so an observer who is an
    actor anywhere in the file is rejected whichever types are scored.
    """
    unknown = sorted(set(types) - set(DEFAULT_WEIGHTS))
    if not types or unknown:
        raise ValueError(
            f"types must name at least one of {sorted(DEFAULT_WEIGHTS)}; unknown: {unknown}"
        )
    return {kind: weight if kind in types else 0.0 for kind, weight in DEFAULT_WEIGHTS.items()}


RECEIPT_KEYS = frozenset(
    {"at", "mode", "state", "sources", "event_count", "target_sha256", "readback"}
)
RECEIPT_CLOCK_SKEW_SECONDS = 5
# The land producer names both sources on every receipt; the cloud window is
# the only one that scans project chat, so a receipt without it is not scope.
RECEIPT_REQUIRED_SOURCES = frozenset({"cloud", "local"})


def _check_max_age(max_age_seconds: Any) -> None:
    if max_age_seconds is not None and (
        isinstance(max_age_seconds, bool)
        or not isinstance(max_age_seconds, int)
        or max_age_seconds < 1
    ):
        raise ValueError("max_age_seconds must be a positive integer number of seconds")


def check_receipt(
    data: bytes,
    events: list[Any],
    receipt: Any,
    *,
    now: datetime | None = None,
    max_age_seconds: int | None = None,
) -> str | None:
    """Return None when *receipt* binds *data*, else the first reason it does not.

    *data* are the exact bytes that were scored, so the digest and the events
    cannot come from two different reads of the file. The receipt is KINGDOM's
    existing land receipt; only fields it already carries are read. A naive
    *now* is taken as UTC.
    """
    _check_max_age(max_age_seconds)
    if not isinstance(receipt, dict) or not set(receipt) >= RECEIPT_KEYS:
        return "receipt_invalid"
    if receipt["mode"] != "live":
        return "receipt_not_live"
    if receipt["readback"] != "MATCH":
        return "receipt_readback_not_match"
    sources = receipt["sources"]
    if (
        not isinstance(sources, dict)
        or not set(sources) >= RECEIPT_REQUIRED_SOURCES
        or any(value != "FRESH" for value in sources.values())
    ):
        return "receipt_source_not_fresh"
    digest = receipt["target_sha256"]
    if not isinstance(digest, str) or digest != hashlib.sha256(data).hexdigest():
        return "receipt_sha256_mismatch"
    count = receipt["event_count"]
    if isinstance(count, bool) or not isinstance(count, int) or count != len(events):
        return "receipt_event_count_mismatch"
    if max_age_seconds is not None:
        landed = _parse_time(receipt["at"])
        if landed is None:
            return "receipt_time_invalid"
        clock = now or datetime.now(timezone.utc)
        if clock.tzinfo is None:
            clock = clock.replace(tzinfo=timezone.utc)
        age = (clock - landed).total_seconds()
        if age < -RECEIPT_CLOCK_SKEW_SECONDS:
            return "receipt_time_invalid"
        if age > max_age_seconds:
            return "receipt_expired"
    return None


def _age_seconds(value: Any, clock: datetime) -> float | None:
    moment = _parse_time(value)
    return None if moment is None else round((clock - moment).total_seconds(), 3)


def receipt_evidence(
    data: bytes, envelope: Any, receipt: Any, *, now: datetime | None = None
) -> dict[str, Any]:
    """Report what a receipt shows, one question per field, without judging it.

    ``integrity`` only says whether the receipt's digest names these bytes.
    ``authenticity`` stays ``UNOBSERVED``: a land receipt carries no signature,
    so nothing here shows who wrote it. ``receipt_age_seconds`` is the age of
    the landing; ``window_age_seconds`` is the age of the observation window
    the envelope reports, which can be much older than the landing.
    """
    clock = now or datetime.now(timezone.utc)
    if clock.tzinfo is None:
        clock = clock.replace(tzinfo=timezone.utc)
    receipt = receipt if isinstance(receipt, dict) else {}
    digest = receipt.get("target_sha256")
    window = envelope if isinstance(envelope, dict) else {}
    evidence: dict[str, Any] = {
        "integrity": "MATCH"
        if isinstance(digest, str) and digest == hashlib.sha256(data).hexdigest()
        else "MISMATCH",
        "authenticity": "UNOBSERVED",
        "landed_at": receipt.get("at"),
        "receipt_age_seconds": _age_seconds(receipt.get("at"), clock),
        "window_end": window.get("window_end"),
        "window_age_seconds": _age_seconds(window.get("window_end"), clock),
    }
    if "cloud_window_end" in receipt:
        evidence["cloud_window_end"] = receipt["cloud_window_end"]
        evidence["cloud_window_age_seconds"] = _age_seconds(receipt["cloud_window_end"], clock)
    return evidence


def score_file(
    path: Path,
    weights: dict[str, float] | None = None,
    *,
    receipt: Any = None,
    now: datetime | None = None,
    max_age_seconds: int | None = None,
) -> dict[str, Any]:
    """Score a JSONL events file; unreadable lines make the result partial.

    With a *receipt*, the file must also be the one that receipt attests. A
    miss reports ``UNOBSERVED`` whatever the score, because events from an
    unattested, wrong or expired file are not evidence.
    """
    _check_max_age(max_age_seconds)
    if max_age_seconds is not None and receipt is None:
        raise ValueError("max_age_seconds needs a receipt: nothing else has an age")
    data = path.read_bytes()
    events, envelope, unreadable = parse_events_text(data.decode("utf-8"))
    result = score_events(events, weights, envelope)
    if unreadable:
        result["rejected"].extend(unreadable)
        result["partial"] = True
        if result["state"] == "CLEAN":
            result["state"] = "UNOBSERVED"
    if receipt is not None:
        result["receipt"] = receipt_evidence(data, envelope, receipt, now=now)
        reason = check_receipt(data, events, receipt, now=now, max_age_seconds=max_age_seconds)
        if reason is not None:
            result["rejected"].append({"receipt": True, "reason": reason})
            result["partial"] = True
            result["state"] = "UNOBSERVED"
    return result
