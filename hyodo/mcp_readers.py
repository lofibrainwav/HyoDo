"""MCP reader self-registration and cutover census.

A long-running ``hyodo mcp stdio`` process pins a concrete ``--root`` directory
at startup; the MCP server rejects linked roots. A host may resolve its own
runtime alias before launching a reader. When that alias later points at a new
slot, existing readers remain pinned to the old slot with the code they loaded.
Nothing outside the process can ask a stdio reader who it is: its stdin and
stdout belong to the host that spawned it.

So each reader records its own identity when it starts, keyed by PID *and*
process start time (a reused PID never matches an old record), and removes the
record when it exits.  The census joins those records with the live process
table.  A live reader without a record predates this gate and cannot be judged,
so it counts as old.

A registration is observation evidence written by the reader itself, not a
tamper-proof attestation: a hostile process running as the same user could
forge or delete one.  HyoDo does not defend against a hostile local host.

This module observes and records.  It never restarts, kills, or reconfigures a
reader, and its cutover status is evidence for the host's promotion decision,
not the decision itself.
"""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from hyodo import __version__
from hyodo.json_input import parse_json
from hyodo.workspace_io import open_private_directory

READER_SCHEMA_VERSION = "hyodo.mcp-reader/v1"
CENSUS_SCHEMA_VERSION = "hyodo.mcp-reader-census/v1"
READER_DIR_ENV = "HYODO_MCP_READER_DIR"

PROMOTION_COMPLETE = "PROMOTION_COMPLETE"
PROMOTION_INCOMPLETE = "PROMOTION_INCOMPLETE"
UNOBSERVED = "UNOBSERVED"

_READER_TRANSPORTS = frozenset({"stdio", "serve"})
_PS_TIMEOUT_SECONDS = 10


def default_reader_dir() -> Path:
    """Return the per-user registry that every reader on this machine shares.

    It lives outside any workspace so a census can see readers of every slot,
    including the one being retired.
    """
    override = os.environ.get(READER_DIR_ENV)
    if override:
        return Path(override)
    return Path.home() / ".hyodo" / "runtime" / "mcp-readers"


def _ps(*args: str) -> str | None:
    # ``lstart`` is rendered in the caller's locale and time zone.  Pin both so a
    # reader and a census started from different shells agree on the same text.
    env = {**os.environ, "LC_ALL": "C", "TZ": "UTC"}
    try:
        completed = subprocess.run(
            ["ps", *args],
            capture_output=True,
            text=True,
            env=env,
            timeout=_PS_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout


def process_start(pid: int) -> str | None:
    """Return the OS start time of *pid*, or ``None`` when it is not observable."""
    output = _ps("-o", "lstart=", "-p", str(pid))
    if output is None:
        return None
    text = " ".join(output.split())
    return text or None


def parent_host(ppid: int) -> str | None:
    """Return the executable name of the process that owns a reader."""
    output = _ps("-o", "comm=", "-p", str(ppid))
    if output is None:
        return None
    text = output.strip()
    return Path(text).name if text else None


_COMMIT_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})?$")
_MAX_GIT_REF_BYTES = 4096
_MAX_PACKED_REFS_BYTES = 8 * 1024 * 1024
_MAX_SYMREF_HOPS = 5


def _valid_commit_sha(text: str) -> str | None:
    candidate = text.strip()
    if _COMMIT_SHA_RE.fullmatch(candidate):
        return candidate.lower()
    return None


_NONBLOCK_FLAG = getattr(os, "O_NONBLOCK", 0)


def _has_unsafe_path_chars(text: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 or ch == "\\" for ch in text)


def _read_regular_file_nofollow(
    dir_fd: int, parts: tuple[str, ...], *, max_bytes: int = _MAX_GIT_REF_BYTES
) -> str | None:
    """Read a bounded regular file beneath *dir_fd* without following any symlinks."""
    if not parts or any(part in {"", ".", ".."} or _has_unsafe_path_chars(part) for part in parts):
        return None
    if not (
        os.open in os.supports_dir_fd and hasattr(os, "O_DIRECTORY") and hasattr(os, "O_NOFOLLOW")
    ):
        return None
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    file_flags = os.O_RDONLY | os.O_NOFOLLOW | _NONBLOCK_FLAG
    current_fd = os.dup(dir_fd)
    try:
        for part in parts[:-1]:
            child_fd = os.open(part, directory_flags, dir_fd=current_fd)
            os.close(current_fd)
            current_fd = child_fd
        file_fd = os.open(parts[-1], file_flags, dir_fd=current_fd)
    except (OSError, ValueError):
        os.close(current_fd)
        return None
    os.close(current_fd)
    try:
        if not stat.S_ISREG(os.fstat(file_fd).st_mode):
            return None
        with os.fdopen(file_fd, "rb") as handle:
            file_fd = -1
            raw = handle.read(max_bytes + 1)
    except OSError:
        return None
    finally:
        if file_fd >= 0:
            os.close(file_fd)
    if len(raw) > max_bytes:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _lookup_packed_ref_nofollow(common_fd: int, ref_name: str) -> str | None:
    """Resolve *ref_name* from a descriptor-pinned ``packed-refs`` file."""
    if not (os.open in os.supports_dir_fd and hasattr(os, "O_NOFOLLOW")):
        return None
    try:
        file_fd = os.open(
            "packed-refs", os.O_RDONLY | os.O_NOFOLLOW | _NONBLOCK_FLAG, dir_fd=common_fd
        )
    except (OSError, ValueError):
        return None
    try:
        if not stat.S_ISREG(os.fstat(file_fd).st_mode):
            return None
        seen_bytes = 0
        with os.fdopen(file_fd, "rb") as handle:
            file_fd = -1
            for raw_line in handle:
                seen_bytes += len(raw_line)
                if seen_bytes > _MAX_PACKED_REFS_BYTES:
                    return None
                if not raw_line or raw_line.startswith((b"#", b"^")):
                    continue
                try:
                    line = raw_line.decode("utf-8").strip()
                except UnicodeDecodeError:
                    continue
                sha, sep, name = line.partition(" ")
                if sep and name.strip() == ref_name:
                    return _valid_commit_sha(sha)
    except OSError:
        return None
    finally:
        if file_fd >= 0:
            os.close(file_fd)
    return None


def _resolve_head_in_git_dir(git_fd: int, common_fd: int) -> str | None:
    """Resolve HEAD to a commit SHA using only descriptor-pinned no-follow reads."""
    raw = _read_regular_file_nofollow(git_fd, ("HEAD",))
    if raw is None:
        return None
    current = raw.strip()
    for _ in range(_MAX_SYMREF_HOPS):
        if (sha := _valid_commit_sha(current)) is not None:
            return sha
        if not current.startswith("ref:"):
            return None
        ref_name = current[4:].strip()
        if _has_unsafe_path_chars(ref_name):
            return None
        ref_path = Path(ref_name)
        if (
            ref_path.is_absolute()
            or not ref_name.startswith("refs/")
            or any(part in {"", ".", ".."} for part in ref_path.parts)
        ):
            return None
        loose = _read_regular_file_nofollow(git_fd, ref_path.parts)
        if loose is None and common_fd != git_fd:
            loose = _read_regular_file_nofollow(common_fd, ref_path.parts)
        if loose is not None:
            current = loose.strip()
            continue
        return _lookup_packed_ref_nofollow(common_fd, ref_name)
    return None


def _open_absolute_dir_nofollow(path: Path) -> int | None:
    """Open an absolute directory path without following any symlink component."""
    if not path.is_absolute() or _has_unsafe_path_chars(str(path)):
        return None
    if not (
        os.open in os.supports_dir_fd and hasattr(os, "O_DIRECTORY") and hasattr(os, "O_NOFOLLOW")
    ):
        return None
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        current_fd = os.open("/", flags)
    except OSError:
        return None
    try:
        for part in path.parts[1:]:
            if part in {"", ".", ".."} or _has_unsafe_path_chars(part):
                os.close(current_fd)
                return None
            child_fd = os.open(part, flags, dir_fd=current_fd)
            os.close(current_fd)
            current_fd = child_fd
        result = current_fd
        current_fd = -1
        return result
    except (OSError, ValueError):
        return None
    finally:
        if current_fd >= 0:
            os.close(current_fd)


def _git_head_from_fd(root_fd: int, resolved_root: Path | None = None) -> str | None:
    """Read HEAD commit SHA anchored to *root_fd* without reopening *resolved_root*.

    Supports standard repositories (``.git`` directory inside *root_fd*) and
    git worktrees/submodules (regular ``.git`` file with a ``gitdir:`` line
    read through *root_fd*). Symlinks at ``.git`` or along any traversed path
    fail closed and return ``None``.
    """
    if not (
        os.open in os.supports_dir_fd and hasattr(os, "O_DIRECTORY") and hasattr(os, "O_NOFOLLOW")
    ):
        return None
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        git_fd = os.open(".git", directory_flags, dir_fd=root_fd)
    except NotADirectoryError:
        git_fd = -1
    except OSError:
        return None

    if git_fd >= 0:
        try:
            return _resolve_head_in_git_dir(git_fd, git_fd)
        finally:
            os.close(git_fd)

    # Worktree / submodule: .git is a regular file containing `gitdir: <path>`.
    dot_git = _read_regular_file_nofollow(root_fd, (".git",))
    if dot_git is None:
        return None
    first_line = dot_git.splitlines()[0].strip() if dot_git.splitlines() else ""
    if not first_line.startswith("gitdir:"):
        return None
    raw_target = first_line[len("gitdir:") :].strip()
    if not raw_target or _has_unsafe_path_chars(raw_target):
        return None
    target = Path(raw_target)
    if not target.is_absolute():
        if resolved_root is None:
            return None
        target = Path(os.path.normpath(str(resolved_root / target)))
    else:
        target = Path(os.path.normpath(str(target)))
    worktree_git_fd = _open_absolute_dir_nofollow(target)
    if worktree_git_fd is None:
        return None
    common_fd = worktree_git_fd
    try:
        commondir_raw = _read_regular_file_nofollow(worktree_git_fd, ("commondir",))
        if commondir_raw is not None:
            commondir_lines = [ln.strip() for ln in commondir_raw.splitlines() if ln.strip()]
            if len(commondir_lines) > 1:
                return None
            commondir_rel = commondir_lines[0] if commondir_lines else ""
            if commondir_rel:
                if _has_unsafe_path_chars(commondir_rel) or Path(commondir_rel).is_absolute():
                    return None
                common_target = Path(os.path.normpath(str(target / commondir_rel)))
                opened_common = _open_absolute_dir_nofollow(common_target)
                if opened_common is None:
                    return None
                common_fd = opened_common
        return _resolve_head_in_git_dir(worktree_git_fd, common_fd)
    finally:
        if common_fd != worktree_git_fd:
            os.close(common_fd)
        os.close(worktree_git_fd)


def _git_head(root: Path) -> str | None:
    from hyodo.provenance import clean_git_env

    try:
        completed = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=_PS_TIMEOUT_SECONDS,
            check=False,
            env=clean_git_env(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    head = completed.stdout.strip()
    return head if completed.returncode == 0 and head else None


def reader_transport(command: str) -> str | None:
    """Return ``stdio``/``serve`` when *command* runs a HyoDo MCP reader.

    Matches ``.../hyodo mcp stdio`` and ``python -m hyodo.cli.main mcp stdio``.
    Arguments are split on whitespace, so an executable path containing spaces
    is not recognised; such a reader stays visible through its registration.
    """
    tokens = command.split()
    for index in range(len(tokens) - 1):
        if tokens[index] != "mcp" or tokens[index + 1] not in _READER_TRANSPORTS:
            continue
        launcher = tokens[:index]
        if any(Path(token).name == "hyodo" or token == "hyodo.cli.main" for token in launcher):
            return tokens[index + 1]
    return None


@dataclass(frozen=True)
class ReaderProcess:
    """One live process that looks like a HyoDo MCP reader."""

    pid: int
    ppid: int
    process_start: str
    transport: str


def list_reader_processes() -> list[ReaderProcess] | None:
    """Return live MCP readers from the process table, or ``None`` if unobservable."""
    output = _ps("-Ao", "pid=,ppid=,lstart=,command=")
    if output is None:
        return None
    readers: list[ReaderProcess] = []
    for line in output.splitlines():
        # pid ppid Dow Mon Day HH:MM:SS YYYY command...
        parts = line.split(maxsplit=7)
        if len(parts) < 8:
            continue
        try:
            pid, ppid = int(parts[0]), int(parts[1])
        except ValueError:
            continue
        transport = reader_transport(parts[7])
        if transport is None or pid == os.getpid():
            continue
        readers.append(
            ReaderProcess(
                pid=pid,
                ppid=ppid,
                process_start=" ".join(parts[2:7]),
                transport=transport,
            )
        )
    return readers


_VERSION_LINE = re.compile(r'^__version__ = "([^"]+)"', re.MULTILINE)

CURRENT = "CURRENT"
STALE = "STALE"
UNKNOWN = "UNKNOWN"
STALE_RUNTIME_ERROR = "STALE_RUNTIME_RECONNECT_REQUIRED"


def _version_on_disk() -> str | None:
    """Read the version literal from the file this process imported ``hyodo`` from.

    A package upgrade replaces that file while a long-running reader keeps the
    old module in memory; the tools it spawns then run the new code.
    """
    import hyodo

    try:
        text = Path(hyodo.__file__).read_text(encoding="utf-8")
    except (OSError, TypeError, UnicodeDecodeError):
        return None
    match = _VERSION_LINE.search(text)
    return match.group(1) if match else None


@dataclass(frozen=True)
class ReaderPin:
    """What one reader bound itself to when it started.

    The root is pinned on purpose: a session whose target silently changed
    between two calls would be worse than a stale one.  Instead, every call
    compares the pin with what the configured root points at *now*, and a
    reader whose pin no longer holds says so instead of measuring.
    """

    configured_root: Path
    resolved_root: Path
    server_version: str
    process_start: str | None
    runtime_commit: str | None

    @classmethod
    def at_startup(
        cls, configured_root: Path, resolved_root: Path, *, root_fd: int | None = None
    ) -> ReaderPin:
        """Pin the current process to *resolved_root* and record who it is."""
        runtime_commit = (
            _git_head_from_fd(root_fd, resolved_root)
            if root_fd is not None
            else _git_head(resolved_root)
        )
        return cls(
            configured_root=configured_root,
            resolved_root=resolved_root,
            server_version=__version__,
            process_start=process_start(os.getpid()),
            runtime_commit=runtime_commit,
        )

    def status(self) -> dict[str, Any]:
        """Return CURRENT or STALE with the observations behind it."""
        reasons: list[str] = []
        try:
            points_to: str | None = str(self.configured_root.expanduser().resolve(strict=True))
        except (OSError, RuntimeError):
            points_to = None
        if points_to is None:
            reasons.append("configured_root_unresolvable")
        elif points_to != str(self.resolved_root):
            reasons.append("root_moved")
        on_disk = _version_on_disk()
        if on_disk is None:
            # The code the tools would run cannot be identified; that is not
            # evidence that it is still the code this reader loaded.
            reasons.append("code_unobservable")
        elif on_disk != self.server_version:
            reasons.append("code_replaced")
        return {
            "state": STALE if reasons else CURRENT,
            "reasons": reasons,
            "action": "RECONNECT_REQUIRED" if reasons else None,
            "reader_pid": os.getpid(),
            "process_start": self.process_start,
            "server_version": self.server_version,
            "code_version_on_disk": on_disk,
            "python_version": ".".join(str(part) for part in sys.version_info[:3]),
            "configured_root": str(self.configured_root),
            "pinned_root": str(self.resolved_root),
            "configured_root_now": points_to,
            "runtime_commit": self.runtime_commit,
        }


def build_registration(
    root_arg: Path, resolved_root: Path, transport: str, *, root_fd: int | None = None
) -> dict[str, Any]:
    """Describe the current process as an MCP reader."""
    pid = os.getpid()
    ppid = os.getppid()
    runtime_commit = (
        _git_head_from_fd(root_fd, resolved_root)
        if root_fd is not None
        else _git_head(resolved_root)
    )
    return {
        "schema_version": READER_SCHEMA_VERSION,
        "registered_at": datetime.now(timezone.utc).isoformat(),
        "reader_pid": pid,
        "process_start": process_start(pid),
        "parent_pid": ppid,
        "parent_host": parent_host(ppid),
        "transport": transport,
        "server_version": __version__,
        "python_version": ".".join(str(part) for part in sys.version_info[:3]),
        "python_executable": sys.executable,
        "tool_source": str(Path(__file__).resolve().parent),
        "root_arg": str(root_arg),
        "resolved_root": str(resolved_root),
        "runtime_commit": runtime_commit,
    }


def _pid_exists(pid: int) -> bool:
    """Return False only when the OS process table proves *pid* is absent."""
    if os.name != "posix":
        # The census itself is currently POSIX-ps based. On other hosts, keep
        # residue rather than risk treating an unobservable process as dead.
        return True
    try:
        completed = subprocess.run(
            ["ps", "-p", str(pid), "-o", "pid="],
            capture_output=True,
            text=True,
            timeout=_PS_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return True
    if completed.returncode == 0:
        return completed.stdout.strip() == str(pid)
    return completed.returncode != 1


def prune_retired_registrations(
    *,
    directory: Path | None = None,
    start_lookup: Callable[[int], str | None] = process_start,
    exists_lookup: Callable[[int], bool] = _pid_exists,
    _directory_fd: int | None = None,
) -> int:
    """Remove only registrations whose process is provably gone or reused.

    This runs when a new reader starts. It cleans residue left by SIGTERM,
    SIGKILL, or crashes, where the context manager's finally block may not run.
    If process identity cannot be observed, the record is kept.
    """
    target_dir = Path(directory) if directory is not None else default_reader_dir()
    owned_fd = _directory_fd is None
    try:
        directory_fd = (
            _directory_fd if _directory_fd is not None else open_private_directory(target_dir)
        )
    except OSError:
        return 0
    removed = 0
    try:
        for name in sorted(os.listdir(directory_fd)):
            if not name.endswith(".json"):
                continue
            try:
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory_fd)
                with os.fdopen(fd, "r", encoding="utf-8") as handle:
                    record = parse_json(handle.read())
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                continue
            if (
                not isinstance(record, dict)
                or record.get("schema_version") != READER_SCHEMA_VERSION
                or not isinstance(record.get("reader_pid"), int)
                or not isinstance(record.get("process_start"), str)
            ):
                continue
            pid = record["reader_pid"]
            recorded_start = record["process_start"]
            alive = exists_lookup(pid)
            observed_start = start_lookup(pid) if alive else None
            retired = (not alive) or (
                observed_start is not None and observed_start != recorded_start
            )
            if not retired:
                continue
            try:
                os.unlink(name, dir_fd=directory_fd)
            except OSError:
                continue
            removed += 1
    finally:
        if owned_fd:
            os.close(directory_fd)
    return removed


def register_reader(
    root_arg: Path,
    resolved_root: Path,
    transport: str,
    *,
    directory: Path | None = None,
    _directory_fd: int | None = None,
    root_fd: int | None = None,
) -> Path | None:
    """Atomically write this reader's record and return its path.

    Registration is best effort: a reader that cannot register still serves,
    and the census reports it as unregistered.  Failures go to stderr because
    stdout carries the stdio protocol.
    """
    # A prior reader may have been terminated by signal/crash and skipped
    # registered_reader's finally block. Clean only provably retired records.
    target_dir = Path(directory) if directory is not None else default_reader_dir()
    owned_fd = _directory_fd is None
    try:
        directory_fd = (
            _directory_fd
            if _directory_fd is not None
            else open_private_directory(target_dir, create=True, private_from=target_dir)
        )
    except OSError:
        print(f"[hyodo] mcp reader not registered: {target_dir}", file=sys.stderr)
        return None
    try:
        prune_retired_registrations(directory=target_dir, _directory_fd=directory_fd)
        record = (
            build_registration(root_arg, resolved_root, transport)
            if root_fd is None
            else build_registration(root_arg, resolved_root, transport, root_fd=root_fd)
        )
        if record["process_start"] is None:
            print("[hyodo] mcp reader not registered: process start unobservable", file=sys.stderr)
            return None
        destination = target_dir / f"{record['reader_pid']}.json"
        payload = json.dumps(record, indent=2, sort_keys=True) + "\n"
        temporary = f".reader.{uuid.uuid4().hex}.tmp"
        try:
            fd = os.open(
                temporary,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
                dir_fd=directory_fd,
            )
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
            try:
                existing = os.stat(destination.name, dir_fd=directory_fd, follow_symlinks=False)
            except FileNotFoundError:
                existing = None
            if existing is not None and stat.S_ISLNK(existing.st_mode):
                raise OSError("reader registration target is a symlink")
            os.replace(
                temporary,
                destination.name,
                src_dir_fd=directory_fd,
                dst_dir_fd=directory_fd,
            )
        except OSError:
            with suppress(OSError):
                os.unlink(temporary, dir_fd=directory_fd)
            print(f"[hyodo] mcp reader not registered: {destination}", file=sys.stderr)
            return None
        return destination
    finally:
        if owned_fd:
            os.close(directory_fd)


@contextmanager
def registered_reader(
    root: Path,
    transport: str,
    *,
    directory: Path | None = None,
    root_fd: int | None = None,
) -> Iterator[Path | None]:
    """Hold a registration for the lifetime of one reader."""
    resolved = root.absolute() if root_fd is not None else root.expanduser().resolve()
    target_dir = Path(directory) if directory is not None else default_reader_dir()
    try:
        directory_fd = open_private_directory(target_dir, create=True, private_from=target_dir)
    except OSError:
        directory_fd = None
    path = (
        register_reader(
            root,
            resolved,
            transport,
            directory=target_dir,
            _directory_fd=directory_fd,
            root_fd=root_fd,
        )
        if directory_fd is not None
        else None
    )
    try:
        yield path
    finally:
        if path is not None:
            with suppress(OSError):
                os.unlink(path.name, dir_fd=directory_fd)
        if directory_fd is not None:
            os.close(directory_fd)


def load_registrations(directory: Path | None = None) -> tuple[list[dict[str, Any]], int]:
    """Return valid registration records and the number of unreadable ones."""
    target_dir = Path(directory) if directory is not None else default_reader_dir()
    try:
        directory_fd = open_private_directory(target_dir)
    except OSError:
        return [], 0
    records: list[dict[str, Any]] = []
    corrupt = 0
    try:
        for name in sorted(os.listdir(directory_fd)):
            if not name.endswith(".json"):
                continue
            try:
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory_fd)
                with os.fdopen(fd, "r", encoding="utf-8") as handle:
                    raw = parse_json(handle.read())
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                corrupt += 1
                continue
            if (
                not isinstance(raw, dict)
                or raw.get("schema_version") != READER_SCHEMA_VERSION
                or not isinstance(raw.get("reader_pid"), int)
                or not isinstance(raw.get("process_start"), str)
            ):
                corrupt += 1
                continue
            records.append(raw)
    finally:
        os.close(directory_fd)
    return records, corrupt


def _judge(
    record: dict[str, Any],
    *,
    expected_root: str,
    expected_commit: str | None,
    expected_version: str | None,
) -> list[str]:
    reasons: list[str] = []
    if record.get("resolved_root") != expected_root:
        reasons.append("root_mismatch")
    if expected_commit is not None and record.get("runtime_commit") != expected_commit:
        reasons.append("commit_mismatch")
    if expected_version is not None and record.get("server_version") != expected_version:
        reasons.append("version_mismatch")
    return reasons


def run_census(
    expect_root: Path,
    *,
    promotion_from: str | None = None,
    expect_version: str | None = None,
    directory: Path | None = None,
    processes: list[ReaderProcess] | None = None,
    start_lookup: Callable[[int], str | None] = process_start,
    host_lookup: Callable[[int], str | None] = parent_host,
) -> dict[str, Any]:
    """Judge every live reader against the promoted slot and return a receipt.

    ``processes`` and the lookups exist for tests; by default the live process
    table is read.  A reader is CURRENT only when its own record shows the
    promoted root and commit (and version, when one is expected).  A reader with
    no record is UNKNOWN and counts as old, so the status can only be
    ``PROMOTION_COMPLETE`` when every live reader proved it moved.
    """
    target = expect_root.expanduser().resolve()
    expected_root = str(target)
    expected_commit = _git_head(target)
    live = processes if processes is not None else list_reader_processes()
    records, corrupt = load_registrations(directory)

    receipt: dict[str, Any] = {
        "schema_version": CENSUS_SCHEMA_VERSION,
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "promotion_from": promotion_from,
        "promotion_to": expected_root,
        "expected_commit": expected_commit,
        "expected_version": expect_version,
        "commit_judged": expected_commit is not None,
        "registry_dir": str(Path(directory) if directory is not None else default_reader_dir()),
        "corrupt_registrations": corrupt,
        "authority": "evidence only; the host decides whether the promotion is complete",
    }
    if live is None:
        receipt.update(
            {
                "process_table": UNOBSERVED,
                "readers": [],
                "registered_reader_count": len(records),
                "fresh_reader_count": None,
                "old_reader_count": None,
                "stale_reader_count": None,
                "unknown_reader_count": None,
                "retired_reader_count": None,
                "cutover_status": UNOBSERVED,
            }
        )
        return receipt

    by_identity = {(rec["reader_pid"], rec["process_start"]): rec for rec in records}
    seen: set[tuple[int, str]] = set()
    readers: list[dict[str, Any]] = []

    def _add(pid: int, ppid: int | None, start: str, transport: str | None) -> None:
        key = (pid, start)
        if key in seen:
            return
        seen.add(key)
        record = by_identity.get(key)
        if record is None:
            readers.append(
                {
                    "reader_pid": pid,
                    "process_start": start,
                    "parent_pid": ppid,
                    "parent_host": host_lookup(ppid) if ppid is not None else None,
                    "transport": transport,
                    "registration_state": "UNREGISTERED",
                    "server_version": None,
                    "python_version": None,
                    "resolved_root": None,
                    "runtime_commit": None,
                    "reader_status": UNKNOWN,
                    "reasons": ["unregistered"],
                }
            )
            return
        reasons = _judge(
            record,
            expected_root=expected_root,
            expected_commit=expected_commit,
            expected_version=expect_version,
        )
        readers.append(
            {
                "reader_pid": pid,
                "process_start": start,
                "parent_pid": record.get("parent_pid"),
                "parent_host": record.get("parent_host"),
                "transport": record.get("transport"),
                "registration_state": "REGISTERED",
                "server_version": record.get("server_version"),
                "python_version": record.get("python_version"),
                "resolved_root": record.get("resolved_root"),
                "runtime_commit": record.get("runtime_commit"),
                "reader_status": STALE if reasons else CURRENT,
                "reasons": reasons,
            }
        )

    for process in live:
        _add(process.pid, process.ppid, process.process_start, process.transport)
    # A registered reader the command matcher missed is still a reader, as long
    # as the same process (PID and start time) is alive.  A record whose process
    # exited, or whose PID now belongs to another process, is RETIRED.
    retired = 0
    for record in records:
        pid, start = record["reader_pid"], record["process_start"]
        if (pid, start) in seen:
            continue
        if start_lookup(pid) == start:
            _add(pid, record.get("parent_pid"), start, record.get("transport"))
        else:
            retired += 1

    fresh = sum(1 for reader in readers if reader["reader_status"] == CURRENT)
    unknown = sum(1 for reader in readers if reader["reader_status"] == UNKNOWN)
    old = len(readers) - fresh
    receipt.update(
        {
            "process_table": "OBSERVED",
            "readers": readers,
            "registered_reader_count": len(records),
            "fresh_reader_count": fresh,
            "old_reader_count": old,
            "stale_reader_count": old - unknown,
            "unknown_reader_count": unknown,
            "retired_reader_count": retired,
            "cutover_status": PROMOTION_COMPLETE if old == 0 else PROMOTION_INCOMPLETE,
        }
    )
    return receipt
