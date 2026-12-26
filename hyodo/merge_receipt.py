"""Sidecar merge receipts and a read-only "may these merge together?" planner.

A merge receipt records that a pull request (or a batch of them) was checked at
one exact commit, against one exact base commit, with named check runs and
their conclusions. It is a sidecar record, like
``hyodo.orchestration-observation/v1``: it lives in its own ledger beside the
agent ledger and never inside ``hyodo.agent-event/v1``, so a merge claim cannot
be mistaken for an agent step.

Two things HyoDo does here, and one it does not:

* :func:`validate_merge_receipt` -- strict shape check, nothing rides along.
* :func:`plan_merge` -- compares the touched paths and base commits of several
  requests and answers ``parallel`` / ``batch-check`` / ``serial`` with the
  reason. Read-only, deterministic, fail-closed: any doubt is ``serial``.
* HyoDo does **not** run checks, classify a request as notes or code, or merge
  anything. ``lane`` is declared by the caller. A receipt written by the same
  account that merges is a record, not an authenticated attestation.

Schema: ``hyodo.merge-receipt/v1``
Ledger: ``.hyodo/merge-receipts.jsonl``
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import stat
import unicodedata
from collections.abc import Container, Iterable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any, BinaryIO

from hyodo.json_input import parse_json, row_separator
from hyodo.workspace_io import open_workspace_file

MERGE_RECEIPT_SCHEMA_VERSION = "hyodo.merge-receipt/v1"
MERGE_PLAN_SCHEMA_VERSION = "hyodo.merge-plan/v1"
MERGE_RECEIPTS_RELATIVE_PATH = Path(".hyodo") / "merge-receipts.jsonl"

RECEIPT_KINDS = frozenset({"single", "batch"})
LANES = frozenset({"notes", "code"})
ACTORS = frozenset({"agent", "human", "hyodo"})
#: GitHub check-run conclusions. Only ``success`` counts as passed.
CHECK_CONCLUSIONS = frozenset(
    {
        "success",
        "failure",
        "neutral",
        "cancelled",
        "skipped",
        "timed_out",
        "action_required",
        "stale",
        "startup_failure",
    }
)

VERDICT_PARALLEL = "parallel"
VERDICT_BATCH_CHECK = "batch-check"
VERDICT_SERIAL = "serial"

_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_ACTOR_ID_RE = re.compile(r"^[A-Za-z0-9._:@-]{1,64}$")
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_RUN_ID_RE = re.compile(r"[0-9]{1,20}")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")

_SINGLE_FIELDS = frozenset(
    {
        "schema",
        "receipt_id",
        "receipt_kind",
        "repo",
        "request",
        "head_sha",
        "base_sha",
        "lane",
        "paths",
        "paths_digest",
        "checks",
        "ts",
        "actor",
        "actor_id",
    }
)
_BATCH_FIELDS = frozenset(
    {
        "schema",
        "receipt_id",
        "receipt_kind",
        "repo",
        "members",
        "combined_sha",
        "base_sha",
        "lane",
        "checks",
        "ts",
        "actor",
        "actor_id",
    }
)
_MEMBER_FIELDS = frozenset({"request", "head_sha", "paths", "paths_digest"})
# A planner candidate carries no checks. An object with any other field is a
# receipt, or something newer, and must not be read as a candidate without checks.
_CANDIDATE_FIELDS = frozenset({"repo", "request", "head_sha", "base_sha", "lane", "paths"})


def _is_int(value: object, *, minimum: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= minimum


def _is_one_of(value: object, allowed: Container[str]) -> bool:
    # A JSON list or object is unhashable, so ``in`` alone would raise.
    return isinstance(value, str) and value in allowed


def _is_sha(value: object) -> bool:
    return isinstance(value, str) and _SHA_RE.fullmatch(value) is not None


def normalize_path(value: object) -> str | None:
    """Return a repo-relative POSIX path, or ``None`` when it is not safe to compare.

    Refusing is deliberate: a path that cannot be compared exactly is a doubt,
    and doubt means ``serial``. Absolute paths, ``.``/``..`` segments, empty
    segments, backslashes and control characters are all refused.
    """
    if not isinstance(value, str) or not value or _CONTROL_RE.search(value):
        return None
    if value.startswith("/") or value.endswith("/") or "\\" in value:
        return None
    segments = value.split("/")
    if any(seg in ("", ".", "..") for seg in segments):
        return None
    return value


def paths_digest(paths: Iterable[str]) -> str:
    """Digest of a path set: sha256 over the sorted unique paths joined by LF."""
    body = "\n".join(sorted(set(paths)))
    return "sha256:" + hashlib.sha256(body.encode("utf-8")).hexdigest()


def _paths_block(
    raw: Mapping[str, Any], prefix: str, reasons: list[str]
) -> tuple[list[str] | None, str | None]:
    """Validate the ``paths`` / ``paths_digest`` pair. At least one is required."""
    raw_paths = raw.get("paths")
    raw_digest = raw.get("paths_digest")
    paths_out: list[str] | None = None
    digest_out: str | None = None
    if raw_paths is None and raw_digest is None:
        reasons.append(f"missing_field:{prefix}paths")
        return None, None
    if raw_paths is not None:
        if not isinstance(raw_paths, list) or not raw_paths:
            reasons.append(f"invalid_field:{prefix}paths")
        else:
            cleaned = [normalize_path(p) for p in raw_paths]
            if any(p is None for p in cleaned):
                reasons.append(f"invalid_field:{prefix}paths")
            else:
                paths_out = sorted({p for p in cleaned if p is not None})
    if raw_digest is not None:
        if not (isinstance(raw_digest, str) and _DIGEST_RE.fullmatch(raw_digest)):
            reasons.append(f"invalid_field:{prefix}paths_digest")
        else:
            digest_out = raw_digest
    if paths_out is not None:
        computed = paths_digest(paths_out)
        if digest_out is not None and digest_out != computed:
            reasons.append(f"digest_mismatch:{prefix}paths_digest")
        digest_out = computed
    return paths_out, digest_out


def _parse_ts(value: object) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return False
    return parsed.tzinfo is not None


def _checks_block(raw: object, reasons: list[str]) -> list[dict[str, Any]] | None:
    if raw is None:
        reasons.append("missing_field:checks")
        return None
    if not isinstance(raw, list) or not raw:
        reasons.append("invalid_field:checks")
        return None
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    ok = True
    for entry in raw:
        if not isinstance(entry, dict) or set(entry) - {"name", "run_id", "conclusion"}:
            ok = False
            continue
        name = entry.get("name")
        run_id = entry.get("run_id")
        conclusion = entry.get("conclusion")
        if isinstance(run_id, str) and _RUN_ID_RE.fullmatch(run_id):
            run_id = int(run_id)
        if (
            not isinstance(name, str)
            or not name.strip()
            or not _is_int(run_id, minimum=1)
            or not _is_one_of(conclusion, CHECK_CONCLUSIONS)
        ):
            ok = False
            continue
        name = name.strip()
        if name in seen:
            reasons.append(f"duplicate_check_name:{name}")
            ok = False
            continue
        seen.add(name)
        out.append({"name": name, "run_id": run_id, "conclusion": conclusion})
    if not ok:
        reasons.append("invalid_field:checks")
        return None
    return sorted(out, key=lambda c: c["name"])


def receipt_id_for(normalized: Mapping[str, Any]) -> str:
    """Content-derived receipt id: sha256 of the canonical body without the id."""
    body = {k: v for k, v in normalized.items() if k != "receipt_id"}
    text = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return "mr-" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


def validate_merge_receipt(raw: Any) -> tuple[bool, list[str], dict[str, Any] | None]:
    """Validate and normalize one merge receipt.

    Returns ``(ok, reasons, normalized_or_none)`` with stable reason codes, the
    same convention as ``validate_event``. Unknown fields are refused so nothing
    unvalidated is stored. ``receipt_id`` is always recomputed from content; a
    supplied one must match.
    """
    if not isinstance(raw, dict):
        return False, ["not_an_object"], None
    try:
        json.dumps(raw, ensure_ascii=False, sort_keys=True).encode("utf-8")
    except (TypeError, ValueError, RecursionError):
        return False, ["not_serializable"], None

    reasons: list[str] = []
    if raw.get("schema") != MERGE_RECEIPT_SCHEMA_VERSION:
        reasons.append("unsupported_schema")
    kind = raw.get("receipt_kind")
    if not _is_one_of(kind, RECEIPT_KINDS):
        reasons.append("invalid_field:receipt_kind")
    allowed = _BATCH_FIELDS if kind == "batch" else _SINGLE_FIELDS
    reasons.extend(f"unsupported_field:{key}" for key in sorted(set(raw) - allowed))

    for field in ("base_sha",) + (("combined_sha",) if kind == "batch" else ("head_sha",)):
        if field not in raw:
            reasons.append(f"missing_field:{field}")
        elif not _is_sha(raw[field]):
            reasons.append(f"invalid_field:{field}")

    lane = raw.get("lane")
    if "lane" not in raw:
        reasons.append("missing_field:lane")
    elif not _is_one_of(lane, LANES):
        reasons.append("invalid_field:lane")
    elif kind == "batch" and lane != "code":
        # Notes never get a batch check; a batch receipt is a code-lane object.
        reasons.append("invalid_field:lane")

    if "ts" not in raw:
        reasons.append("missing_field:ts")
    elif not _parse_ts(raw["ts"]):
        reasons.append("invalid_field:ts")

    actor = raw.get("actor")
    if "actor" not in raw:
        reasons.append("missing_field:actor")
    elif not _is_one_of(actor, ACTORS):
        reasons.append("invalid_field:actor")
    actor_id = raw.get("actor_id")
    if actor_id is not None and not (
        isinstance(actor_id, str) and _ACTOR_ID_RE.fullmatch(actor_id)
    ):
        reasons.append("invalid_field:actor_id")
    repo = raw.get("repo")
    if repo is not None and not (isinstance(repo, str) and _REPO_RE.fullmatch(repo)):
        reasons.append("invalid_field:repo")

    checks = _checks_block(raw.get("checks"), reasons)

    normalized: dict[str, Any] = {
        "schema": MERGE_RECEIPT_SCHEMA_VERSION,
        "receipt_kind": kind,
        "base_sha": raw.get("base_sha"),
        "lane": lane,
        "checks": checks,
        "ts": raw["ts"].strip() if isinstance(raw.get("ts"), str) else None,
        "actor": actor,
        "actor_id": actor_id,
        "repo": repo,
    }

    if kind == "batch":
        normalized["combined_sha"] = raw.get("combined_sha")
        members_raw = raw.get("members")
        members: list[dict[str, Any]] = []
        if not isinstance(members_raw, list) or len(members_raw) < 2:
            reasons.append("invalid_field:members")
        else:
            for index, member in enumerate(members_raw):
                prefix = f"members[{index}]."
                if not isinstance(member, dict):
                    reasons.append("invalid_field:members")
                    continue
                reasons.extend(
                    f"unsupported_field:{prefix}{key}"
                    for key in sorted(set(member) - _MEMBER_FIELDS)
                )
                if not _is_int(member.get("request"), minimum=1):
                    reasons.append(f"invalid_field:{prefix}request")
                if not _is_sha(member.get("head_sha")):
                    reasons.append(f"invalid_field:{prefix}head_sha")
                paths_out, digest_out = _paths_block(member, prefix, reasons)
                entry: dict[str, Any] = {
                    "request": member.get("request"),
                    "head_sha": member.get("head_sha"),
                    "paths": paths_out,
                    "paths_digest": digest_out,
                }
                members.append(entry)
            requests = [m["request"] for m in members]
            heads = [m["head_sha"] for m in members]
            if len(set(map(repr, requests))) != len(requests):
                reasons.append("duplicate_member:request")
            if len(set(map(repr, heads))) != len(heads):
                reasons.append("duplicate_member:head_sha")
            members.sort(key=lambda m: m["request"] if isinstance(m["request"], int) else 0)
        normalized["members"] = members
    else:
        if not _is_int(raw.get("request"), minimum=1):
            reasons.append(
                "missing_field:request" if "request" not in raw else "invalid_field:request"
            )
        normalized["request"] = raw.get("request")
        normalized["head_sha"] = raw.get("head_sha")
        paths_out, digest_out = _paths_block(raw, "", reasons)
        normalized["paths"] = paths_out
        normalized["paths_digest"] = digest_out

    if reasons:
        return False, reasons, None

    # Optional keys that were absent stay absent, so a replay round-trips.
    normalized = {k: v for k, v in normalized.items() if v is not None}
    supplied_id = raw.get("receipt_id")
    computed_id = receipt_id_for(normalized)
    if supplied_id is not None and supplied_id != computed_id:
        return False, ["receipt_id_mismatch"], None
    normalized["receipt_id"] = computed_id
    return True, [], normalized


def receipt_passed(normalized: Mapping[str, Any]) -> bool:
    """True only when every recorded check concluded ``success``."""
    checks = normalized.get("checks")
    return (
        isinstance(checks, list)
        and bool(checks)
        and all(isinstance(c, dict) and c.get("conclusion") == "success" for c in checks)
    )


# --------------------------------------------------------------------------- #
# Planner
# --------------------------------------------------------------------------- #


def _serial(reason: str, detail: str, requests: list[Any], **extra: Any) -> dict[str, Any]:
    return {
        "schema": MERGE_PLAN_SCHEMA_VERSION,
        "verdict": VERDICT_SERIAL,
        "reason": reason,
        "detail": detail,
        "requests": requests,
        "recheck": None,
        "shared_paths": extra.get("shared_paths", []),
        "on_failure": None,
        "failure_split": None,
    }


def _path_key(path: str) -> str:
    # macOS file systems fold case and normalize Unicode; treat those as the
    # same path rather than trust that the two spellings stay apart.
    return unicodedata.normalize("NFC", path).casefold()


def shared_paths(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Paths touched by more than one request, counting a directory and anything under it.

    ``a/b`` and ``a/b/c`` overlap (one is a file where the other needs a
    directory), and case/Unicode spellings of one path overlap.
    """
    owners: dict[str, dict[str, Any]] = {}
    for cand in candidates:
        for path in cand["paths"]:
            slot = owners.setdefault(_path_key(path), {"path": path, "requests": set()})
            slot["requests"].add(cand["request"])
    found: dict[str, dict[str, Any]] = {}
    for key, slot in owners.items():
        reqs = set(slot["requests"])
        parts = key.split("/")
        for depth in range(1, len(parts)):
            parent = owners.get("/".join(parts[:depth]))
            if parent is not None:
                reqs |= parent["requests"]
        if len(reqs) > 1:
            found[key] = {"path": slot["path"], "requests": sorted(reqs)}
    return sorted(found.values(), key=lambda s: s["path"])


def _candidate(raw: Any) -> tuple[dict[str, Any] | None, str | None]:
    """Normalize one planner input: a candidate or a full single receipt."""
    if not isinstance(raw, dict):
        return None, "not_an_object"
    if "schema" in raw:
        ok, reasons, normalized = validate_merge_receipt(raw)
        if not ok or normalized is None:
            return None, reasons[0]
        if normalized["receipt_kind"] != "single":
            return None, "batch_receipt_is_not_a_candidate"
        if normalized.get("paths") is None:
            return None, "paths_not_listed"
        passed = receipt_passed(normalized)
        return {
            "request": normalized["request"],
            "head_sha": normalized["head_sha"],
            "base_sha": normalized["base_sha"],
            "lane": normalized["lane"],
            "paths": normalized["paths"],
            "repo": normalized.get("repo"),
            "checks_passed": passed,
        }, None
    unknown = sorted(set(raw) - _CANDIDATE_FIELDS)
    if unknown:
        return None, f"unsupported_field:{unknown[0]}"
    repo = raw.get("repo")
    if repo is not None and not (isinstance(repo, str) and _REPO_RE.fullmatch(repo)):
        return None, "invalid_field:repo"
    if not _is_int(raw.get("request"), minimum=1):
        return None, "invalid_field:request"
    if not _is_sha(raw.get("head_sha")):
        return None, "invalid_field:head_sha"
    if not _is_one_of(raw.get("lane"), LANES):
        return None, "invalid_field:lane"
    base = raw.get("base_sha")
    if base is not None and not _is_sha(base):
        return None, "invalid_field:base_sha"
    if raw["lane"] == "code" and base is None:
        return None, "missing_field:base_sha"
    paths = raw.get("paths")
    if not isinstance(paths, list) or not paths:
        return None, "paths_not_listed"
    cleaned = [normalize_path(p) for p in paths]
    if any(p is None for p in cleaned):
        return None, "invalid_field:paths"
    return {
        "request": raw["request"],
        "head_sha": raw["head_sha"],
        "base_sha": base,
        "lane": raw["lane"],
        "paths": sorted({p for p in cleaned if p is not None}),
        "repo": repo,
        "checks_passed": True,
    }, None


def plan_merge(raw_candidates: Any, *, main_sha: str | None = None) -> dict[str, Any]:
    """Answer ``parallel`` / ``batch-check`` / ``serial`` for a set of requests.

    Pure and read-only: it compares declared touched paths and base commits and
    nothing else. Rules, in this order of precedence:

    * fewer than two requests, an unreadable input, an unsupported schema or
      field, requests that do not all name the same ``repo`` (or all omit it),
      a missing or unsafe path list, a duplicate request or head commit, a failed check, mixed lanes,
      or any shared path -> ``serial``;
    * all ``notes`` with no shared path -> ``parallel`` (no re-check);
    * all ``code`` with no shared path -> ``batch-check``: one combined check,
      one receipt for the combined commit id, and on failure split the members
      in half to find the cause. Disjoint files do not prove that code is
      independent, so code is never ``parallel``;
    * code must share one base commit (or equal ``main_sha`` when given),
      otherwise ``serial``: update the request, re-check, ask again. Notes are
      exempt from the base rule.

    Any doubt is ``serial``.
    """
    if main_sha is not None and not _is_sha(main_sha):
        return _serial("invalid_main_sha", "main_sha must be 40 lowercase hex characters", [])
    if not isinstance(raw_candidates, list):
        return _serial("not_a_list", "candidates must be a JSON list", [])

    candidates: list[dict[str, Any]] = []
    for index, raw in enumerate(raw_candidates):
        cand, err = _candidate(raw)
        if cand is None:
            label = raw.get("request") if isinstance(raw, dict) else index
            return _serial(f"invalid_candidate:{label}", str(err), [])
        candidates.append(cand)
    candidates.sort(key=lambda c: c["request"])
    requests = [c["request"] for c in candidates]

    if len(candidates) < 2:
        return _serial("fewer_than_two_requests", "nothing to merge in parallel", requests)
    # GitHub names are case-insensitive. One known and one unknown is also a doubt.
    if len({c["repo"].casefold() if c["repo"] else None for c in candidates}) != 1:
        return _serial("repo_differs", "requests do not all name the same repository", requests)
    if len(set(requests)) != len(requests):
        return _serial("duplicate_request", "the same request is listed twice", requests)
    if len({c["head_sha"] for c in candidates}) != len(candidates):
        return _serial("duplicate_head_sha", "two requests share one head commit", requests)
    failed = [c["request"] for c in candidates if not c["checks_passed"]]
    if failed:
        return _serial(
            "checks_not_passed", f"requests with a non-success check: {failed}", requests
        )
    lanes = {c["lane"] for c in candidates}
    if len(lanes) != 1:
        return _serial(
            "mixed_lanes", "notes and code in one set; ask for each lane separately", requests
        )
    lane = next(iter(lanes))

    shared = shared_paths(candidates)
    if shared:
        return _serial(
            "shared_paths",
            f"{len(shared)} path(s) touched by more than one request",
            requests,
            shared_paths=shared,
        )

    if lane == "notes":
        return {
            "schema": MERGE_PLAN_SCHEMA_VERSION,
            "verdict": VERDICT_PARALLEL,
            "reason": "notes_disjoint",
            "detail": "notes lane, no shared paths: merge without a re-check",
            "requests": requests,
            "recheck": False,
            "shared_paths": [],
            "on_failure": None,
            "failure_split": None,
        }

    bases = {c["base_sha"] for c in candidates}
    if main_sha is not None:
        stale = [c["request"] for c in candidates if c["base_sha"] != main_sha]
        if stale:
            return _serial(
                "code_not_up_to_date",
                f"code requests not based on current main: {stale}; update, re-check, ask again",
                requests,
            )
    elif len(bases) != 1:
        return _serial(
            "base_differs",
            "code requests were checked against different base commits",
            requests,
        )

    middle = (len(requests) + 1) // 2
    return {
        "schema": MERGE_PLAN_SCHEMA_VERSION,
        "verdict": VERDICT_BATCH_CHECK,
        "reason": "code_disjoint",
        "detail": (
            "code lane, no shared paths: run one combined check and record one "
            "batch receipt for the combined commit id before merging"
        ),
        "requests": requests,
        "recheck": True,
        "shared_paths": [],
        "on_failure": "split_in_half",
        "failure_split": [requests[:middle], requests[middle:]],
    }


# --------------------------------------------------------------------------- #
# Ledger
# --------------------------------------------------------------------------- #

RECEIPT_NEW = "new"
RECEIPT_DUPLICATE = "duplicate"  # same id, same payload -> already recorded
RECEIPT_UNOBSERVED = "unobserved"  # ledger unreadable -> cannot tell


def check_receipt_id(root: Path, normalized: Mapping[str, Any]) -> str:
    """Classify *normalized* against stored rows sharing its ``receipt_id``.

    Uses the same reading of the ledger as ``latest_single_receipts``: if any row
    is not a valid stored receipt, that row may be this receipt, so uniqueness is
    unproven and the answer is ``unobserved``. The id is derived from the content,
    so two valid rows with one id are the same receipt.
    """
    rows, intact = _scan_merge_receipts(root)
    if not intact:
        return RECEIPT_UNOBSERVED
    wanted = normalized.get("receipt_id")
    return RECEIPT_DUPLICATE if any(r["receipt_id"] == wanted for r in rows) else RECEIPT_NEW


def _open_ledger(root: Path, flags: int, *, create_parents: bool = False) -> BinaryIO:
    """Open the ledger without leaving *root*, and refuse anything but a regular file.

    A checkout can ship ``.hyodo`` or the ledger as a link to a file elsewhere, or
    as a pipe that would block forever.
    """
    fd = open_workspace_file(
        root,
        MERGE_RECEIPTS_RELATIVE_PATH,
        flags | getattr(os, "O_NONBLOCK", 0),
        create_parents=create_parents,
    )
    try:
        info = os.fstat(fd)
        # A second hard link is another name, maybe outside root, for the same bytes and mode.
        if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
            raise OSError(errno.EINVAL, "the merge receipt ledger is not one regular file")
        return os.fdopen(fd, "r+b" if flags & os.O_RDWR else "rb")
    except BaseException:
        os.close(fd)
        raise


def append_merge_receipt(root: Path, raw: Any) -> tuple[bool, str]:
    """Validate and append one receipt. Returns ``(recorded, receipt_id_or_reason)``.

    The normalized form is stored. Replaying a receipt is a no-op that reports
    success. File mode is pinned to ``0o600``. Never raises.
    """
    ok, reasons, normalized = validate_merge_receipt(raw)
    if not ok or normalized is None:
        return False, ",".join(reasons)
    verdict = check_receipt_id(root, normalized)
    if verdict == RECEIPT_DUPLICATE:
        return True, normalized["receipt_id"]
    if verdict != RECEIPT_NEW:
        return False, f"ledger_{verdict}"
    row = json.dumps(normalized, sort_keys=True, ensure_ascii=False)
    try:
        flags = os.O_RDWR | os.O_APPEND | os.O_CREAT
        with _open_ledger(root, flags, create_parents=True) as handle:
            size = handle.seek(0, os.SEEK_END)
            handle.seek(max(size - 1, 0))
            handle.write((row_separator(handle.read(1)) + row + "\n").encode("utf-8"))
            os.fchmod(handle.fileno(), 0o600)
    except OSError:
        return False, "ledger_unwritable"
    return True, normalized["receipt_id"]


def read_merge_receipts(root: Path) -> list[dict[str, Any]]:
    """Read stored receipts, re-validating each row and skipping any that fail.

    A row that no longer validates is not evidence, so it is dropped rather
    than trusted because it happens to be in the file. Use
    ``merge_receipt_ledger_intact`` to learn whether anything was dropped.
    """
    return _scan_merge_receipts(root)[0]


def merge_receipt_ledger_intact(root: Path) -> bool:
    """False when the ledger, or any row in it, cannot be read as a valid receipt.

    A missing ledger is intact: nothing has been recorded yet.
    """
    return _scan_merge_receipts(root)[1]


def _scan_merge_receipts(root: Path) -> tuple[list[dict[str, Any]], bool]:
    rows: list[dict[str, Any]] = []
    intact = True
    try:
        with _open_ledger(root, os.O_RDONLY) as handle:
            text = handle.read().decode("utf-8")
    except FileNotFoundError:
        return rows, True
    except (OSError, UnicodeDecodeError):
        return rows, False
    for line in text.split("\n"):
        if not line.strip():
            continue
        try:
            parsed = parse_json(line)
        except ValueError:
            intact = False
            continue
        ok, _reasons, normalized = validate_merge_receipt(parsed)
        if ok and normalized is not None and isinstance(parsed.get("receipt_id"), str):
            rows.append(normalized)
        else:
            intact = False
    return rows, intact


UNRESOLVED_REPO = "repo_differs"  # receipts from more than one repository
UNRESOLVED_TIE = "latest_receipt_tied"  # different receipts share the newest time


def _resolve_single_receipts(
    root: Path, requests: Iterable[int]
) -> tuple[dict[int, dict[str, Any]], dict[int, str]]:
    stored, intact = _scan_merge_receipts(root)
    by_request: dict[int, dict[str, dict[str, Any]]] = {}
    for row in stored:
        if intact and row["receipt_kind"] == "single":
            by_request.setdefault(row["request"], {})[row["receipt_id"]] = row
    found: dict[int, dict[str, Any]] = {}
    unresolved: dict[int, str] = {}
    for number in requests:
        rows = list(by_request.get(number, {}).values())
        if not rows:
            continue
        newest = max(_ts_key(row["ts"]) for row in rows)
        latest = [row for row in rows if _ts_key(row["ts"]) == newest]
        if len({str(row.get("repo")).casefold() for row in rows}) > 1:
            unresolved[number] = UNRESOLVED_REPO
        elif len(latest) > 1:
            unresolved[number] = UNRESOLVED_TIE
        else:
            found[number] = latest[0]
    return found, unresolved


def unresolved_requests(root: Path, requests: Iterable[int]) -> dict[int, str]:
    """Requests that have receipts, but none that is certainly the latest, with the reason.

    A number alone does not name the repository, and the order of rows in the file
    does not say which of two receipts with one ``ts`` is newer.
    """
    return _resolve_single_receipts(root, requests)[1]


def latest_single_receipts(
    root: Path, requests: Iterable[int]
) -> tuple[list[dict[str, Any]], list[int]]:
    """Latest single receipt per request number (by ``ts``), plus requests with none.

    If the ledger is not intact, no receipt is called the latest: the row that
    cannot be read may be a newer one. Every request is then returned as missing.
    Requests in :func:`unresolved_requests` are returned as missing too.
    """
    wanted = list(requests)
    found, _unresolved = _resolve_single_receipts(root, wanted)
    return [found[n] for n in wanted if n in found], [n for n in wanted if n not in found]


def _ts_key(ts: str) -> datetime:
    text = ts[:-1] + "+00:00" if ts.endswith(("Z", "z")) else ts
    return datetime.fromisoformat(text)


# --------------------------------------------------------------------------- #
# Head check: receipt commit == the pull request's latest commit
# --------------------------------------------------------------------------- #

HEAD_CHECK_SCHEMA_VERSION = "hyodo.merge-head-check/v1"
HEAD_MATCH = "match"
HEAD_STALE = "stale"
HEAD_UNOBSERVED = "unobserved"
HEAD_INVALID = "invalid"


def _observed_sha(value: object) -> str | None:
    """A full 40-hex commit id read from *value*, or ``None`` when it is not one."""
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    return text if _SHA_RE.fullmatch(text) else None


def _observed_for(observed: object, request: int, *, single: bool) -> object:
    """Pick the observed head for *request*: a mapping by number; a bare id only for a single."""
    if isinstance(observed, Mapping):
        if request in observed:
            return observed[request]
        return observed.get(str(request))
    return observed if single else None


def verify_receipt_head(receipt: Any, observed: Any) -> dict[str, Any]:
    """Does the receipt name the commit the pull request has *now*?

    A receipt records one exact ``head_sha``. A commit pushed after it makes the
    receipt describe something other than what would merge, so this compares
    each receipted head with the pull request's latest commit, which the
    *caller* observed (HyoDo makes no network call).

    ``observed`` is a mapping ``{request number: commit id}``; for a single
    receipt a bare commit id is also accepted. Verdicts:

    * ``match`` -- every receipted head equals the observed head;
    * ``stale`` -- at least one differs (wins over ``unobserved``);
    * ``unobserved`` -- no differing head, but at least one observed head is
      missing or is not a full 40-hex commit id (an abbreviation is not a match);
    * ``invalid`` -- the receipt itself does not validate.

    A match is not approval: it says only that the record is about this commit.
    Failed checks do not change the verdict; ``all_checks_passed`` reports them
    separately.
    """
    ok, reasons, normalized = validate_merge_receipt(receipt)
    base: dict[str, Any] = {
        "schema": HEAD_CHECK_SCHEMA_VERSION,
        "verdict": HEAD_INVALID,
        "reasons": list(reasons),
        "receipt_id": None,
        "all_checks_passed": False,
        "members": [],
    }
    if not ok or normalized is None:
        return base

    if normalized["receipt_kind"] == "batch":
        pairs = [(m["request"], m["head_sha"]) for m in normalized["members"]]
    else:
        pairs = [(normalized["request"], normalized["head_sha"])]

    members: list[dict[str, Any]] = []
    stale: list[str] = []
    missing: list[str] = []
    for request, receipt_head in pairs:
        pr_head = _observed_sha(
            _observed_for(observed, request, single=normalized["receipt_kind"] == "single")
        )
        if pr_head is None:
            verdict = HEAD_UNOBSERVED
            missing.append(f"pr_head_unobserved:{request}")
        elif pr_head == receipt_head:
            verdict = HEAD_MATCH
        else:
            verdict = HEAD_STALE
            stale.append(f"head_mismatch:{request}")
        members.append(
            {
                "request": request,
                "receipt_head": receipt_head,
                "pr_head": pr_head,
                "verdict": verdict,
            }
        )

    base.update(
        verdict=HEAD_STALE if stale else HEAD_UNOBSERVED if missing else HEAD_MATCH,
        reasons=[*stale, *missing],
        receipt_id=normalized["receipt_id"],
        all_checks_passed=receipt_passed(normalized),
        members=members,
    )
    return base


__all__ = [
    "ACTORS",
    "CHECK_CONCLUSIONS",
    "HEAD_CHECK_SCHEMA_VERSION",
    "HEAD_INVALID",
    "HEAD_MATCH",
    "HEAD_STALE",
    "HEAD_UNOBSERVED",
    "LANES",
    "MERGE_PLAN_SCHEMA_VERSION",
    "MERGE_RECEIPTS_RELATIVE_PATH",
    "MERGE_RECEIPT_SCHEMA_VERSION",
    "VERDICT_BATCH_CHECK",
    "VERDICT_PARALLEL",
    "VERDICT_SERIAL",
    "append_merge_receipt",
    "latest_single_receipts",
    "merge_receipt_ledger_intact",
    "normalize_path",
    "paths_digest",
    "plan_merge",
    "read_merge_receipts",
    "receipt_id_for",
    "receipt_passed",
    "shared_paths",
    "unresolved_requests",
    "validate_merge_receipt",
    "verify_receipt_head",
]
