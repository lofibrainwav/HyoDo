"""Phase 2.1 — Lifecycle Manager (`add`, `enable`, `disable`, `update`, `rollback`, `remove`, `doctor`, `discover`, `hosts`).

Manages module installation, granular sub-skill activation with automatic
dependency resolution, conflict detection, atomic update with rollback
snapshots, hook/permission cleanup on removal, mid-run/concurrent locking,
generic external skill discovery, and host integration verification.
"""

from __future__ import annotations

import ast
import contextlib
import fcntl
import hashlib
import json
import os
import socket
import subprocess
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from adapters.agent_skills import (
    detect_repo_license,
    detect_repo_version,
    discover_skill_files,
    load_agent_skills_module,
)
from adapters.claude_plugin import load_claude_plugin_module
from adapters.external_evaluator import load_external_evaluator_module

from factory.contracts import ModuleRecord, utc_now_iso
from factory.registry import (
    ACTIVE_HOOKS_REL,
    LIFECYCLE_FLOCK_REL,
    REGISTRY_TOML_REL,
    RUN_LOCK_REL,
    SNAPSHOTS_DIR_REL,
    _atomic_write_text,
    _render_registry_toml,
    compare_module_origin,
    compute_module_tree_digest,
    load_registry_state,
    observe_module_origin,
    recorded_upstream_state,
    save_registry_state,
    verify_lock_integrity,
)
from hyodo.connect import plan_target as plan_connect_target
from hyodo.mcp_config import ALL_HOSTS as MCP_ALL_HOSTS
from hyodo.mcp_config import plan_host as plan_mcp_host

# Doctor warnings about provenance that could not be observed. They make the
# doctor status UNOBSERVED but do not degrade the module's skills for routing.
PROVENANCE_UNOBSERVED_PREFIXES = (
    "module_origin_unrecorded:",
    "module_tree_unbindable:",
    "module_upstream_unrecorded:",
)

# Evidence-axis warnings say a record is stale or missing, not that a skill is
# defective; gap analysis must not read them as degraded skills.
EVIDENCE_AXIS_WARNING_PREFIXES = (
    "execution_evidence_stale:",
    "execution_claim_uncorroborated:",
    "agent_ledger_unreadable",
    "verification_evidence_invalidated:",
    "host_copy_absent:",
    "host_copy_shadowed:",
    "host_root_unreadable:",
    "orchestration_observations_unreadable",
    "trust_state_unverifiable:",
    "module_source_missing:",
)

# What `doctor`'s overall `status` covers. Every other axis is reported per
# module/skill under `axes` and never raises the status to HEALTHY.
DOCTOR_STATUS_SCOPE = (
    "registry state, content integrity, recorded upstream origin, and (only when "
    "--host-skill-root is given) host copies that differ from the registered content; "
    "install, host connection, execution, independent verification, usefulness and "
    "trust are separate axes"
)
TRUST_STATE_FILE_REL = RUN_LOCK_REL.parent / "trust_state.json"
_EXECUTION_FAILED_STATES = ("failed", "blocked", "rolled_back")

# Pre-activation flags of each running `--selective` run (one file per run id),
# removed after that run's restore.
SELECTIVE_PENDING_DIR_REL = RUN_LOCK_REL.parent / "selective_pending"
# Per-run records of skill process groups. Outside `.hyodo/factory/` because a
# record is written while a skill runs and that directory must not change then.
RUN_STATE_DIR_REL = Path(".hyodo") / "factory-run-state"
# Receipts of stale run locks that were removed after their owner was proven gone.
LOCK_RECOVERIES_REL = RUN_LOCK_REL.parent / "lock_recoveries.jsonl"
# Upper bound on waiting for the lifecycle lock (overridable per process with
# HYODO_FACTORY_LOCK_TIMEOUT_S).
LIFECYCLE_LOCK_TIMEOUT_S = 30.0


def _lifecycle_lock_timeout_s() -> float:
    raw = os.environ.get("HYODO_FACTORY_LOCK_TIMEOUT_S", "").strip()
    try:
        return max(0.0, float(raw)) if raw else LIFECYCLE_LOCK_TIMEOUT_S
    except ValueError:
        return LIFECYCLE_LOCK_TIMEOUT_S


@contextlib.contextmanager
def _lifecycle_flock(workspace_root: Path) -> Iterator[None]:
    """Acquire the exclusive lifecycle lock, retrying for a bounded time.

    A process that holds the lock indefinitely (for example a skill that left
    its process group) must not stall every run: after the timeout
    (`HYODO_FACTORY_LOCK_TIMEOUT_S`, default 30 s) this fails with
    `LIFECYCLE_LOCK_BUSY` instead of waiting forever.
    """
    flock_path = workspace_root / LIFECYCLE_FLOCK_REL
    flock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(flock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        timeout = _lifecycle_lock_timeout_s()
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise RuntimeError(
                        f"LIFECYCLE_LOCK_BUSY: another process has held {LIFECYCLE_FLOCK_REL} "
                        f"for more than {timeout:g}s. Inspect it with `lsof {flock_path}`; "
                        "set HYODO_FACTORY_LOCK_TIMEOUT_S to wait longer."
                    ) from None
                time.sleep(0.05)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


STALE_LOCK_RECOVERY_HINT = (
    "python examples/factory-loop/hyodo_factory.py --root <workspace> recover-stale-lock"
)


def _parse_proc_stat_state_and_pgrp(stat_text: str) -> tuple[str, int] | None:
    """Return `(state, pgrp)` from a Linux `/proc/<pid>/stat` payload."""
    _, sep, after = stat_text.rpartition(") ")
    if not sep:
        return None
    fields = after.split()
    if len(fields) < 3:
        return None
    try:
        return fields[0], int(fields[2])
    except ValueError:
        return None


def _proc_zombie_has_live_threads(pid: str | int) -> bool:
    """True when `/proc/<pid>` is `Z` only because its main thread exited.

    A main thread that calls `pthread_exit` leaves the process listed as `Z`
    while other threads keep running. Unreadable or unparseable status counts
    as live threads (fail closed).
    """
    try:
        status = Path(f"/proc/{pid}/status").read_text(encoding="utf-8")
    except FileNotFoundError:
        return False
    except OSError:
        return True
    for line in status.splitlines():
        if line.startswith("Threads:"):
            try:
                return int(line.split()[1]) > 1
            except (IndexError, ValueError):
                return True
    return True


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # it exists, owned by someone else
    proc_stat = Path(f"/proc/{pid}/stat")
    if Path("/proc/self/stat").is_file():
        try:
            parsed = _parse_proc_stat_state_and_pgrp(proc_stat.read_text(encoding="utf-8"))
        except FileNotFoundError:
            # os.kill just found it: a missing entry means this /proc belongs to
            # another PID namespace, or the process exited in between. Ask again.
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return False
            except PermissionError:
                return True
            return True
        except OSError:
            return True
        if parsed is None or parsed[0] not in ("Z", "X"):
            return True
        return _proc_zombie_has_live_threads(pid)
    try:
        res = subprocess.run(
            ["ps", "-o", "stat=", "-p", str(pid)],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return True
    if res.returncode != 0:
        return True
    stat = res.stdout.strip()
    return not stat.startswith(("Z", "X"))


def _process_group_state(pgid: int) -> str:
    """`ALIVE`, `GONE`, or `INVALID` for a recorded skill process group.

    A skill's group is created by this harness for a process of the same user,
    so pgid <= 1, the checking process's own group or session, or a group this
    user may not signal (EPERM) cannot be one of them: such an entry is a
    forged or corrupt record, never evidence that a skill is alive.

    Unreaped `<defunct>` zombie processes (`Z`/`X`) also pass `os.killpg(pgid, 0)`
    in containers whose PID 1 does not reap orphaned children; a group whose
    members are all dead zombies is reported as `GONE` only when the scan saw
    no unreadable or unparseable entries, and fails closed as `ALIVE` otherwise.
    """
    if pgid <= 1 or pgid in (os.getpgrp(), os.getsid(0)):
        return "INVALID"
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return "GONE"
    except PermissionError:
        # macOS answers EPERM for a group whose only members are unreaped zombies,
        # as well as for another user's group. Only a clean scan that sees nothing
        # but zombies in the group makes it GONE; anything else stays INVALID.
        return "GONE" if _ps_group_scan(pgid) == "GONE" else "INVALID"

    if Path("/proc/self/stat").is_file():
        # A member that forks and exits between listing and reading could leave
        # one scan seeing only zombies; GONE needs two scans that agree.
        first = _proc_group_scan(pgid)
        return first if first != "GONE" else _proc_group_scan(pgid)
    return _ps_group_scan(pgid)


def _proc_group_scan(pgid: int) -> str:
    """One `/proc` scan of a group: `ALIVE`, `GONE`, or `INVALID` (EPERM)."""
    saw_zombie = False
    saw_uncertain = False
    try:
        proc_entries = list(Path("/proc").iterdir())
    except OSError:
        return "ALIVE"
    for entry in proc_entries:
        if not entry.name.isdigit():
            continue
        try:
            stat_text = (entry / "stat").read_text(encoding="utf-8")
        except FileNotFoundError:
            continue
        except OSError:
            saw_uncertain = True
            continue
        parsed = _parse_proc_stat_state_and_pgrp(stat_text)
        if parsed is None:
            saw_uncertain = True
            continue
        state, pgrp = parsed
        if pgrp != pgid:
            continue
        if state not in ("Z", "X") or _proc_zombie_has_live_threads(entry.name):
            return "ALIVE"
        saw_zombie = True
    if saw_zombie and not saw_uncertain:
        return "GONE"
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return "GONE"
    except PermissionError:
        return "INVALID"
    return "ALIVE"


def _ps_group_scan(pgid: int) -> str:
    """`GONE` only when `ps` lists the group and every member is a zombie.

    Any failure, timeout, unparseable line or live member answers `ALIVE`
    (fail closed); a group `ps` does not list at all is also `ALIVE` here,
    because `os.killpg` just said it exists.
    """
    try:
        res = subprocess.run(
            ["ps", "-A", "-o", "pgid=,stat="],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return "ALIVE"
    if res.returncode != 0:
        return "ALIVE"
    saw_zombie = False
    saw_uncertain = False
    for line in res.stdout.splitlines():
        if not line.strip():
            continue
        parts = line.split()
        if len(parts) < 2:
            saw_uncertain = True
            continue
        try:
            line_pgid = int(parts[0])
        except ValueError:
            saw_uncertain = True
            continue
        if line_pgid != pgid:
            continue
        if not parts[1].startswith(("Z", "X")):
            return "ALIVE"
        saw_zombie = True
    return "GONE" if (saw_zombie and not saw_uncertain) else "ALIVE"


def _process_group_alive(pgid: int) -> bool:
    return _process_group_state(pgid) == "ALIVE"


def _run_key(run_id: str) -> str:
    """A filename-safe key for one run id (the run id itself is stored inside)."""
    return hashlib.sha256(run_id.encode("utf-8")).hexdigest()[:24]


def _process_groups_path(workspace_root: Path, run_id: str) -> Path:
    return workspace_root / RUN_STATE_DIR_REL / f"{_run_key(run_id)}.process_groups.json"


def process_groups_record_rel(run_id: str) -> str:
    """The workspace-relative path of a run's process-group record."""
    return (RUN_STATE_DIR_REL / f"{_run_key(run_id)}.process_groups.json").as_posix()


def write_skill_process_groups(workspace_root: Path, run_id: str, pgids: list[int]) -> bytes:
    """Write the run's full list of skill process groups and return the bytes written.

    The caller keeps the authoritative list in memory and always writes all of
    it, so whatever a skill put in the file is never read back and merged.
    """
    data = (json.dumps({"run_id": run_id, "pgids": list(pgids)}) + "\n").encode("utf-8")
    _atomic_write_text(_process_groups_path(workspace_root, run_id), data.decode("utf-8"))
    return data


def recorded_process_groups(workspace_root: Path, run_id: str) -> list[int] | None:
    """The process groups a run recorded; `None` when the record is unreadable or malformed."""
    path = _process_groups_path(workspace_root, run_id)
    if not path.exists() and not path.is_symlink():
        return []
    try:
        if path.is_symlink() or not path.is_file():
            return None
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or raw.get("run_id") != run_id:
            return None
        pgids = raw.get("pgids")
        if not isinstance(pgids, list) or any(type(g) is not int for g in pgids):
            return None
        return list(pgids)
    except (OSError, ValueError, TypeError):
        return None


def clear_skill_process_groups(workspace_root: Path, run_id: str) -> None:
    with contextlib.suppress(FileNotFoundError):
        _process_groups_path(workspace_root, run_id).unlink()


def run_lock_status(workspace_root: Path) -> dict[str, Any] | None:
    """Describe `.hyodo/factory/run.lock`: `None` when absent, else its owner and state.

    `state` is `STALE` only when the owner is provably gone: the lock names this
    host, its pid no longer exists, and no process group the run recorded for
    its skills still has a member. `ORPHANED_SKILLS` means the owner is gone but
    a recorded skill process group is still running. `UNKNOWN` (never assumed
    stale) covers a lock from another host or without a pid
    (`unknown_reason: owner_unverifiable`), an unreadable lock
    (`lock_unreadable`), and an unreadable or invalid process-group record
    (`process_group_record_invalid`, e.g. pgid 1). `LIVE` means the pid exists
    (a reused pid also reads as live; that errs on the side of not touching it).

    The process-group record can be written by any same-user process: erasing
    it can make a lock look STALE while skills still run, and forging it can
    block recovery. See `recover_stale_run_lock(discard_process_group_record=...)`.
    """
    lock_file = workspace_root / RUN_LOCK_REL
    if not lock_file.exists():
        return None
    base: dict[str, Any] = {
        "run_id": None,
        "pid": None,
        "host": None,
        "owner_gone": False,
        "alive_process_groups": [],
        "invalid_process_groups": [],
        "unknown_reason": None,
        "lock_text": None,
    }
    try:
        raw_text = lock_file.read_text(encoding="utf-8")
        held = json.loads(raw_text)
    except (OSError, json.JSONDecodeError):
        raw_text, held = None, None
    base["lock_text"] = raw_text
    if not isinstance(held, dict):
        return {**base, "state": "UNKNOWN", "unknown_reason": "lock_unreadable"}
    pid = held.get("pid")
    host = held.get("host")
    run_id = held.get("run_id")
    base.update(run_id=run_id, pid=pid, host=host)
    if type(pid) is not int or pid <= 0 or host != socket.gethostname():
        return {**base, "state": "UNKNOWN", "unknown_reason": "owner_unverifiable"}
    if _pid_alive(pid):
        return {**base, "state": "LIVE"}
    base["owner_gone"] = True
    groups = recorded_process_groups(workspace_root, str(run_id))
    if groups is None:
        return {**base, "state": "UNKNOWN", "unknown_reason": "process_group_record_invalid"}
    states = {g: _process_group_state(g) for g in groups}
    invalid = [g for g, st in states.items() if st == "INVALID"]
    alive = [g for g, st in states.items() if st == "ALIVE"]
    base.update(alive_process_groups=alive, invalid_process_groups=invalid)
    if invalid:
        return {**base, "state": "UNKNOWN", "unknown_reason": "process_group_record_invalid"}
    return {**base, "state": "ORPHANED_SKILLS" if alive else "STALE"}


_INSPECT_HINT = "ps -A -o pid,pgid,command"


def _lock_held_message(workspace_root: Path, prefix: str) -> str:
    status = run_lock_status(workspace_root) or {}
    if status.get("state") == "STALE":
        return (
            f"STALE_RUN_LOCK:{status.get('pid')}: {RUN_LOCK_REL} was left by run "
            f"{status.get('run_id')!r}, whose process no longer exists on this host. "
            f"Recover with: {STALE_LOCK_RECOVERY_HINT}"
        )
    if status.get("state") == "ORPHANED_SKILLS":
        groups = ",".join(str(g) for g in status.get("alive_process_groups", []))
        return (
            f"ORPHANED_SKILL_PROCESSES:{status.get('pid')}: the run {status.get('run_id')!r} "
            f"that holds {RUN_LOCK_REL} is gone, but process groups {groups} from its record "
            f"are still running. Inspect them with `{_INSPECT_HINT}` (PGID column), then "
            f"stop them yourself if they are this run's skills; then: {STALE_LOCK_RECOVERY_HINT}"
        )
    if status.get("unknown_reason") == "process_group_record_invalid":
        return (
            f"RUN_STATE_RECORD_INVALID:{status.get('pid')}: the run {status.get('run_id')!r} "
            f"that holds {RUN_LOCK_REL} is gone, but its process-group record is unreadable "
            f"or names groups no skill can have ({status.get('invalid_process_groups')}). "
            f"Inspect with `{_INSPECT_HINT}`; after inspection: "
            f"{STALE_LOCK_RECOVERY_HINT} --discard-process-group-record"
        )
    return f"{prefix}: {RUN_LOCK_REL} is held by run {status.get('run_id')!r} (pid {status.get('pid')})"


def _run_lock_owned_by(workspace_root: Path, owner_run_id: str | None) -> bool:
    if owner_run_id is None:
        return False
    try:
        held = json.loads((workspace_root / RUN_LOCK_REL).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return (
        isinstance(held, dict)
        and held.get("run_id") == owner_run_id
        and held.get("pid") == os.getpid()
    )


def _check_not_mid_run(workspace_root: Path, owner_run_id: str | None = None) -> None:
    """Refuse lifecycle mutations while a task run lock is active (Acceptance Gate #9).

    The run that holds the lock (same `run_id` and process) may still apply its
    own task-scoped activation and restore it; nobody else may.
    """
    run_lock = workspace_root / RUN_LOCK_REL
    if run_lock.exists() and not _run_lock_owned_by(workspace_root, owner_run_id):
        raise RuntimeError(
            _lock_held_message(
                workspace_root,
                "MID_RUN_SKILL_MUTATION_FORBIDDEN: cannot add, remove, update, or toggle "
                "skills while a run is active",
            )
        )


def acquire_run_lock(workspace_root: Path, run_id: str) -> Path:
    """Atomically acquire `.hyodo/factory/run.lock` and verify lock integrity.

    The lock is created under the lifecycle lock, so it can never be taken in
    the middle of `recover_stale_run_lock`. A lock whose owner is provably gone
    is reported as `STALE_RUN_LOCK:<pid>` with the recovery command; it is never
    removed silently.
    """
    problems = verify_lock_integrity(workspace_root)
    if problems:
        raise RuntimeError(f"MID_RUN_SKILL_DRIFT: {problems}")
    lock_file = workspace_root / RUN_LOCK_REL
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    with _lifecycle_flock(workspace_root):
        try:
            fd = os.open(lock_file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError as exc:
            raise RuntimeError(
                _lock_held_message(
                    workspace_root,
                    "CONCURRENT_RUN_LOCK_HELD: another factory run already holds it",
                )
            ) from exc
        try:
            payload = {"run_id": run_id, "pid": os.getpid(), "host": socket.gethostname()}
            os.write(fd, (json.dumps(payload) + "\n").encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)
    return lock_file


def release_run_lock(workspace_root: Path) -> None:
    """Release `.hyodo/factory/run.lock`."""
    lock_file = workspace_root / RUN_LOCK_REL
    if lock_file.exists():
        with contextlib.suppress(FileNotFoundError):
            lock_file.unlink()


def _pending_path(workspace_root: Path, run_id: str) -> Path:
    return workspace_root / SELECTIVE_PENDING_DIR_REL / f"{_run_key(run_id)}.json"


def save_pending_selective_restore(
    workspace_root: Path, run_id: str, snapshot: ActivationSnapshot
) -> None:
    """Persist the pre-activation flags so a killed selective run can still be undone.

    One file per run id: a run can only ever load or clear its own record.
    """
    payload = {
        "run_id": run_id,
        "snapshot": {mod: [enabled, flags] for mod, (enabled, flags) in snapshot.items()},
    }
    _atomic_write_text(
        _pending_path(workspace_root, run_id), json.dumps(payload, sort_keys=True) + "\n"
    )


def clear_pending_selective_restore(workspace_root: Path, run_id: str) -> None:
    with contextlib.suppress(FileNotFoundError):
        _pending_path(workspace_root, run_id).unlink()


def load_pending_selective_restore(workspace_root: Path, run_id: str) -> ActivationSnapshot | None:
    """The flags saved for *run_id*; `None` when that run left no (readable) record."""
    path = _pending_path(workspace_root, run_id)
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if raw.get("run_id") != run_id:
            return None
        return {
            str(mod): (bool(pair[0]), {str(k): bool(v) for k, v in dict(pair[1]).items()})
            for mod, pair in dict(raw["snapshot"]).items()
        }
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError):
        return None


def pending_selective_runs(workspace_root: Path) -> list[str]:
    """Run ids that saved pre-activation flags and have not restored them yet."""
    folder = workspace_root / SELECTIVE_PENDING_DIR_REL
    if not folder.is_dir():
        return []
    run_ids: list[str] = []
    for path in sorted(folder.glob("*.json")):
        with contextlib.suppress(OSError, ValueError, AttributeError):
            run_id = json.loads(path.read_text(encoding="utf-8")).get("run_id")
            if isinstance(run_id, str):
                run_ids.append(run_id)
    return run_ids


def recover_stale_run_lock(
    workspace_root: Path, *, discard_process_group_record: bool = False
) -> dict[str, Any]:
    """Remove a run lock only when its owner is provably gone, and record that it did.

    Everything happens under the lifecycle lock (which `acquire_run_lock` also
    takes), in this order: confirm the lock is still the same stale lock and
    that none of the run's recorded skill process groups is running, restore
    the flags that run's `--selective` activation left, clear that run's own
    pending record, write a receipt to `.hyodo/factory/lock_recoveries.jsonl`,
    and remove the lock last.

    The process-group record is writable by any same-user process. When the
    owner pid is gone on this host but the record is unreadable, invalid, or
    names groups the operator has inspected and found not to be this run's
    skills, `discard_process_group_record=True` (CLI:
    `--discard-process-group-record`) ignores it. That is an operator decision:
    the receipt records it with the discarded record's content. It is never
    applied automatically.
    """
    with _lifecycle_flock(workspace_root):
        status = run_lock_status(workspace_root)
        if status is None:
            raise RuntimeError("NO_RUN_LOCK: nothing to recover")
        discarded_record: str | None = None
        discardable = status["owner_gone"] and (
            status["state"] == "ORPHANED_SKILLS"
            or status["unknown_reason"] == "process_group_record_invalid"
        )
        if discard_process_group_record and discardable:
            record = workspace_root / process_groups_record_rel(str(status["run_id"]))
            discarded_record = "<missing>"
            with contextlib.suppress(OSError):
                discarded_record = record.read_text(encoding="utf-8", errors="replace")
        elif status["state"] != "STALE":
            detail = ""
            if status["alive_process_groups"]:
                groups = ",".join(str(g) for g in status["alive_process_groups"])
                detail = (
                    f"; process groups from its record still running: {groups} "
                    f"(inspect with `{_INSPECT_HINT}`)"
                )
            if status["unknown_reason"]:
                detail += f"; {status['unknown_reason']}"
            if discardable:
                detail += "; after inspecting, --discard-process-group-record ignores the record"
            raise RuntimeError(
                f"RUN_LOCK_NOT_PROVABLY_STALE:{status['state']}: owner pid {status['pid']} on "
                f"host {status['host']!r} is not provably gone{detail}; not removing "
                f"{RUN_LOCK_REL}"
            )
        run_id = str(status["run_id"])
        restored: list[str] = []
        pending = load_pending_selective_restore(workspace_root, run_id)
        if pending:
            modules = load_registry_state(workspace_root)
            for mod_id, mod in list(modules.items()):
                if mod_id not in pending:
                    continue
                mod_enabled, flags = pending[mod_id]
                new_skills = {}
                for sid, u in mod.skills.items():
                    want = flags.get(sid, u.enabled)
                    if want != u.enabled:
                        restored.append(sid)
                    new_skills[sid] = replace(u, enabled=want)
                modules[mod_id] = replace(mod, enabled=mod_enabled, skills=new_skills)
            save_registry_state(workspace_root, modules)
        clear_pending_selective_restore(workspace_root, run_id)
        clear_skill_process_groups(workspace_root, run_id)
        receipt = {
            "recovered_at": utc_now_iso(),
            "removed_lock": str(status["lock_text"] or "").strip(),
            "run_id": run_id,
            "owner_state": "STALE" if discarded_record is None else status["state"],
            "process_group_record_discarded": discarded_record is not None,
            "discarded_process_group_record": discarded_record,
            "owner_pid": status["pid"],
            "host": status["host"],
            "selective_flags_restored": sorted(restored),
        }
        log = workspace_root / LOCK_RECOVERIES_REL
        with log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(receipt, sort_keys=True) + "\n")
        # Last: the lock is removed only if it is still exactly the stale lock.
        lock_file = workspace_root / RUN_LOCK_REL
        if lock_file.read_text(encoding="utf-8") != status["lock_text"]:
            raise RuntimeError("RUN_LOCK_CHANGED_DURING_RECOVERY: not removing it")
        lock_file.unlink()
        return receipt


def detect_adapter_kind(source_path: Path) -> str:
    """Auto-detect whether *source_path* is an external evaluator, multi-host/Claude plugin, or Agent Skills repo."""
    if list(source_path.glob("*_worker.py")):
        return "external-evaluator"
    for manifest_rel in (
        ".claude-plugin/plugin.json",
        ".codex-plugin/plugin.json",
        ".cursor-plugin/plugin.json",
        ".antigravity-plugin/plugin.json",
        "plugin.json",
        "package.json",
        "cli/package.json",
    ):
        if (source_path / manifest_rel).is_file():
            return "claude-plugin"
    return "agent-skills"


def _load_module_with_adapter(
    source_path: Path,
    *,
    adapter: str | None = None,
    module_id: str | None = None,
    version: str | None = None,
) -> ModuleRecord:
    kind = adapter or detect_adapter_kind(source_path)
    if kind == "external-evaluator":
        record = load_external_evaluator_module(source_path, module_id=module_id, version=version)
    elif kind == "claude-plugin":
        record = load_claude_plugin_module(source_path, module_id=module_id, version=version)
    elif kind == "agent-skills":
        record = load_agent_skills_module(source_path, module_id=module_id, version=version)
    else:
        raise ValueError(f"unsupported adapter kind: {kind}")
    # Record the module's real origin (path, git remote/commit/dirty, whole-tree
    # digest) at add/update time so `doctor` can report later drift.
    return replace(record, origin=observe_module_origin(Path(record.source_path)))


def add_module(
    workspace_root: Path,
    source_path: Path,
    *,
    adapter: str | None = None,
    module_id: str | None = None,
    version: str | None = None,
    enable_all: bool = True,
) -> ModuleRecord:
    """Discover, validate, and register a skill module into `.hyodo/factory/`."""
    with _lifecycle_flock(workspace_root):
        _check_not_mid_run(workspace_root)
        modules = load_registry_state(workspace_root)
        record = _load_module_with_adapter(
            source_path, adapter=adapter, module_id=module_id, version=version
        )
        if record.module_id in modules:
            raise ValueError(f"duplicate_module_id: {record.module_id} is already registered")

        if not enable_all:
            disabled_skills = {sid: replace(u, enabled=False) for sid, u in record.skills.items()}
            record = replace(record, enabled=False, skills=disabled_skills)

        modules[record.module_id] = record
        save_registry_state(workspace_root, modules)
        return record


def enable_target(
    workspace_root: Path,
    target: str,
    *,
    only: bool = False,
) -> list[str]:
    """Enable a whole module (`gstack`) or a specific skill (`gstack/qa`) plus its required dependencies."""
    with _lifecycle_flock(workspace_root):
        _check_not_mid_run(workspace_root)
        modules = load_registry_state(workspace_root)

        if "/" not in target:
            if target not in modules:
                raise KeyError(f"unknown module: {target}")
            mod = modules[target]
            updated_skills = {sid: replace(u, enabled=True) for sid, u in mod.skills.items()}
            modules[target] = replace(mod, enabled=True, skills=updated_skills)
            save_registry_state(workspace_root, modules)
            return sorted(updated_skills)

        mod_id, _ = target.split("/", 1)
        if mod_id not in modules or target not in modules[mod_id].skills:
            raise KeyError(f"unknown skill: {target}")

        to_enable: set[str] = set()
        queue = [target]
        while queue:
            current = queue.pop(0)
            if current in to_enable:
                continue
            c_mod_id = current.split("/", 1)[0]
            if c_mod_id not in modules or current not in modules[c_mod_id].skills:
                raise ValueError(f"missing_dependency: {current} required by {target}")
            unit = modules[c_mod_id].skills[current]
            for m in modules.values():
                if not m.enabled:
                    continue
                for other_id, other_unit in m.skills.items():
                    if not other_unit.enabled or (
                        only and m.module_id == mod_id and other_id not in to_enable
                    ):
                        continue
                    if other_id in unit.conflicts_with or current in other_unit.conflicts_with:
                        raise ValueError(
                            f"skill_conflict: {current} conflicts with enabled skill {other_id}"
                        )
            to_enable.add(current)
            for dep in unit.dependencies:
                if dep not in to_enable:
                    queue.append(dep)

        for skill_id in to_enable:
            s_mod_id = skill_id.split("/", 1)[0]
            s_mod = modules[s_mod_id]
            new_skills = dict(s_mod.skills)
            if only and s_mod_id == mod_id:
                new_skills = {
                    sid: replace(u, enabled=(sid in to_enable)) for sid, u in new_skills.items()
                }
            else:
                new_skills[skill_id] = replace(new_skills[skill_id], enabled=True)
            modules[s_mod_id] = replace(s_mod, enabled=True, skills=new_skills)

        save_registry_state(workspace_root, modules)
        return sorted(to_enable)


def disable_target(workspace_root: Path, target: str) -> list[str]:
    """Disable an entire module (`gstack`) or a single skill (`gstack/qa`) and any skill depending on it."""
    with _lifecycle_flock(workspace_root):
        _check_not_mid_run(workspace_root)
        modules = load_registry_state(workspace_root)

        if "/" not in target:
            if target not in modules:
                raise KeyError(f"unknown module: {target}")
            mod = modules[target]
            disabled_skills = {sid: replace(u, enabled=False) for sid, u in mod.skills.items()}
            modules[target] = replace(mod, enabled=False, skills=disabled_skills)
            save_registry_state(workspace_root, modules)
            return sorted(disabled_skills)

        mod_id, _ = target.split("/", 1)
        if mod_id not in modules or target not in modules[mod_id].skills:
            raise KeyError(f"unknown skill: {target}")

        disabled: set[str] = {target}
        changed = True
        while changed:
            changed = False
            for _m_id, m in modules.items():
                for sid, u in m.skills.items():
                    if (
                        u.enabled
                        and sid not in disabled
                        and any(dep in disabled for dep in u.dependencies)
                    ):
                        disabled.add(sid)
                        changed = True

        for sid in disabled:
            m_id = sid.split("/", 1)[0]
            m = modules[m_id]
            new_skills = dict(m.skills)
            new_skills[sid] = replace(new_skills[sid], enabled=False)
            any_still_enabled = any(u.enabled for u in new_skills.values())
            modules[m_id] = replace(m, enabled=any_still_enabled, skills=new_skills)

        save_registry_state(workspace_root, modules)
        return sorted(disabled)


def activate_selected_skills(
    workspace_root: Path,
    skill_ids: list[str],
    *,
    disable_others: bool = True,
    owner_run_id: str | None = None,
) -> list[str]:
    """Atomically enable only *skill_ids* plus their transitive dependencies in one registry write."""
    with _lifecycle_flock(workspace_root):
        _check_not_mid_run(workspace_root, owner_run_id)
        modules = load_registry_state(workspace_root)
        unit_map = {sid: u for mod in modules.values() for sid, u in mod.skills.items()}
        to_enable: set[str] = set()
        queue = [sid for sid in skill_ids if sid in unit_map]
        while queue:
            cur = queue.pop(0)
            if cur in to_enable:
                continue
            unit = unit_map.get(cur)
            if unit is None:
                continue
            if any(c in to_enable for c in unit.conflicts_with):
                continue
            if any(cur in unit_map[e].conflicts_with for e in to_enable if e in unit_map):
                continue
            to_enable.add(cur)
            for dep in unit.dependencies:
                if dep in unit_map and dep not in to_enable:
                    queue.append(dep)

        for mod_id, mod in list(modules.items()):
            new_skills = {}
            for sid, u in mod.skills.items():
                should_enable = (
                    sid in to_enable if disable_others else (u.enabled or sid in to_enable)
                )
                new_skills[sid] = replace(u, enabled=should_enable)
            any_enabled = any(u.enabled for u in new_skills.values())
            modules[mod_id] = replace(mod, enabled=any_enabled, skills=new_skills)

        save_registry_state(workspace_root, modules)
        return sorted(to_enable)


ActivationSnapshot = dict[str, tuple[bool, dict[str, bool]]]


def snapshot_activation_state(workspace_root: Path) -> ActivationSnapshot:
    """Capture every module's and skill's `enabled` flag (for task-scoped activation)."""
    modules = load_registry_state(workspace_root)
    return {
        mod_id: (mod.enabled, {sid: u.enabled for sid, u in mod.skills.items()})
        for mod_id, mod in modules.items()
    }


def restore_activation_state(
    workspace_root: Path,
    snapshot: ActivationSnapshot,
    *,
    owner_run_id: str | None = None,
) -> list[str]:
    """Restore the `enabled` flags captured by `snapshot_activation_state` in one write.

    Only enablement is restored; skills or modules added since the snapshot are
    left as they are. Returns the skill ids whose flag was changed back.
    """
    with _lifecycle_flock(workspace_root):
        _check_not_mid_run(workspace_root, owner_run_id)
        modules = load_registry_state(workspace_root)
        restored: list[str] = []
        for mod_id, mod in list(modules.items()):
            if mod_id not in snapshot:
                continue
            mod_enabled, skill_flags = snapshot[mod_id]
            new_skills = {}
            for sid, u in mod.skills.items():
                want = skill_flags.get(sid, u.enabled)
                if want != u.enabled:
                    restored.append(sid)
                new_skills[sid] = replace(u, enabled=want)
            modules[mod_id] = replace(mod, enabled=mod_enabled, skills=new_skills)
        save_registry_state(workspace_root, modules)
        return sorted(restored)


def update_module(
    workspace_root: Path,
    module_id: str,
    *,
    new_source_path: Path | None = None,
    new_version: str | None = None,
) -> ModuleRecord:
    """Atomically update *module_id*, saving a rollback snapshot first."""
    with _lifecycle_flock(workspace_root):
        _check_not_mid_run(workspace_root)
        modules = load_registry_state(workspace_root)
        if module_id not in modules:
            raise KeyError(f"unknown module: {module_id}")

        previous = modules[module_id]
        src = new_source_path or Path(previous.source_path)
        ver = new_version or previous.version
        updated = _load_module_with_adapter(
            src,
            adapter=previous.adapter,
            module_id=module_id,
            version=ver,
        )
        merged_skills = {}
        for sid, u in updated.skills.items():
            was_enabled = (
                previous.skills[sid].enabled if sid in previous.skills else updated.enabled
            )
            merged_skills[sid] = replace(u, enabled=was_enabled)
        updated = replace(updated, enabled=previous.enabled, skills=merged_skills)

        snapshot_file = workspace_root / SNAPSHOTS_DIR_REL / f"{module_id}.json"
        _atomic_write_text(
            snapshot_file,
            json.dumps(previous.to_dict(), indent=2, sort_keys=True) + "\n",
        )

        modules[module_id] = updated
        save_registry_state(workspace_root, modules)
        return updated


def rollback_module(workspace_root: Path, module_id: str) -> ModuleRecord:
    """Restore *module_id* atomically from its saved snapshot in `.hyodo/factory/snapshots/`."""
    with _lifecycle_flock(workspace_root):
        _check_not_mid_run(workspace_root)
        modules = load_registry_state(workspace_root)
        snapshot_file = workspace_root / SNAPSHOTS_DIR_REL / f"{module_id}.json"
        if not snapshot_file.is_file():
            raise FileNotFoundError(f"no rollback snapshot found for module: {module_id}")
        restored = ModuleRecord.from_dict(json.loads(snapshot_file.read_text(encoding="utf-8")))
        modules[module_id] = restored
        save_registry_state(workspace_root, modules)
        return restored


def remove_module(workspace_root: Path, module_id: str) -> dict[str, Any]:
    """Remove *module_id* and clean up all registered hooks, permissions, and manifest rules."""
    with _lifecycle_flock(workspace_root):
        _check_not_mid_run(workspace_root)
        modules = load_registry_state(workspace_root)
        if module_id not in modules:
            raise KeyError(f"unknown module: {module_id}")
        removed = modules.pop(module_id)
        save_registry_state(workspace_root, modules)
        hooks_state = json.loads((workspace_root / ACTIVE_HOOKS_REL).read_text(encoding="utf-8"))
        return {
            "removed_module": module_id,
            "removed_skills": sorted(removed.skills),
            "remaining_active_hooks": hooks_state.get("active_hooks", {}),
        }


def _read_trust_records(workspace_root: Path) -> tuple[dict[str, Any], str | None]:
    """Read trust records without the drift demotion write that `get_skill_trust_state` does."""
    path = workspace_root / TRUST_STATE_FILE_REL
    if not path.is_file():
        return {}, None
    # Imported here: factory.runner imports this module.
    from factory.runner import _verify_trust_file_integrity

    try:
        ok, error = _verify_trust_file_integrity(workspace_root)
        if not ok:
            return {}, error
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}, "TRUST_STATE_UNREADABLE"
    skills = raw.get("skills") if isinstance(raw, dict) else None
    return (skills, None) if isinstance(skills, dict) else ({}, "TRUST_STATE_MALFORMED")


LedgerJoin = tuple[dict[tuple[str, str, str], list[str]], dict[str, int]]


def _executions_by_skill(
    workspace_root: Path,
) -> tuple[dict[str, list[dict[str, Any]]], bool, LedgerJoin | None]:
    """Observation rows per skill id in file order, and what the agent ledger can corroborate.

    The harness runner writes each skill execution twice with one timestamp: an
    agent event (`event_id`, `run_id`, `tool.name` = skill id) and an
    observation with the same `event_id`. The join returned here maps each
    ledger key to the timestamps recorded for it, and counts how many
    observation rows name each `event_id`, so a key can corroborate exactly one
    row. `None` means the agent ledger could not be read.
    """
    from hyodo.events import read_agent_events
    from hyodo.orchestration_observation import (
        ORCHESTRATION_OBSERVATIONS_RELATIVE_PATH,
        read_orchestration_observations,
    )

    obs_path = workspace_root / ORCHESTRATION_OBSERVATIONS_RELATIVE_PATH
    if obs_path.exists() and not obs_path.is_file():
        return {}, False, None
    try:
        rows = read_orchestration_observations(workspace_root)
    except (OSError, ValueError, RecursionError):
        return {}, False, None
    by_skill: dict[str, list[dict[str, Any]]] = {}
    rows_per_event: dict[str, int] = {}
    for row in rows:
        event_id = row.get("event_id")
        if isinstance(event_id, str) and event_id:
            rows_per_event[event_id] = rows_per_event.get(event_id, 0) + 1
        node = row.get("node_id")
        refs = row.get("evidence_refs")
        # A row that names no content digest says nothing about any content.
        if (
            isinstance(node, str)
            and isinstance(refs, list)
            and any(isinstance(r, str) and r.startswith("sha256:") for r in refs)
        ):
            by_skill.setdefault(node, []).append(row)
    try:
        events, _corrupt = read_agent_events(workspace_root)
    except (ValueError, RecursionError):
        events = None
    if events is None:
        return by_skill, True, None
    ledger: dict[tuple[str, str, str], list[str]] = {}
    for event in events:
        tool = event.get("tool") if isinstance(event.get("tool"), dict) else {}
        key = (event.get("event_id"), event.get("run_id"), tool.get("name"))
        if all(isinstance(v, str) and v for v in key) and isinstance(event.get("ts"), str):
            ledger.setdefault(key, []).append(event["ts"])  # type: ignore[arg-type]
    return by_skill, True, (ledger, rows_per_event)


def _parse_ts(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _execution_state(
    mod: ModuleRecord,
    unit: Any,
    rows: list[dict[str, Any]],
    ledger_join: LedgerJoin | None,
) -> tuple[str, str]:
    """Return (execution state, evidence source); the latest corroborated row decides.

    A row counts only if it names this `SKILL.md` digest, is not older than the
    module's current registration (`origin.recorded_at`, because the digest
    alone does not cover scripts) and joins an agent-ledger event with the same
    `event_id`, `run_id`, `tool.name` = skill id and timestamp, which is what
    the harness runner writes. The join is one-to-one: a ledger event that two
    observation rows name, or that appears twice in the ledger, corroborates
    neither, so one real event cannot vouch for a replayed or re-labelled row. A row that only exists in the shared observation sidecar
    (for example `hyodo observation record` from another host) is
    `UNCORROBORATED_CLAIM`, never `EXECUTED_*`. A process running as the same
    user that writes matching rows to both files is not detected.
    """
    ref = f"sha256:{unit.content_sha256[:12]}"
    registered_at = _parse_ts((mod.origin or {}).get("recorded_at"))
    current = []
    for row in rows:
        if ref not in (row.get("evidence_refs") or []):
            continue
        row_ts = _parse_ts(row.get("ts"))
        if registered_at is not None and (row_ts is None or row_ts < registered_at):
            continue
        if row.get("state") == "completed" or row.get("state") in _EXECUTION_FAILED_STATES:
            current.append(row)
    if ledger_join is None:
        return (
            "UNOBSERVED" if current else ("STALE_CONTENT" if rows else "UNOBSERVED"),
            "AGENT_LEDGER_UNREADABLE",
        )
    ledger, rows_per_event = ledger_join
    corroborated = []
    for r in current:
        event_id, run_id, ts = r.get("event_id"), r.get("run_id"), r.get("ts")
        if not (isinstance(event_id, str) and isinstance(run_id, str) and isinstance(ts, str)):
            continue
        stamps = ledger.get((event_id, run_id, unit.skill_id), [])
        if stamps == [ts] and rows_per_event.get(event_id) == 1:
            corroborated.append(r)
    if corroborated:
        last = corroborated[-1]
        if last.get("state") in _EXECUTION_FAILED_STATES:
            return "EXECUTED_FAILED", "AGENT_LEDGER_CORROBORATED"
        state = "DISCLOSED_ONLY" if last.get("unobserved_claim_count") else "EXECUTED_PASS"
        return state, "AGENT_LEDGER_CORROBORATED"
    if current:
        return "UNCORROBORATED_CLAIM", "UNCORROBORATED_OBSERVATION"
    return ("STALE_CONTENT" if rows else "UNOBSERVED"), "NONE"


def _host_connection(
    unit: Any,
    host_skill_roots: list[Path],
    registered: dict[str, str] | None = None,
) -> tuple[str, list[dict[str, str]]]:
    """Read back whether each host skill root serves this exact `SKILL.md` content.

    Every root is judged on its own: one drifted root is drift even when another
    root serves the registered copy. A host copy that is exactly another
    registered skill's content (two modules with the same skill directory name)
    is `SHADOWED`, not drift.
    """
    if not host_skill_roots:
        return "UNOBSERVED", []
    names = []
    for candidate in (Path(unit.relative_path).parent.name, unit.name):
        # Only a single path component: a frontmatter name must not leave the root.
        if (
            candidate
            and candidate not in names
            and candidate not in (".", "..")
            and "/" not in candidate
            and "\\" not in candidate
        ):
            names.append(candidate)
    seen: list[dict[str, str]] = []
    readable_roots = 0
    for root in host_skill_roots:
        if not root.is_dir():
            seen.append({"host_root": str(root), "path": str(root), "state": "ROOT_UNREADABLE"})
            continue
        readable_roots += 1
        for name in names:
            path = root / name / "SKILL.md"
            if not path.is_file():
                continue
            try:
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
            except OSError:
                seen.append({"host_root": str(root), "path": str(path), "state": "UNREADABLE"})
                break
            entry = {"host_root": str(root), "path": str(path)}
            other = (registered or {}).get(digest)
            if digest == unit.content_sha256:
                entry["state"] = "CONNECTED"
            elif other and other != unit.skill_id:
                entry["state"] = "SHADOWED"
                entry["shadowed_by"] = other
            else:
                entry["state"] = "DRIFTED"
            seen.append(entry)
            break
    states = {s["state"] for s in seen}
    if "DRIFTED" in states:
        return "DRIFTED", seen
    if "CONNECTED" in states:
        return "CONNECTED", seen
    if "SHADOWED" in states:
        return "SHADOWED", seen
    if readable_roots == 0 or "UNREADABLE" in states:
        return "UNOBSERVED", seen
    return "ABSENT", seen


def _trust_axes(
    mod: ModuleRecord,
    unit: Any,
    current_tree: str | None,
    records: dict[str, Any],
    trust_error: str | None,
) -> dict[str, Any]:
    if trust_error:
        return {
            "trust_stage": "UNOBSERVED",
            "independent_verification": "UNOBSERVED",
            "trust_unobserved_reason": trust_error,
        }
    stored = records.get(unit.skill_id)
    if not isinstance(stored, dict):
        return {"trust_stage": "VERIFY", "independent_verification": "UNOBSERVED"}
    invalidated = []
    if stored.get("content_sha256") != unit.content_sha256:
        invalidated.append("content_sha256_changed")
    if current_tree is None or stored.get("module_tree_sha256") != current_tree:
        invalidated.append("module_tree_changed")
    if stored.get("version") != mod.version:
        invalidated.append("version_changed")
    if stored.get("module_source_path") != mod.source_path:
        invalidated.append("module_source_path_changed")
    # The same drift checks as the runner's get_skill_trust_state, without its write.
    if stored.get("boundary") != unit.boundary.to_dict():
        invalidated.append("permission_boundary_changed")
    from factory.runner import _default_env_fingerprint

    if stored.get("env_fingerprint") != _default_env_fingerprint():
        invalidated.append("environment_fingerprint_changed")
    if invalidated:
        return {
            "trust_stage": "VERIFY",
            "independent_verification": "INVALIDATED",
            "evidence_invalidated_by": invalidated,
            "trust_stage_before_invalidation": stored.get("trust_stage"),
        }
    return {
        "trust_stage": str(stored.get("trust_stage", "VERIFY")),
        "independent_verification": str(stored.get("verifier_status", "UNOBSERVED")),
    }


def doctor(
    workspace_root: Path,
    *,
    host_skill_roots: list[Path] | None = None,
) -> dict[str, Any]:
    """Check registry health, content integrity, dependencies, conflicts, and script compatibility.

    `status` covers only `DOCTOR_STATUS_SCOPE`. Install, upstream origin, host
    connection (read back from *host_skill_roots* when given), execution
    evidence, independent verification, usefulness and trust are reported
    separately under `axes`; none of them is inferred from content integrity.
    Doctor never writes: trust records are read, not demoted.
    """
    modules = load_registry_state(workspace_root)
    problems = verify_lock_integrity(workspace_root)
    warnings: list[str] = []
    host_roots = [Path(p) for p in (host_skill_roots or [])]

    enabled_ids: set[str] = set()
    for mod in modules.values():
        if mod.enabled:
            for sid, u in mod.skills.items():
                if u.enabled:
                    enabled_ids.add(sid)

    for mod in modules.values():
        if not mod.enabled:
            continue
        mod_root = Path(mod.source_path)
        for sid, u in mod.skills.items():
            if not u.enabled:
                continue
            for dep in u.dependencies:
                if dep not in enabled_ids:
                    problems.append(f"unmet_dependency:{sid}->requires->{dep}")
            for conflict in u.conflicts_with:
                if conflict in enabled_ids:
                    problems.append(f"active_conflict:{sid}<->{conflict}")
            # Verify Python script syntax compatibility on current runtime
            for script_rel in u.executable_scripts:
                if not script_rel.endswith(".py"):
                    continue
                script_path = mod_root / script_rel
                if script_path.is_file() and not script_path.is_symlink():
                    try:
                        ast.parse(
                            script_path.read_text(encoding="utf-8", errors="replace"),
                            filename=str(script_path),
                        )
                    except SyntaxError as exc:
                        problems.append(
                            f"incompatible_python_syntax:{sid}:{script_rel}:line_{exc.lineno}"
                        )
            if "hook_silent_zero_fallback" in u.capabilities:
                hook_scripts = [s for s in u.executable_scripts if "gate." in s or "hook" in s]
                existing_hook_scripts = [
                    s
                    for s in hook_scripts
                    if (mod_root / s).is_file() and not (mod_root / s).is_symlink()
                ]
                if existing_hook_scripts:
                    warnings.append(
                        f"unverified_hook_silent_zero:{sid}:frontmatter_hook_exits_0_when_host_env_unbound:"
                        f"script_present={existing_hook_scripts[0]}"
                    )
                else:
                    warnings.append(
                        f"unverified_hook_silent_zero:{sid}:frontmatter_hook_exits_0_when_script_missing"
                    )

    # A lock file written before `category_declared` existed cannot say whether a
    # skill's category was declared by its author or guessed by the adapter.
    for mod in modules.values():
        for sid, u in sorted(mod.skills.items()):
            if u.category_declared is None:
                warnings.append(
                    f"category_declaration_unobserved:{sid}:run `update {mod.module_id}`"
                )

    # Origin/tree drift: what would run is no longer what was registered.
    # Drift is a problem for enabled modules and a warning for dormant ones.
    # Unrecorded/unbindable origins are reported here only, never as healthy
    # evidence and never as drift.
    provenance: dict[str, dict[str, Any]] = {}
    for mod_id, mod in sorted(modules.items()):
        if not Path(mod.source_path).is_dir():
            continue
        cmp = compare_module_origin(mod)
        current = cmp["current"] or {}
        provenance[mod_id] = {
            "state": cmp["state"],
            "changed_fields": cmp["changed_fields"],
            "recorded_git_commit": mod.origin.get("git_commit"),
            "recorded_git_remote_url": mod.origin.get("git_remote_url"),
            "git_dirty_now": current.get("git_dirty"),
            "module_tree_error": mod.origin.get("module_tree_error"),
        }
        if cmp["state"] == "DRIFTED":
            sink = problems if mod.enabled else warnings
            for changed in cmp["changed_fields"]:
                if changed == "module_tree_sha256":
                    sink.append(f"module_tree_drift:{mod_id}")
                else:
                    sink.append(f"module_origin_drift:{mod_id}:{changed}")
        elif cmp["state"] == "UNRECORDED":
            warnings.append(f"{PROVENANCE_UNOBSERVED_PREFIXES[0]}{mod_id}")
        elif cmp["state"] == "UNBINDABLE":
            error = mod.origin.get("module_tree_error") or "unknown"
            warnings.append(f"{PROVENANCE_UNOBSERVED_PREFIXES[1]}{mod_id}|{error}")

    # Unrecorded or unbindable provenance is not evidence of health: without
    # problems the status is UNOBSERVED, never HEALTHY.
    provenance_unobserved = any(
        state["state"] in ("UNRECORDED", "UNBINDABLE") for state in provenance.values()
    )
    # A matching tree digest proves only that a copy did not change after it
    # was registered. Without a recorded clean commit its upstream is unknown,
    # so integrity alone is never reported as HEALTHY.
    for mod_id, mod in sorted(modules.items()):
        if mod_id not in provenance or provenance[mod_id]["state"] != "UNCHANGED":
            continue
        upstream = recorded_upstream_state(mod.origin)
        provenance[mod_id]["recorded_upstream"] = upstream
        if upstream != "RECORDED_COMMIT":
            warnings.append(f"{PROVENANCE_UNOBSERVED_PREFIXES[2]}{mod_id}|{upstream}")
            provenance_unobserved = True

    # lock.json is the single source of state; registry.toml is its rendered
    # view. A write interrupted between the two leaves them out of sync.
    toml_path = workspace_root / REGISTRY_TOML_REL
    if modules:
        try:
            view = toml_path.read_text(encoding="utf-8") if toml_path.is_file() else None
        except (OSError, ValueError):
            view = None
        if view != _render_registry_toml(modules):
            problems.append("registry_view_out_of_sync:registry.toml")

    # A registered module whose source is gone was never checked for integrity.
    for mod_id, mod in sorted(modules.items()):
        if not Path(mod.source_path).is_dir():
            warnings.append(f"module_source_missing:{mod_id}")
            provenance_unobserved = True

    axes, axis_warnings, axis_problems = _collect_axes(
        workspace_root, modules, host_roots, provenance
    )
    warnings.extend(axis_warnings)
    problems.extend(axis_problems)

    # An empty registry is nothing observed, not a healthy one.
    if not modules:
        warnings.append("no_modules_registered")
        provenance_unobserved = True

    lock_status = run_lock_status(workspace_root)
    if lock_status is not None and lock_status["state"] == "STALE":
        problems.append(f"stale_run_lock:{lock_status['pid']}")
    elif lock_status is not None and lock_status["state"] == "ORPHANED_SKILLS":
        groups = ",".join(str(g) for g in lock_status["alive_process_groups"])
        problems.append(f"orphaned_skill_processes:{lock_status['pid']}|{groups}")
    elif (
        lock_status is not None and lock_status["unknown_reason"] == "process_group_record_invalid"
    ):
        problems.append(f"run_state_record_invalid:{lock_status['pid']}")
    live_run = (
        lock_status["run_id"]
        if lock_status is not None and lock_status["state"] == "LIVE"
        else None
    )
    for pending_run in pending_selective_runs(workspace_root):
        if pending_run != live_run:
            # A selective run ended without restoring the flags it changed.
            problems.append(f"selective_activation_not_restored:{pending_run}")
    if problems:
        status = "DEGRADED"
    elif provenance_unobserved:
        status = "UNOBSERVED"
    else:
        status = "HEALTHY"
    summary: dict[str, dict[str, int]] = {}
    for mod_axes in axes.values():
        for skill_axes in mod_axes["skills"].values():
            if not skill_axes["enabled"]:
                continue
            for key in (
                "host_connection",
                "execution",
                "independent_verification",
                "helped",
                "trust_stage",
            ):
                bucket = summary.setdefault(key, {})
                bucket[skill_axes[key]] = bucket.get(skill_axes[key], 0) + 1
    return {
        "status": status,
        "status_scope": DOCTOR_STATUS_SCOPE,
        "modules_registered": len(modules),
        "skills_enabled": len(enabled_ids),
        "problems": sorted(set(problems)),
        "warnings": sorted(set(warnings)),
        "module_provenance": provenance,
        "axes": axes,
        "axes_summary": summary,
        "run_lock": lock_status,
    }


def _collect_axes(
    workspace_root: Path,
    modules: dict[str, ModuleRecord],
    host_roots: list[Path],
    provenance: dict[str, dict[str, Any]],
) -> tuple[dict[str, Any], list[str], list[str]]:
    warnings: list[str] = []
    problems: list[str] = []
    records, trust_error = _read_trust_records(workspace_root)
    if trust_error:
        warnings.append(f"trust_state_unverifiable:{trust_error}")
    executions, observations_readable, ledger_join = _executions_by_skill(workspace_root)
    if not observations_readable:
        warnings.append("orchestration_observations_unreadable")
    elif ledger_join is None:
        warnings.append("agent_ledger_unreadable")
    for root in host_roots:
        if not root.is_dir():
            warnings.append(f"host_root_unreadable:{root}")
    registered_digests = {
        u.content_sha256: sid for m in modules.values() for sid, u in m.skills.items()
    }
    axes: dict[str, Any] = {}
    for mod_id, mod in sorted(modules.items()):
        src = Path(mod.source_path)
        installed = src.is_dir()
        current_tree = compute_module_tree_digest(src)[0] if installed else None
        origin = mod.origin or {}
        mod_axes: dict[str, Any] = {
            "registration": "REGISTERED",
            "enabled": mod.enabled,
            "install": "PRESENT" if installed else "MISSING",
            # Reuse the provenance comparison; doctor runs git once per module.
            "content_integrity": (
                provenance.get(mod_id, {}).get("state", "UNOBSERVED") if installed else "MISSING"
            ),
            "recorded_upstream": recorded_upstream_state(origin),
            "upstream_remote_recorded": bool(origin.get("git_remote_url")),
            "upstream_verified": "UNOBSERVED",
            "skills": {},
        }
        for sid, unit in sorted(mod.skills.items()):
            host_state, host_seen = _host_connection(unit, host_roots, registered_digests)
            execution, evidence_source = (
                _execution_state(mod, unit, executions.get(sid, []), ledger_join)
                if observations_readable
                else ("UNOBSERVED", "OBSERVATIONS_UNREADABLE")
            )
            skill_axes = {
                "enabled": bool(mod.enabled and unit.enabled),
                "host_connection": host_state,
                "host_observations": host_seen,
                "execution": execution,
                # F12: EXECUTED_* only for rows joined to the agent ledger the
                # runner writes; a sidecar-only row is UNCORROBORATED_CLAIM.
                "execution_evidence_source": evidence_source,
                # Whether a skill helped needs host outcome evidence; the harness has none.
                "helped": "UNOBSERVED",
                **_trust_axes(mod, unit, current_tree, records, trust_error),
            }
            mod_axes["skills"][sid] = skill_axes
            if not skill_axes["enabled"]:
                continue
            if host_state == "DRIFTED":
                for seen_root in host_seen:
                    if seen_root["state"] == "DRIFTED":
                        problems.append(f"host_copy_drift:{sid}|{seen_root['host_root']}")
            elif host_state == "SHADOWED":
                warnings.append(f"host_copy_shadowed:{sid}")
            elif host_state == "ABSENT":
                warnings.append(f"host_copy_absent:{sid}")
            if execution == "STALE_CONTENT":
                warnings.append(f"execution_evidence_stale:{sid}")
            elif execution == "UNCORROBORATED_CLAIM":
                warnings.append(f"execution_claim_uncorroborated:{sid}")
            if skill_axes["independent_verification"] == "INVALIDATED":
                warnings.append(f"verification_evidence_invalidated:{sid}")
        axes[mod_id] = mod_axes
    return axes, warnings, problems


def discover_skills(
    search_roots: list[Path],
    *,
    query: str | None = None,
    max_results: int = 25,
) -> list[dict[str, Any]]:
    """Generic Agent Skills & Plugin discovery across local directories or catalogs (e.g. `antigravity-awesome-skills`, `external-skills`)."""
    q_tokens = [tok.lower() for tok in (query or "").split() if tok.strip()]
    results: list[dict[str, Any]] = []
    seen_paths: set[Path] = set()

    for base in search_roots:
        if not base.is_dir() or base.is_symlink():
            continue
        base_resolved = base.resolve()
        # 1. Check if `base` itself or its immediate children are skill repositories/packages
        candidate_dirs: list[Path] = []
        if (base_resolved / "skills_index.json").is_file() and (base_resolved / "skills").is_dir():
            candidate_dirs.extend(
                sorted(
                    p
                    for p in (base_resolved / "skills").iterdir()
                    if p.is_dir() and not p.name.startswith(".")
                )
            )
        else:
            if discover_skill_files(base_resolved) or list(base_resolved.glob("*_worker.py")):
                candidate_dirs.append(base_resolved)
            for child in sorted(base_resolved.iterdir()):
                if (
                    child.is_dir()
                    and not child.name.startswith(".")
                    and not child.is_symlink()
                    and (discover_skill_files(child) or list(child.glob("*_worker.py")))
                ):
                    candidate_dirs.append(child)

        for cdir in candidate_dirs:
            c_resolved = cdir.resolve()
            if c_resolved in seen_paths:
                continue
            seen_paths.add(c_resolved)
            try:
                adapter = detect_adapter_kind(c_resolved)
                skill_files = discover_skill_files(c_resolved)
                skill_names = [
                    sf.parent.name if sf.parent != c_resolved else c_resolved.name
                    for sf in skill_files
                ]
                haystack = f"{c_resolved.name} {' '.join(skill_names)}".lower()
                if q_tokens and not any(tok in haystack for tok in q_tokens):
                    continue
                hits = sum(1 for tok in q_tokens if tok in haystack) if q_tokens else 1
                results.append(
                    {
                        "name": c_resolved.name,
                        "path": str(c_resolved),
                        "adapter": adapter,
                        "version": detect_repo_version(c_resolved),
                        "license_spdx": detect_repo_license(c_resolved),
                        "skill_count": len(skill_files)
                        or len(list(c_resolved.glob("*_worker.py"))),
                        "sample_skills": skill_names[:8],
                        "match_score": hits,
                    }
                )
            except (OSError, ValueError):
                continue

    results.sort(key=lambda r: (-int(r["match_score"]), str(r["name"])))
    return results[:max_results]


def collect_skill_source_digests(discovered: list[dict[str, Any]]) -> dict[str, dict[str, str]]:
    """Map each skill name to `{resolved SKILL.md path: sha256}` across discovered entries.

    Read-only. A file reachable through several entries (an aggregate root and
    one of its children) is one source, keyed by its resolved path.
    """
    by_name: dict[str, dict[str, str]] = {}
    for entry in discovered:
        module_root = Path(str(entry["path"]))
        try:
            skill_files = discover_skill_files(module_root)
        except OSError:
            continue
        for sf in skill_files:
            name = sf.parent.name if sf.parent != module_root else module_root.name
            try:
                real = sf.resolve()
                digest = hashlib.sha256(real.read_bytes()).hexdigest()
            except OSError:
                continue
            by_name.setdefault(name, {})[str(real)] = digest
    return by_name


def find_same_name_skill_conflicts(discovered: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group same-name skills reachable through different files and classify them.

    `ALIAS` means every distinct file has identical bytes; `DIVERGENT` means at
    least two differ. A file seen through both an aggregate root and one of its
    child entries is one source, not a conflict. Every group stays
    `HOST_DECISION_REQUIRED`: this only reports provenance and never picks a
    winner, drops a source, or decides which is vendor guide or project doctrine.
    """
    by_name = collect_skill_source_digests(discovered)
    conflicts: list[dict[str, Any]] = []
    for name in sorted(by_name):
        sources = by_name[name]
        if len(sources) < 2:
            continue
        conflicts.append(
            {
                "skill": name,
                "status": "ALIAS" if len(set(sources.values())) == 1 else "DIVERGENT",
                "resolution": "HOST_DECISION_REQUIRED",
                "sources": [{"path": path, "sha256": sources[path]} for path in sorted(sources)],
            }
        )
    return conflicts


_LIVE_CONTRACT_UNOBSERVED_REASON = (
    "no live host session was exercised; only local connect/MCP config plans were inspected"
)


def _plan_status(plan: Callable[[], Any]) -> str:
    """The plan's status; a config file that HyoDo refuses to change is `unobserved`."""
    try:
        return str(plan().status)
    except OSError:
        return "unobserved"


def verify_host_integrations(workspace_root: Path) -> dict[str, dict[str, Any]]:
    """Report host connection mechanics and support boundaries across Claude Code, Cursor, Codex, and Antigravity.

    This inspects local configuration plans only. It never runs a host, so the
    live host contract is reported as `UNOBSERVED` (`verified_live_contract: False`)
    for every host.
    """
    root = workspace_root.resolve()
    hook_status = _plan_status(lambda: plan_connect_target("claude-code", root, shadow=True))
    hook_reasons = {
        t: plan_connect_target(t, root, shadow=True).message for t in ("cursor", "codex")
    }
    mcp_status = {h: _plan_status(lambda h=h: plan_mcp_host(h, root)) for h in MCP_ALL_HOSTS}
    modules = load_registry_state(root)

    def _mods_for_host(host: str) -> list[str]:
        found: set[str] = set()
        for mod in modules.values():
            for unit in mod.skills.values():
                if not unit.supported_hosts or host in unit.supported_hosts:
                    found.add(mod.module_id)
        return sorted(found)

    return {
        "claude-code": {
            "hook_enforcement": "OBSERVED" if hook_status != "unobserved" else "UNOBSERVED",
            "hook_config_path": ".claude/settings.json",
            "mcp_stdio": "OBSERVED" if mcp_status["claude-code"] != "unobserved" else "UNOBSERVED",
            "mcp_config_path": ".mcp.json",
            "skill_directories": (".claude/skills/", ".claude-plugin/plugin.json", "SKILL.md"),
            "verified_live_contract": False,
            "live_contract": "UNOBSERVED",
            "live_contract_reason": _LIVE_CONTRACT_UNOBSERVED_REASON,
            "compatible_modules": _mods_for_host("claude-code"),
        },
        "cursor": {
            "hook_enforcement": "UNOBSERVED",  # HyoDo connect.py explicitly reports cursor hooks UNOBSERVED
            "hook_reason": hook_reasons["cursor"],
            "mcp_stdio": "OBSERVED" if mcp_status["cursor"] != "unobserved" else "UNOBSERVED",
            "mcp_config_path": ".cursor/mcp.json",
            "skill_directories": (".cursor/skills/", ".cursor-plugin/plugin.json", "SKILL.md"),
            "verified_live_contract": False,
            "live_contract": "UNOBSERVED",
            "live_contract_reason": _LIVE_CONTRACT_UNOBSERVED_REASON,
            "compatible_modules": _mods_for_host("cursor"),
        },
        "codex": {
            "hook_enforcement": "UNOBSERVED",  # HyoDo connect.py explicitly reports codex hooks UNOBSERVED
            "hook_reason": hook_reasons["codex"],
            "mcp_stdio": "UNVERIFIED_FORMAT",  # Documented ~/.codex/config.toml, not live-verified
            "mcp_config_path": "~/.codex/config.toml",
            "skill_directories": (
                ".agents/skills/",
                "AGENTS.md",
                ".codex-plugin/plugin.json",
                "SKILL.md",
            ),
            "verified_live_contract": False,
            "live_contract": "UNOBSERVED",
            "live_contract_reason": _LIVE_CONTRACT_UNOBSERVED_REASON,
            "compatible_modules": _mods_for_host("codex"),
        },
        "antigravity": {
            "hook_enforcement": "UNOBSERVED",  # Host-managed exebox sandbox, no user hook config file
            "mcp_stdio": "HOST_MANAGED",
            "skill_directories": (
                ".agent/skills/",
                ".agents/skills/",
                "AGENTS.md",
                ".antigravity-plugin/plugin.json",
                "SKILL.md",
            ),
            "verified_live_contract": False,
            "live_contract": "UNOBSERVED",
            "live_contract_reason": _LIVE_CONTRACT_UNOBSERVED_REASON,
            "compatible_modules": _mods_for_host("antigravity"),
        },
    }
