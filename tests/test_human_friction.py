"""Tests for human-side friction events and the deterministic friction score."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hyodo.cli.dispatch import app
from hyodo.human_friction import (
    DEFAULT_WEIGHTS,
    HUMAN_FRICTION_EVENT_SCHEMA,
    HUMAN_FRICTION_OBSERVATION_SCHEMA,
    read_events,
    score_events,
    score_file,
    validate_envelope,
    validate_event,
)

runner = CliRunner()


def _event(kind: str, **evidence: object) -> dict[str, object]:
    defaults: dict[str, dict[str, object]] = {
        "re_explanation": {"message_ref": "msg-2", "repeats_ref": "msg-1"},
        "duplicate_approval": {
            "request_ref": "req-2",
            "prior_request_ref": "req-1",
            "covering_approval_ref": "approval-1",
        },
        "context_loss": {"message_ref": "msg-3", "lost_canon_ref": "docs/rule.md#identity"},
        "runtime_abandon": {
            "item_ref": "pr-7",
            "last_change_at": "2026-10-21T10:00:00Z",
            "observed_at": "2026-10-21T16:00:00Z",
            "threshold_seconds": 3600,
        },
    }
    return {
        "schema": HUMAN_FRICTION_EVENT_SCHEMA,
        "type": kind,
        "observed_by": "observer-seat",
        "actor": "executor-seat",
        "evidence": {**defaults[kind], **evidence},
    }


def _envelope(event_count: int, **fields: object) -> dict[str, object]:
    return {
        "schema": HUMAN_FRICTION_OBSERVATION_SCHEMA,
        "observed_by": "observer-seat",
        "window_start": "2026-10-21T00:00:00Z",
        "window_end": "2026-10-21T23:59:59Z",
        "sources_scanned": ["project-chat", "thread:a"],
        "event_count": event_count,
        **fields,
    }


def test_formula_matches_the_spec_weights() -> None:
    events = [
        _event("re_explanation"),
        _event("duplicate_approval"),
        _event("context_loss"),
        _event("runtime_abandon"),
    ]
    result = score_events(events)
    assert result["counts"] == {
        "re_explanation": 1,
        "duplicate_approval": 1,
        "context_loss": 1,
        "runtime_abandon": 1,
    }
    assert result["score"] == 2 + 1.5 + 3 + 2.5
    assert result["state"] == "FRICTION"
    assert result["authority"]["grants_execution"] is False


def test_no_events_is_clean_only_with_an_observation_envelope() -> None:
    result = score_events([], envelope=_envelope(0))
    assert result["state"] == "CLEAN"
    assert result["score"] == 0
    assert result["partial"] is False

    result = score_events([])
    assert result["state"] == "UNOBSERVED"
    assert result["rejected"] == [{"envelope": True, "reason": "no_observation_envelope"}]


@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        ({"observed_by": " "}, "envelope_observer_missing"),
        ({"window_end": "2026-10-20T00:00:00Z"}, "envelope_window_invalid"),
        ({"window_start": "2026-10-21T00:00:00"}, "envelope_window_invalid"),
        ({"sources_scanned": []}, "envelope_sources_invalid"),
        ({"event_count": -1}, "envelope_count_invalid"),
        ({"extra": "x"}, "envelope_fields_mismatch"),
    ],
)
def test_invalid_envelopes_are_rejected(fields: dict[str, object], reason: str) -> None:
    envelope = {**_envelope(0), **fields}
    assert validate_envelope(envelope) == reason
    assert score_events([], envelope=envelope)["state"] == "UNOBSERVED"


def test_envelope_count_must_match_the_events() -> None:
    result = score_events([], envelope=_envelope(2))
    assert result["state"] == "UNOBSERVED"
    assert {"envelope": True, "reason": "envelope_count_mismatch"} in result["rejected"]


def test_observer_cannot_be_the_actor() -> None:
    event = _event("re_explanation")
    event["observed_by"] = event["actor"]
    assert validate_event(event) == (None, "observer_is_actor")
    event["observed_by"] = "  Executor-Seat "
    assert validate_event(event) == (None, "observer_is_actor")


def test_observer_that_is_an_actor_elsewhere_in_the_file_is_rejected() -> None:
    blamed = _event("re_explanation")
    blamed["observed_by"] = "second-observer"
    blamed["actor"] = "Observer-Seat"
    other = _event("context_loss")
    result = score_events([blamed, other], envelope=_envelope(2))
    assert result["counts"]["re_explanation"] == 1
    assert result["counts"]["context_loss"] == 0
    assert {"index": 1, "reason": "observer_is_actor_elsewhere"} in result["rejected"]
    assert {"envelope": True, "reason": "envelope_observer_is_actor"} in result["rejected"]


@pytest.mark.parametrize(
    ("kind", "evidence", "reason"),
    [
        ("re_explanation", {"repeats_ref": "msg-2"}, "evidence_refs_not_distinct"),
        ("re_explanation", {"repeats_ref": ""}, "evidence_ref_invalid"),
        ("context_loss", {"lost_canon_ref": None}, "evidence_ref_invalid"),
        ("runtime_abandon", {"observed_at": "2026-10-21T10:30:00Z"}, "below_threshold"),
        ("runtime_abandon", {"last_change_at": "yesterday"}, "timestamp_invalid"),
        ("runtime_abandon", {"last_change_at": "2026-10-21T10:00:00"}, "timestamp_invalid"),
        ("runtime_abandon", {"threshold_seconds": 0}, "threshold_invalid"),
        ("runtime_abandon", {"threshold_seconds": True}, "threshold_invalid"),
    ],
)
def test_events_without_checkable_evidence_are_rejected(
    kind: str, evidence: dict[str, object], reason: str
) -> None:
    assert validate_event(_event(kind, **evidence)) == (None, reason)


def test_missing_or_extra_evidence_fields_are_rejected() -> None:
    event = _event("duplicate_approval")
    del event["evidence"]["covering_approval_ref"]  # type: ignore[attr-defined]
    assert validate_event(event) == (None, "evidence_fields_mismatch")
    event = _event("context_loss")
    event["evidence"]["raw_text"] = "prompt body"  # type: ignore[index]
    assert validate_event(event) == (None, "evidence_fields_mismatch")
    event = _event("context_loss")
    event["message_body"] = "prompt body"
    assert validate_event(event) == (None, "unsupported_field")


def test_unknown_type_and_schema_are_rejected() -> None:
    event = _event("context_loss")
    event["type"] = "vibes"
    assert validate_event(event) == (None, "unknown_type")
    event = _event("context_loss")
    event["schema"] = "hyodo.friction-event/v0"
    assert validate_event(event) == (None, "schema_mismatch")


def test_same_event_counts_once() -> None:
    events = [_event("re_explanation"), _event("re_explanation")]
    result = score_events(events, envelope=_envelope(2))
    assert result["counts"]["re_explanation"] == 1
    assert result["rejected"] == [{"index": 1, "reason": "duplicate_event"}]
    assert result["state"] == "FRICTION"
    assert result["partial"] is False


def test_any_invalid_event_makes_the_state_unobserved_never_clean() -> None:
    bad = _event("re_explanation", repeats_ref="msg-2")
    result = score_events([bad], envelope=_envelope(1))
    assert result["score"] == 0
    assert result["state"] == "UNOBSERVED"


def test_friction_with_bad_lines_stays_friction_and_is_marked_partial() -> None:
    bad = _event("re_explanation", repeats_ref="msg-2")
    result = score_events([_event("context_loss"), bad], envelope=_envelope(2))
    assert result["state"] == "FRICTION"
    assert result["score"] == 3.0
    assert result["partial"] is True


def test_weights_must_cover_all_four_types() -> None:
    with pytest.raises(ValueError, match="four types"):
        score_events([], weights={"re_explanation": 1.0})
    custom = dict.fromkeys(DEFAULT_WEIGHTS, 1.0)
    assert score_events([_event("context_loss")], weights=custom)["score"] == 1.0


def _write(tmp_path: Path, lines: list[str]) -> Path:
    path = tmp_path / "events.jsonl"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_cli_score_exit_codes(tmp_path: Path) -> None:
    clean = _write(tmp_path, [json.dumps(_envelope(0))])
    result = runner.invoke(app, ["friction", "score", str(clean)])
    assert result.exit_code == 0
    assert json.loads(result.stdout)["state"] == "CLEAN"

    empty = _write(tmp_path, [])
    result = runner.invoke(app, ["friction", "score", str(empty)])
    assert result.exit_code == 2
    assert json.loads(result.stdout)["state"] == "UNOBSERVED"

    twice = _write(tmp_path, [json.dumps(_envelope(0)), json.dumps(_envelope(0))])
    result = runner.invoke(app, ["friction", "score", str(twice)])
    assert result.exit_code == 2

    friction = _write(tmp_path, [json.dumps(_event("runtime_abandon"))])
    result = runner.invoke(app, ["friction", "score", str(friction)])
    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["score"] == 2.5
    assert payload["accepted"][0]["evidence"]["item_ref"] == "pr-7"

    broken = _write(tmp_path, [json.dumps(_envelope(1)), "{not json"])
    result = runner.invoke(app, ["friction", "score", str(broken)])
    assert result.exit_code == 2
    assert json.loads(result.stdout)["state"] == "UNOBSERVED"

    partial = _write(
        tmp_path, [json.dumps(_envelope(2)), json.dumps(_event("context_loss")), "{not json"]
    )
    result = runner.invoke(app, ["friction", "score", str(partial)])
    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["state"] == "FRICTION"
    assert payload["partial"] is True

    result = runner.invoke(app, ["friction", "score", str(tmp_path / "missing.jsonl")])
    assert result.exit_code == 2


def test_cli_score_types_scores_only_the_named_types(tmp_path: Path) -> None:
    events = _write(tmp_path, [json.dumps(_envelope(1)), json.dumps(_event("runtime_abandon"))])

    other = runner.invoke(
        app, ["friction", "score", str(events), "--types", "re_explanation,context_loss"]
    )
    assert other.exit_code == 0
    assert json.loads(other.stdout)["state"] == "CLEAN"

    named = runner.invoke(
        app, ["friction", "score", str(events), "--types", "duplicate_approval,runtime_abandon"]
    )
    assert named.exit_code == 1
    assert json.loads(named.stdout)["score"] == 2.5


def test_cli_score_types_never_cleans_an_unobserved_window(tmp_path: Path) -> None:
    empty = _write(tmp_path, [])
    result = runner.invoke(app, ["friction", "score", str(empty), "--types", "re_explanation"])
    assert result.exit_code == 2

    missing = tmp_path / "missing.jsonl"
    result = runner.invoke(app, ["friction", "score", str(missing), "--types", "re_explanation"])
    assert result.exit_code == 2


def test_cli_score_types_rejects_unknown_type(tmp_path: Path) -> None:
    events = _write(tmp_path, [json.dumps(_envelope(0))])
    result = runner.invoke(app, ["friction", "score", str(events), "--types", "mood"])
    assert result.exit_code == 2


# --------------------------------------------------------------------------
# Receipt binding and the ten cases a Human-first 孝 reading must tell apart.
# The receipt is KINGDOM's existing land receipt (`land-receipts.jsonl`); HyoDo
# only checks the fields it already carries. No weight and no category changes.
# --------------------------------------------------------------------------

NOW = datetime(2026, 11, 30, 17, 10, 0, tzinfo=timezone.utc)


def _events_file(tmp_path: Path, events: list[dict[str, object]], *, envelope: bool = True) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(_envelope(len(events)))] if envelope else []
    lines += [json.dumps(event) for event in events]
    return _write(tmp_path, lines)


def _receipt(path: Path, **override: object) -> dict[str, object]:
    events, _, _ = read_events(path)
    receipt: dict[str, object] = {
        "at": "2026-11-30T17:03:26.775Z",
        "mode": "live",
        "state": "FRICTION",
        "sources": {"cloud": "FRESH", "local": "FRESH"},
        "event_count": len(events),
        "target_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "readback": "MATCH",
    }
    receipt.update(override)
    return receipt


def _score(path: Path, receipt: object, **kwargs: object) -> dict[str, object]:
    return score_file(path, receipt=receipt, now=NOW, max_age_seconds=900, **kwargs)  # type: ignore[arg-type]


def test_weights_and_categories_are_unchanged() -> None:
    assert DEFAULT_WEIGHTS == {
        "re_explanation": 2.0,
        "duplicate_approval": 1.5,
        "context_loss": 3.0,
        "runtime_abandon": 2.5,
    }


def test_case_1_normal_observation_with_a_matching_fresh_receipt(tmp_path: Path) -> None:
    path = _events_file(tmp_path, [_event("duplicate_approval"), _event("runtime_abandon")])
    result = _score(path, _receipt(path))
    assert result["state"] == "FRICTION"
    assert result["score"] == 4.0
    assert result["partial"] is False


def test_case_2_empty_observation_scope_is_unobserved_not_clean_not_zero_clean(
    tmp_path: Path,
) -> None:
    path = _write(tmp_path, [])
    result = score_file(path, receipt=_receipt(path), now=NOW, max_age_seconds=900)
    assert result["state"] == "UNOBSERVED"
    assert any(r["reason"] == "no_observation_envelope" for r in result["rejected"])
    # With a perfectly matching receipt the envelope is still what makes a window observed.
    assert not any(r.get("receipt") for r in result["rejected"])
    observed_empty = _events_file(tmp_path / "ok", [])
    assert _score(observed_empty, _receipt(observed_empty))["state"] == "CLEAN"


def test_case_3_duplicate_record_counts_once(tmp_path: Path) -> None:
    event = _event("runtime_abandon")
    path = _write(tmp_path, [json.dumps(_envelope(2)), json.dumps(event), json.dumps(event)])
    result = _score(path, _receipt(path))
    assert result["score"] == 2.5
    assert result["counts"]["runtime_abandon"] == 1
    assert [r["reason"] for r in result["rejected"]] == ["duplicate_event"]
    assert result["partial"] is False


def test_case_4_wrong_sha_is_unobserved_even_with_positive_friction(tmp_path: Path) -> None:
    path = _events_file(tmp_path, [_event("runtime_abandon")])
    result = _score(path, _receipt(path, target_sha256="0" * 64))
    assert result["state"] == "UNOBSERVED"
    assert result["score"] == 2.5
    assert result["partial"] is True
    assert {"receipt": True, "reason": "receipt_sha256_mismatch"} in result["rejected"]


def test_case_5_expired_receipt_is_unobserved(tmp_path: Path) -> None:
    path = _events_file(tmp_path, [_event("runtime_abandon")])
    old = _receipt(path, at="2026-11-30T16:00:00Z")
    assert {"receipt": True, "reason": "receipt_expired"} in _score(path, old)["rejected"]
    assert _score(path, old)["state"] == "UNOBSERVED"
    stale = _receipt(path, sources={"cloud": "STALE", "local": "FRESH"})
    assert {"receipt": True, "reason": "receipt_source_not_fresh"} in _score(path, stale)[
        "rejected"
    ]
    dry = _receipt(path, mode="dry")
    assert {"receipt": True, "reason": "receipt_not_live"} in _score(path, dry)["rejected"]
    unread = _receipt(path, readback="MISMATCH")
    assert {"receipt": True, "reason": "receipt_readback_not_match"} in _score(path, unread)[
        "rejected"
    ]


def test_case_6_self_evaluation_is_rejected(tmp_path: Path) -> None:
    own = _event("runtime_abandon")
    own["observed_by"] = "Executor-Seat "
    path = _events_file(tmp_path, [own])
    result = _score(path, _receipt(path))
    assert result["score"] == 0
    assert result["state"] == "UNOBSERVED"
    assert result["rejected"][0]["reason"] == "observer_is_actor"


def test_case_7_a_required_approval_is_not_friction(tmp_path: Path) -> None:
    # A first approval has no earlier covering approval, so it is not an event at all.
    path = _events_file(tmp_path, [])
    assert _score(path, _receipt(path))["state"] == "CLEAN"
    # An approval cannot be its own cover: that claim is rejected, never counted.
    self_cover = _event("duplicate_approval", covering_approval_ref="req-2")
    assert validate_event(self_cover) == (None, "evidence_refs_not_distinct")


def test_case_8_a_repeated_approval_counts_with_its_existing_weight(tmp_path: Path) -> None:
    path = _events_file(tmp_path, [_event("duplicate_approval")])
    result = _score(path, _receipt(path))
    assert result["counts"]["duplicate_approval"] == 1
    assert result["score"] == DEFAULT_WEIGHTS["duplicate_approval"]


def test_case_9_task_abandonment_needs_the_threshold(tmp_path: Path) -> None:
    path = _events_file(tmp_path, [_event("runtime_abandon")])
    assert _score(path, _receipt(path))["score"] == DEFAULT_WEIGHTS["runtime_abandon"]
    early = _event("runtime_abandon", observed_at="2026-10-21T10:30:00Z")
    assert validate_event(early) == (None, "below_threshold")


def test_case_10_observation_failure_never_becomes_clean(tmp_path: Path) -> None:
    path = _write(tmp_path, [json.dumps(_envelope(0)), "{not json"])
    result = _score(path, _receipt(path))
    assert result["state"] == "UNOBSERVED"
    assert result["partial"] is True
    # An unreadable or malformed receipt is an observation failure too.
    good = _events_file(tmp_path / "g", [])
    for broken in ("text", {}, {"at": "x"}, [], 7):
        out = score_file(good, receipt=broken, now=NOW, max_age_seconds=900)
        assert out["state"] == "UNOBSERVED", broken
        assert {"receipt": True, "reason": "receipt_invalid"} in out["rejected"]


def test_receipt_event_count_must_match(tmp_path: Path) -> None:
    path = _events_file(tmp_path, [_event("runtime_abandon")])
    result = _score(path, _receipt(path, event_count=5))
    assert {"receipt": True, "reason": "receipt_event_count_mismatch"} in result["rejected"]


def test_without_a_receipt_behaviour_is_unchanged(tmp_path: Path) -> None:
    path = _events_file(tmp_path, [_event("runtime_abandon")])
    assert score_file(path) == score_file(path, receipt=None)
    assert score_file(path)["state"] == "FRICTION"


def test_cli_receipt_flags_bind_the_file(tmp_path: Path) -> None:
    path = _events_file(tmp_path, [_event("runtime_abandon")])
    good = tmp_path / "receipt.json"
    good.write_text(json.dumps(_receipt(path)), encoding="utf-8")
    ok = runner.invoke(
        app,
        ["friction", "score", str(path), "--receipt", str(good), "--max-age-seconds", "99999999"],
    )
    assert ok.exit_code == 1, ok.output
    assert json.loads(ok.stdout)["state"] == "FRICTION"
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(_receipt(path, target_sha256="1" * 64)), encoding="utf-8")
    refused = runner.invoke(app, ["friction", "score", str(path), "--receipt", str(bad)])
    assert refused.exit_code == 2, refused.output
    assert json.loads(refused.stdout)["state"] == "UNOBSERVED"
    missing = runner.invoke(
        app, ["friction", "score", str(path), "--receipt", str(tmp_path / "none.json")]
    )
    assert missing.exit_code == 2


def test_events_and_digest_come_from_one_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _events_file(tmp_path, [_event("runtime_abandon")])
    receipt = _receipt(path)
    reads: list[Path] = []
    original = Path.read_bytes

    def counting(self: Path) -> bytes:
        reads.append(self)
        return original(self)

    monkeypatch.setattr(Path, "read_bytes", counting)
    result = score_file(path, receipt=receipt, now=NOW, max_age_seconds=900)
    assert result["state"] == "FRICTION"
    assert reads.count(path) == 1


def test_pathological_json_lines_are_unreadable_not_a_crash(tmp_path: Path) -> None:
    lines = [json.dumps(_envelope(0)), "[" * 200000, '{"x": ' + "9" * 5000 + "}"]
    result = score_file(_write(tmp_path, lines))
    assert result["state"] == "UNOBSERVED"
    assert [r["reason"] for r in result["rejected"]].count("invalid_json") == 2


def test_real_receipt_shape_with_extra_keys_is_accepted(tmp_path: Path) -> None:
    path = _events_file(tmp_path, [_event("runtime_abandon")])
    extra = _receipt(
        path,
        reason=None,
        cloud_file="2026-11-30T01-36-14Z.jsonl",
        cloud_sha256="a" * 64,
        cloud_window_end="2026-11-30T01:36:14Z",
        local_file="2026-11-30T17-03Z.jsonl",
    )
    assert _score(path, extra)["state"] == "FRICTION"


def test_receipt_evidence_separates_integrity_authenticity_and_two_ages(tmp_path: Path) -> None:
    path = _events_file(tmp_path, [_event("runtime_abandon")])
    receipt = _receipt(path, cloud_window_end="2026-11-30T01:36:14Z")
    result = _score(path, receipt)
    # A fresh landing does not make the observation window fresh: the receipt
    # passes its age check while the window it carries is weeks old.
    assert result["state"] == "FRICTION"
    assert result["receipt"] == {
        "integrity": "MATCH",
        "authenticity": "UNOBSERVED",
        "landed_at": "2026-11-30T17:03:26.775Z",
        "receipt_age_seconds": 393.225,
        "window_end": "2026-10-21T23:59:59Z",
        "window_age_seconds": 3431401.0,
        "cloud_window_end": "2026-11-30T01:36:14Z",
        "cloud_window_age_seconds": 56026.0,
    }
    tampered = _score(path, _receipt(path, target_sha256="0" * 64))
    assert tampered["receipt"]["integrity"] == "MISMATCH"
    assert tampered["receipt"]["authenticity"] == "UNOBSERVED"
    assert "receipt" not in score_file(path)


def test_receipt_must_name_both_producer_sources(tmp_path: Path) -> None:
    path = _events_file(tmp_path, [])
    for sources in ({"local": "FRESH"}, {"cloud": "FRESH"}):
        result = _score(path, _receipt(path, sources=sources, state="CLEAN_CANDIDATE"))
        assert result["state"] == "UNOBSERVED"
        assert {"receipt": True, "reason": "receipt_source_not_fresh"} in result["rejected"]
    assert _score(path, _receipt(path, state="CLEAN_CANDIDATE"))["state"] == "CLEAN"


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), 0, -1, True, "900", 1.5])
def test_direct_max_age_must_be_a_positive_integer(tmp_path: Path, bad: object) -> None:
    path = _events_file(tmp_path, [])
    with pytest.raises(ValueError, match="positive integer"):
        score_file(path, receipt=_receipt(path), now=NOW, max_age_seconds=bad)  # type: ignore[arg-type]


def test_direct_max_age_without_receipt_is_refused(tmp_path: Path) -> None:
    path = _events_file(tmp_path, [])
    with pytest.raises(ValueError, match="needs a receipt"):
        score_file(path, max_age_seconds=900)


def test_receipt_event_count_must_be_a_true_integer(tmp_path: Path) -> None:
    path = _events_file(tmp_path, [_event("runtime_abandon")])
    result = _score(path, _receipt(path, event_count=True))
    assert {"receipt": True, "reason": "receipt_event_count_mismatch"} in result["rejected"]


def test_receipt_clock_skew_boundary_and_naive_now(tmp_path: Path) -> None:
    path = _events_file(tmp_path, [_event("runtime_abandon")])
    near = _receipt(path, at="2026-11-30T17:10:04Z")  # 4 s ahead of NOW: within skew
    far = _receipt(path, at="2026-11-30T17:10:10Z")  # 10 s ahead: refused
    assert _score(path, near)["state"] == "FRICTION"
    assert {"receipt": True, "reason": "receipt_time_invalid"} in _score(path, far)["rejected"]
    naive = datetime(2026, 11, 30, 17, 10, 0)
    out = score_file(path, receipt=_receipt(path), now=naive, max_age_seconds=900)
    assert out["state"] == "FRICTION"


def test_cli_receipt_formats_and_misuse(tmp_path: Path) -> None:
    path = _events_file(tmp_path, [_event("runtime_abandon")])
    receipt = _receipt(path)
    pretty = tmp_path / "pretty.json"
    pretty.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    jsonl = tmp_path / "ledger.jsonl"
    jsonl.write_text(
        json.dumps({**receipt, "target_sha256": "2" * 64}) + "\n" + json.dumps(receipt) + "\n",
        encoding="utf-8",
    )
    for good in (pretty, jsonl):
        ok = runner.invoke(app, ["friction", "score", str(path), "--receipt", str(good)])
        assert ok.exit_code == 1, (good.name, ok.output)
        assert json.loads(ok.stdout)["state"] == "FRICTION"
    deep = tmp_path / "deep.json"
    deep.write_text("[" * 200000, encoding="utf-8")
    huge = tmp_path / "huge.json"
    huge.write_text('{"event_count": ' + "9" * 5000 + "}", encoding="utf-8")
    for bad in (deep, huge):
        refused = runner.invoke(app, ["friction", "score", str(path), "--receipt", str(bad)])
        assert refused.exit_code == 2, (bad.name, refused.output)
        assert json.loads(refused.stdout)["state"] == "UNOBSERVED"
    alone = runner.invoke(app, ["friction", "score", str(path), "--max-age-seconds", "5"])
    assert alone.exit_code == 2
