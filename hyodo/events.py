"""Agent event ledger — FDE Evidence Spine (opt-in).

Append-only local JSONL of agent steps (prompt / tool / response / error /
decision). Default storage is **digest-only** so customer data is not retained
unless the caller opts into full bodies.

This module is a **gate and evidence spine**, not an agent runtime. DENY
decisions must be enforced by the caller; HyoDo records and reports them.

Schema: ``hyodo.agent-event/v1``
Ledger: ``.hyodo/agent-events.jsonl`` (separate from gate ``history.jsonl``).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from pathlib import Path
from typing import Any

from hyodo.intent_review import normalize_intent_review
from hyodo.ledger_origin import anchored_append
from hyodo.retrieval_provenance import normalize_event_provenance

AGENT_EVENT_SCHEMA_VERSION = "hyodo.agent-event/v1"
AGENT_EVENTS_RELATIVE_PATH = Path(".hyodo") / "agent-events.jsonl"

EVENT_KINDS = frozenset(
    {
        "prompt",
        "tool_call",
        "tool_result",
        "model_response",
        "error",
        "decision",
    }
)
ACTORS = frozenset({"agent", "human", "hyodo"})
POLICY_DECISIONS = frozenset({"ALLOW", "DENY", "ASK", "UNOBSERVED"})

_DIGEST_RE = re.compile(r"^[0-9a-f]{12}$")
#: 16 lowercase hex characters = 64 bits, sized for the ``dct64`` perceptual
#: hash (Stage 2 package 2-D, ``hyodo eye``). See ``meta.ephemeral.phash``.
_PHASH_RE = re.compile(r"^[0-9a-f]{16}$")
#: The only ``meta.ephemeral.phash_algo`` value Stage 2 accepts. A later
#: algorithm gets a new literal; two captures are only comparable when their
#: ``phash_algo`` values match (see ``hyodo eye verify``).
_PHASH_ALGO_DCT64 = "dct64"
GATE_REF_RE = re.compile(r"^gate:[A-Za-z0-9_.\-]+@[0-9a-f]{7,64}$")
#: An opaque label chosen by the harness (session id, seat name, model
#: alias). HyoDo never derives identity from it — it is display/grouping
#: metadata only, never used for authorization.
_ACTOR_ID_RE = re.compile(r"^[A-Za-z0-9._:@-]{1,64}$")
_HTTP_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"})

#: Marker written into ``policy.reason`` when no policy was actually evaluated.
UNEVALUATED_POLICY_REASON = "unevaluated"


def unevaluated_policy(claimed: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return a policy block that carries **no measured decision**.

    ``evaluated_by`` is the provenance marker: it is ``None`` here and is only ever
    set by :func:`hyodo.policy.apply_decision_to_event` after HyoDo itself ran the
    policy. Anything a caller asserted is kept under ``claimed`` so the assertion is
    preserved for audit without being counted as evidence.
    """
    out: dict[str, Any] = {
        "decision": None,
        "rule_id": None,
        "reason": UNEVALUATED_POLICY_REASON,
        "evaluated_by": None,
    }
    if claimed is not None:
        out["claimed"] = claimed
    return out


_CREDENTIAL_PATH_MARKERS = (
    "/.git/",
    "/.env",
    "/wp-admin/",
    "/.aws/",
    "/.ssh/",
    "/.netrc",
    "/.kube/",
    "credentials",
    "id_rsa",
    ".pem",
    "/etc/shadow",
)
_CREDENTIAL_QUERY_MARKERS = (
    "token=",
    "api_key=",
    "secret=",
    "password=",
    "access_token=",
    "apikey=",
    "auth=",
    "sig=",
)


def credential_shaped_path(path: str | None) -> bool:
    """Return whether a URL path contains a credential-shaped marker."""
    if not path:
        return False
    lowered = path.lower()
    return any(marker in lowered for marker in _CREDENTIAL_PATH_MARKERS) or any(
        marker in lowered for marker in _CREDENTIAL_QUERY_MARKERS
    )


def content_digest(text: str | bytes | None) -> str | None:
    """Return first 12 hex chars of SHA-256, or None when *text* is None.

    12 hex chars is 48 bits: enough to correlate a body with its ledger entry, **not**
    a cryptographic commitment. Treat it as a short identifier, not tamper-proof
    evidence. It is only trustworthy at all because :func:`validate_event` recomputes it
    from the body rather than accepting whatever the caller supplied.
    """
    if text is None:
        return None
    payload = text.encode("utf-8") if isinstance(text, str) else text
    return hashlib.sha256(payload).hexdigest()[:12]


def _is_non_empty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def validate_event(raw: Any) -> tuple[bool, list[str], dict[str, Any] | None]:
    """Validate and normalize one agent event.

    Returns ``(ok, reasons, normalized_or_none)``. Reasons use stable codes
    (``missing_field``, ``invalid_kind``, …) for machine consumers.
    """
    reasons: list[str] = []
    if not isinstance(raw, dict):
        return False, ["not_an_object"], None

    if "retrieval_receipt" in raw:
        return False, ["unsupported_field:retrieval_receipt"], None

    schema = raw.get("schema_version")
    if schema != AGENT_EVENT_SCHEMA_VERSION:
        reasons.append("unsupported_schema")

    for field in ("event_id", "run_id", "ts", "kind", "actor"):
        if field not in raw:
            reasons.append(f"missing_field:{field}")
        elif not _is_non_empty_str(raw[field]):
            reasons.append(f"invalid_field:{field}")

    if "step_index" not in raw:
        reasons.append("missing_field:step_index")
    elif (
        not isinstance(raw["step_index"], int)
        or isinstance(raw["step_index"], bool)
        or raw["step_index"] < 0
    ):
        reasons.append("invalid_field:step_index")

    kind = raw.get("kind")
    if _is_non_empty_str(kind) and kind not in EVENT_KINDS:
        reasons.append("invalid_kind")

    actor = raw.get("actor")
    if _is_non_empty_str(actor) and actor not in ACTORS:
        reasons.append("invalid_actor")

    # event_id / run_id may be UUID or opaque ids (ulid/nanoid); only
    # non-empty string is required (checked above).

    tool_raw = raw.get("tool")
    tool_out: dict[str, Any] | None = None
    if tool_raw is not None:
        if not isinstance(tool_raw, dict):
            reasons.append("invalid_field:tool")
        else:
            tool_out = {}
            name = tool_raw.get("name")
            if name is not None:
                if not _is_non_empty_str(name):
                    reasons.append("invalid_field:tool.name")
                else:
                    tool_out["name"] = name
            else:
                tool_out["name"] = None
            args_digest = tool_raw.get("args_digest")
            if args_digest is not None:
                if not (isinstance(args_digest, str) and _DIGEST_RE.match(args_digest)):
                    reasons.append("invalid_field:tool.args_digest")
                else:
                    tool_out["args_digest"] = args_digest
            else:
                tool_out["args_digest"] = None
            paths = tool_raw.get("paths")
            if paths is not None:
                if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
                    reasons.append("invalid_field:tool.paths")
                else:
                    tool_out["paths"] = list(paths)
            else:
                tool_out["paths"] = []
            method = tool_raw.get("method")
            if method is not None:
                normalized_method = method.strip().upper() if isinstance(method, str) else None
                if normalized_method is None or normalized_method not in _HTTP_METHODS:
                    reasons.append("invalid_field:tool.method")
                else:
                    tool_out["method"] = normalized_method
            else:
                tool_out["method"] = None
            urls = tool_raw.get("urls")
            if urls is not None:
                if not isinstance(urls, list):
                    reasons.append("invalid_field:tool.urls")
                else:
                    normalized_urls: list[dict[str, Any]] = []
                    urls_ok = True
                    for entry in urls:
                        if not isinstance(entry, dict) or not _is_non_empty_str(
                            entry.get("domain")
                        ):
                            urls_ok = False
                            break
                        url_path = entry.get("path")
                        if url_path is not None and not isinstance(url_path, str):
                            urls_ok = False
                            break
                        url_digest = entry.get("digest")
                        if url_digest is not None and not (
                            isinstance(url_digest, str) and _DIGEST_RE.fullmatch(url_digest)
                        ):
                            urls_ok = False
                            break
                        normalized_urls.append(
                            {
                                "domain": entry["domain"],
                                "digest": url_digest
                                if url_digest is not None
                                else content_digest(url_path)
                                if url_path is not None
                                else None,
                                "credential_shaped": credential_shaped_path(url_path)
                                if isinstance(url_path, str)
                                else entry.get("credential_shaped")
                                if isinstance(entry.get("credential_shaped"), bool)
                                else None,
                            }
                        )
                    if not urls_ok:
                        reasons.append("invalid_field:tool.urls")
                    else:
                        tool_out["urls"] = normalized_urls
            else:
                tool_out["urls"] = []

    io_raw = raw.get("io")
    io_out: dict[str, Any] = {
        "input_digest": None,
        "output_digest": None,
        "bytes_in": 0,
        "bytes_out": 0,
    }
    full_bodies: dict[str, str] = {}
    if io_raw is not None:
        if not isinstance(io_raw, dict):
            reasons.append("invalid_field:io")
        else:
            for dig_key in ("input_digest", "output_digest"):
                dig = io_raw.get(dig_key)
                if dig is not None:
                    if not (isinstance(dig, str) and _DIGEST_RE.match(dig)):
                        reasons.append(f"invalid_field:io.{dig_key}")
                    else:
                        io_out[dig_key] = dig
            for byte_key in ("bytes_in", "bytes_out"):
                val = io_raw.get(byte_key, 0)
                if val is None:
                    val = 0
                if not isinstance(val, int) or isinstance(val, bool) or val < 0:
                    reasons.append(f"invalid_field:io.{byte_key}")
                else:
                    io_out[byte_key] = val
            duration_ms = io_raw.get("duration_ms")
            if duration_ms is not None:
                if (
                    not isinstance(duration_ms, int)
                    or isinstance(duration_ms, bool)
                    or duration_ms < 0
                ):
                    reasons.append("invalid_field:io.duration_ms")
                else:
                    io_out["duration_ms"] = duration_ms
            # Full bodies are opt-in: only kept when present and strings.
            for body_key in ("input_text", "output_text"):
                body = io_raw.get(body_key)
                if body is not None:
                    if not isinstance(body, str):
                        reasons.append(f"invalid_field:io.{body_key}")
                    else:
                        full_bodies[body_key] = body
                        # When the body is here, the digest is computed from it — never
                        # taken on the caller's word. Trusting a supplied digest let a
                        # caller pair real content with an unrelated digest, and once
                        # digest-only mode dropped the body the lie was all that was left.
                        dig_key = "input_digest" if body_key == "input_text" else "output_digest"
                        computed = content_digest(body)
                        if io_out[dig_key] is not None and io_out[dig_key] != computed:
                            reasons.append(f"digest_mismatch:io.{dig_key}")
                        io_out[dig_key] = computed

    policy_raw = raw.get("policy")
    policy_claimed: dict[str, Any] | None = None
    if policy_raw is not None:
        if not isinstance(policy_raw, dict):
            reasons.append("invalid_field:policy")
        else:
            decision = policy_raw.get("decision")
            if decision is not None and not (
                isinstance(decision, str) and decision in POLICY_DECISIONS
            ):
                reasons.append("invalid_field:policy.decision")
            rule_id = policy_raw.get("rule_id")
            if rule_id is not None and not isinstance(rule_id, str):
                reasons.append("invalid_field:policy.rule_id")
            reason = policy_raw.get("reason")
            if reason is not None and not isinstance(reason, str):
                reasons.append("invalid_field:policy.reason")
            if decision is not None:
                # Only an asserted *decision* is a claim worth quarantining. Keying on
                # rule_id/reason too would make re-validating an already-normalized
                # event (reason="unevaluated") invent a claim out of nothing and break
                # ledger round-trip stability.
                # Caller-asserted. Preserved for audit, never promoted to a measured
                # decision — only evaluate_policy() may produce one.
                policy_claimed = {
                    "decision": decision,
                    "rule_id": rule_id if isinstance(rule_id, str) else None,
                    "reason": reason if isinstance(reason, str) else None,
                }

    parent_event_id_raw = raw.get("parent_event_id")
    parent_event_id_out: str | None = None
    if parent_event_id_raw is not None:
        if not _is_non_empty_str(parent_event_id_raw):
            reasons.append("invalid_field:parent_event_id")
        else:
            parent_event_id_out = parent_event_id_raw.strip()

    # actor_id: optional, additive (schema v1). Absent -> None after
    # normalization, exactly like parent_event_id. An opaque label chosen
    # by the harness — HyoDo never derives identity from it.
    actor_id_raw = raw.get("actor_id")
    actor_id_out: str | None = None
    if actor_id_raw is not None:
        if not (isinstance(actor_id_raw, str) and _ACTOR_ID_RE.fullmatch(actor_id_raw)):
            reasons.append("invalid_field:actor_id")
        else:
            actor_id_out = actor_id_raw

    evidence_refs_raw = raw.get("evidence_refs", [])
    evidence_refs_out: list[str] = []
    if evidence_refs_raw is None:
        evidence_refs_raw = []
    if not isinstance(evidence_refs_raw, list) or not all(
        _is_non_empty_str(ref)
        and (not ref.strip().startswith("gate:") or GATE_REF_RE.fullmatch(ref.strip()))
        for ref in evidence_refs_raw
    ):
        reasons.append("invalid_field:evidence_refs")
    else:
        evidence_refs_out = [ref.strip() for ref in evidence_refs_raw]

    provenance_ok, provenance_reasons, provenance_out = normalize_event_provenance(
        raw.get("provenance"),
        event_run_id=str(raw.get("run_id", "")).strip(),
        event_evidence_ref=(
            raw.get("evidence_ref") if isinstance(raw.get("evidence_ref"), str) else None
        ),
    )
    reasons.extend(provenance_reasons)

    meta_raw = raw.get("meta")
    meta_out: dict[str, Any] = {"model": None, "tags": [], "ephemeral": None}
    if meta_raw is not None:
        if not isinstance(meta_raw, dict):
            reasons.append("invalid_field:meta")
        else:
            model = meta_raw.get("model")
            if model is not None and not isinstance(model, str):
                reasons.append("invalid_field:meta.model")
            else:
                meta_out["model"] = model
            tags = meta_raw.get("tags", [])
            if tags is None:
                tags = []
            if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
                reasons.append("invalid_field:meta.tags")
            else:
                meta_out["tags"] = list(tags)

            # Host-declared communication endpoints are display evidence, never authority.
            if "participants" in meta_raw:
                participants = meta_raw["participants"]
                if not isinstance(participants, dict) or set(participants) - {"from", "to"}:
                    reasons.append("invalid_field:meta.participants")
                else:
                    endpoints: dict[str, Any] = {}
                    for direction in ("from", "to"):
                        endpoint = participants.get(direction)
                        if endpoint is None:
                            endpoints[direction] = None
                        elif (
                            not isinstance(endpoint, dict)
                            or set(endpoint) - {"actor", "actor_id"}
                            or not isinstance(endpoint.get("actor"), str)
                            or endpoint.get("actor") not in ACTORS
                            or (
                                endpoint.get("actor_id") is not None
                                and not (
                                    isinstance(endpoint["actor_id"], str)
                                    and _ACTOR_ID_RE.fullmatch(endpoint["actor_id"])
                                )
                            )
                        ):
                            reasons.append(f"invalid_field:meta.participants.{direction}")
                        else:
                            endpoints[direction] = {
                                "actor": endpoint["actor"],
                                "actor_id": endpoint.get("actor_id"),
                            }
                    meta_out["participants"] = endpoints

            if "intent_review" in meta_raw:
                review = normalize_intent_review(meta_raw["intent_review"])
                if review is None:
                    reasons.append("invalid_field:meta.intent_review")
                else:
                    meta_out["intent_review"] = review

            ephemeral_raw = meta_raw.get("ephemeral")
            if ephemeral_raw is not None:
                if not isinstance(ephemeral_raw, dict):
                    reasons.append("invalid_field:meta.ephemeral")
                else:
                    ttl_s = ephemeral_raw.get("ttl_s")
                    phash_algo = ephemeral_raw.get("phash_algo")
                    phash = ephemeral_raw.get("phash")
                    destroyed_at = ephemeral_raw.get("destroyed_at")
                    kept = ephemeral_raw.get("kept")
                    unsupported = ephemeral_raw.get("unsupported")
                    ephemeral_ok = True
                    if not isinstance(ttl_s, int) or isinstance(ttl_s, bool) or ttl_s < 0:
                        reasons.append("invalid_field:meta.ephemeral.ttl_s")
                        ephemeral_ok = False
                    if phash_algo != _PHASH_ALGO_DCT64:
                        reasons.append("invalid_field:meta.ephemeral.phash_algo")
                        ephemeral_ok = False
                    # phash may be null (only expected on the eye_image_unsupported
                    # failure path, where no hash could be computed) or 16 lowercase
                    # hex characters; anything else is a format error.
                    if phash is not None and not (
                        isinstance(phash, str) and _PHASH_RE.fullmatch(phash)
                    ):
                        reasons.append("invalid_field:meta.ephemeral.phash")
                        ephemeral_ok = False
                    if destroyed_at is not None and not isinstance(destroyed_at, str):
                        reasons.append("invalid_field:meta.ephemeral.destroyed_at")
                        ephemeral_ok = False
                    if not isinstance(kept, bool):
                        reasons.append("invalid_field:meta.ephemeral.kept")
                        ephemeral_ok = False
                    if unsupported is not None and not isinstance(unsupported, bool):
                        reasons.append("invalid_field:meta.ephemeral.unsupported")
                        ephemeral_ok = False
                    if ephemeral_ok:
                        normalized_ephemeral: dict[str, Any] = {
                            "ttl_s": ttl_s,
                            "phash_algo": phash_algo,
                            "phash": phash,
                            "destroyed_at": destroyed_at,
                            "kept": kept,
                        }
                        if unsupported is not None:
                            normalized_ephemeral["unsupported"] = unsupported
                        meta_out["ephemeral"] = normalized_ephemeral

    if reasons:
        return False, reasons, None

    # At this point required fields are valid.
    normalized: dict[str, Any] = {
        "schema_version": AGENT_EVENT_SCHEMA_VERSION,
        "event_id": str(raw["event_id"]).strip(),
        "run_id": str(raw["run_id"]).strip(),
        "ts": str(raw["ts"]).strip(),
        "kind": str(raw["kind"]).strip(),
        "step_index": int(raw["step_index"]),
        "actor": str(raw["actor"]).strip(),
        "actor_id": actor_id_out,
        "parent_event_id": parent_event_id_out,
        "evidence_refs": evidence_refs_out,
        "tool": tool_out
        if tool_out is not None
        else {
            "name": None,
            "args_digest": None,
            "paths": [],
            "method": None,
            "urls": [],
        },
        "io": io_out,
        # Always unevaluated at validation time. A measured decision can only be
        # stamped later by apply_decision_to_event() after evaluate_policy() ran.
        "policy": unevaluated_policy(policy_claimed),
        "meta": meta_out,
    }
    if provenance_ok and provenance_out is not None:
        normalized["provenance"] = provenance_out
    # Full bodies only when provided (opt-in by presence).
    if full_bodies:
        normalized["io"] = {**io_out, **full_bodies}
        if isinstance(tool_raw, dict):
            for source, target in zip(
                tool_raw.get("urls") or [], normalized["tool"]["urls"], strict=True
            ):
                if isinstance(source.get("path"), str):
                    target["path"] = source["path"]
    return True, [], normalized


def strip_full_bodies(event: dict[str, Any]) -> dict[str, Any]:
    """Return a copy with ``input_text`` / ``output_text`` removed (digest-only)."""
    out = json.loads(json.dumps(event))
    io = out.get("io")
    if isinstance(io, dict):
        io.pop("input_text", None)
        io.pop("output_text", None)
        # Ensure digests exist if bodies were the only source (already set in validate).
    tool = out.get("tool")
    if isinstance(tool, dict):
        for entry in tool.get("urls") or []:
            if isinstance(entry, dict):
                entry.pop("path", None)
    return out


#: Outcome of an idempotency check against an existing ``event_id`` in the ledger.
EVENT_ID_NEW = "new"
EVENT_ID_DUPLICATE = "duplicate"  # same id, same payload → already recorded
EVENT_ID_CONFLICT = "conflict"  # same id, different payload → refuse
EVENT_ID_UNOBSERVED = "unobserved"  # ledger unreadable → cannot tell


def check_event_id(root: Path, event: dict[str, Any]) -> str:
    """Classify *event* against ledger entries sharing its ``event_id``.

    Standard idempotency-key semantics: replaying an identical event is harmless and
    must not append a second line, while reusing an id with different content is a
    conflict and must be refused — otherwise an agent can rewrite its own history by
    re-sending an old id. An unreadable ledger is ``EVENT_ID_UNOBSERVED``, never "new".
    A single damaged line is skipped here; ``hyodo event record`` finds it with
    ``read_agent_events`` and refuses to record.
    """
    event_id = event.get("event_id")
    if not isinstance(event_id, str) or not event_id:
        return EVENT_ID_NEW
    path = root / AGENT_EVENTS_RELATIVE_PATH
    try:
        # Not splitlines(): U+2028 and similar characters are legal inside a row.
        lines = path.read_text(encoding="utf-8").split("\n")
    except FileNotFoundError:
        return EVENT_ID_NEW
    except (OSError, UnicodeDecodeError):
        return EVENT_ID_UNOBSERVED
    incoming = json.dumps(event, sort_keys=True, ensure_ascii=False)
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(parsed, dict) and parsed.get("event_id") == event_id:
            existing = json.dumps(parsed, sort_keys=True, ensure_ascii=False)
            return EVENT_ID_DUPLICATE if existing == incoming else EVENT_ID_CONFLICT
    return EVENT_ID_NEW


def append_agent_event(root: Path, event: dict[str, Any]) -> bool:
    """Append one normalized event to the agent ledger. Never raises.

    The ledger may hold sensitive prompt/response digests (and, opt-in, full
    bodies), so its file mode is pinned to ``0o600`` (owner read/write only)
    on every write — both on first creation and on pre-existing files that
    predate this guard.
    """
    path = root / AGENT_EVENTS_RELATIVE_PATH
    try:
        anchored_append(
            root,
            AGENT_EVENTS_RELATIVE_PATH,
            json.dumps(event, sort_keys=True, ensure_ascii=False) + "\n",
        )
        if stat.S_IMODE(path.stat().st_mode) != 0o600:
            os.chmod(path, 0o600)
        return True
    except OSError:
        return False


def count_run_events(root: Path, run_id: str) -> int | None:
    """Count ledger events already recorded for *run_id*.

    Returns ``None`` when the ledger cannot be observed (unreadable / undecodable).
    ``None`` is **not** zero: callers must treat it as unobserved, because counting an
    unreadable ledger as empty would hand out a free ALLOW to every step budget.
    A missing ledger file *is* an honest zero — nothing has been recorded yet.
    A single line that cannot be read, or that does not name its run, makes the
    count unobserved too: that line may be a step of this run, so skipping it could
    keep a run below its budget.
    """
    path = root / AGENT_EVENTS_RELATIVE_PATH
    try:
        handle = path.open(encoding="utf-8")
    except FileNotFoundError:
        return 0
    except (OSError, UnicodeDecodeError):
        return None
    count = 0
    try:
        with handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    parsed = json.loads(line)
                except (ValueError, RecursionError):
                    return None
                row_run_id = parsed.get("run_id") if isinstance(parsed, dict) else None
                if not isinstance(row_run_id, str) or not row_run_id.strip():
                    return None
                if row_run_id.strip() == run_id:
                    count += 1
    except (OSError, UnicodeDecodeError):
        return None
    return count


def read_agent_events(root: Path) -> tuple[list[dict[str, Any]] | None, int]:
    """Read the agent ledger. Returns ``(events, corrupt_line_count)``.

    ``events`` is ``None`` when the ledger exists but could not be read. That is a
    different fact from an empty ledger and callers must render it differently — both
    used to come back as ``([], 0)``, so "I could not look" was indistinguishable from
    "there is nothing there". Returning ``None`` makes the difference impossible to
    ignore: code that forgets to handle it fails loudly instead of reporting zero.
    A ledger file that does not exist yet is an honest empty list.
    """
    path = root / AGENT_EVENTS_RELATIVE_PATH
    try:
        handle = path.open(encoding="utf-8")
    except FileNotFoundError:
        return [], 0
    except (OSError, UnicodeDecodeError):
        return None, 0
    events: list[dict[str, Any]] = []
    corrupt = 0
    try:
        with handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    parsed = json.loads(line)
                except (ValueError, RecursionError):
                    corrupt += 1
                    continue
                if isinstance(parsed, dict):
                    events.append(parsed)
                else:
                    corrupt += 1
    except (OSError, UnicodeDecodeError):
        return None, 0
    return events, corrupt


def load_event_from_path(path: Path) -> tuple[Any | None, str | None]:
    """Load JSON object from *path*. Returns ``(data, error_code)``."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None, "unreadable_path"
    return load_event_from_text(text)


def load_event_from_text(text: str) -> tuple[Any | None, str | None]:
    """Parse JSON object from a string. Returns ``(data, error_code)``."""
    try:
        data = json.loads(text)
        # A lone surrogate (JSON "\\ud800") parses, but no digest, ledger line, or
        # receipt can encode it. Refuse it here instead of failing later.
        json.dumps(data, ensure_ascii=False).encode("utf-8")
    except (ValueError, RecursionError):  # also an integer above the digit limit
        return None, "invalid_json"
    return data, None
