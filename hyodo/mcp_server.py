"""Optional local stdio MCP adapter for the public HyoDo CLI.

The adapter intentionally owns no gate or policy logic.  Every tool delegates
to the installed HyoDo Typer CLI in a child process and returns its observable
exit contract.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import weakref
from pathlib import Path
from secrets import compare_digest
from typing import Any

from hyodo import __version__
from hyodo._mcp_compat import (  # pyright: ignore[reportAttributeAccessIssue]
    constructor_accepts_transport_options,  # pyright: ignore[reportAttributeAccessIssue]
    constructor_accepts_version,  # pyright: ignore[reportAttributeAccessIssue]
    get_mcp_server_class,  # pyright: ignore[reportAttributeAccessIssue]
    http_app_accepts_options,  # pyright: ignore[reportAttributeAccessIssue]
)
from hyodo.access_ledger import AccessEntry, record_access_result
from hyodo.mcp_readers import STALE, STALE_RUNTIME_ERROR, ReaderPin, registered_reader
from hyodo.pairing import PairingState, load_pairing, touch_last_seen, verify_token
from hyodo.workspace_io import open_workspace_root

_CLI_TIMEOUT_SECONDS = 120
_LOOPBACK_HOST = "127.0.0.1"
_MCP_PATH = "/mcp"


def _resolve_workspace_path(root: Path, value: str) -> Path:
    """Resolve a relative path without allowing it to escape the locked workspace."""
    candidate = Path(value)
    if candidate.is_absolute():
        raise ValueError("path must be relative to the locked workspace")
    resolved = (root / candidate).resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ValueError("path escapes the locked workspace") from exc
    return resolved


_CLI_UNAVAILABLE_EXIT = 2


def _child_sys_path(root: Path) -> list[str]:
    """The server's own import path, minus anything the workspace controls.

    Dropped: the empty entry and other relative entries (the child runs with
    the workspace as working directory, so they would resolve inside it), and
    the workspace itself or anything under it. An entry that cannot be
    resolved (``OSError``, or ``RuntimeError`` for a symlink loop on Python
    3.10-3.12) is dropped rather than failing the tool call.

    Known limit: the comparison is by resolved path text, so on a
    case-insensitive filesystem a server entry that reaches into the
    workspace under different letter case is not filtered.
    """
    kept: list[str] = []
    for entry in sys.path:
        if not entry or not os.path.isabs(entry):
            continue
        try:
            Path(entry).resolve().relative_to(root)
        except ValueError:
            kept.append(entry)
        except (OSError, RuntimeError):
            continue
    return kept


def _run_cli(
    root: Path,
    args: list[str],
    *,
    stdin: str | None = None,
) -> dict[str, Any]:
    """Run the HyoDo CLI SSOT and serialize its observable result.

    The child runs in the workspace, so ``python -m hyodo.cli.main`` would put
    the workspace first on ``sys.path`` and run a workspace's own
    ``hyodo/cli/main.py`` instead of this server's HyoDo. The child therefore
    starts with ``-I`` (no working directory, ``PYTHONPATH`` or user site on
    ``sys.path``), and the bootstrap rebuilds the path from this server's
    package root plus the server's own ``sys.path`` (see
    :func:`_child_sys_path`), so dependencies supplied through ``PYTHONPATH``
    or a user site still load. If the CLI cannot be imported, the result is
    exit 2 (unobserved), never a verdict exit.
    """
    source_root = str(Path(__file__).resolve().parent.parent)
    child_path = [source_root, *_child_sys_path(root.resolve())]
    bootstrap = (
        "import runpy, sys, traceback\n"
        f"sys.path[0:0] = {child_path!r}\n"
        "try:\n"
        "    runpy.run_module('hyodo.cli.main', run_name='__main__', alter_sys=True)\n"
        "except ImportError as exc:\n"
        "    traceback.print_exc()\n"
        "    sys.stderr.write(f'hyodo_cli_unavailable: {exc!r}\\n')\n"
        f"    sys.exit({_CLI_UNAVAILABLE_EXIT})\n"
    )
    command = [sys.executable, "-I", "-c", bootstrap, *args]
    # The child ignores PYTHONPATH (-I). It is still exported so that the
    # gate processes the CLI starts (grandchildren) can import this HyoDo.
    child_env = os.environ.copy()
    python_path = child_env.get("PYTHONPATH")
    child_env["PYTHONPATH"] = os.pathsep.join(part for part in (source_root, python_path) if part)
    try:
        process = subprocess.run(
            command,
            cwd=root,
            env=child_env,
            input=stdin,
            capture_output=True,
            text=True,
            timeout=_CLI_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {
            "exit_code": 2,
            "stdout": "",
            "stderr": "",
            "error": f"timeout after {_CLI_TIMEOUT_SECONDS}s",
        }
    except OSError as exc:
        return {
            "exit_code": 2,
            "stdout": "",
            "stderr": "",
            "error": f"cli_unavailable: {exc}",
        }
    return {
        "exit_code": process.returncode,
        "stdout": process.stdout,
        "stderr": process.stderr,
    }


def _record_access(
    tool_name: str,
    root: Path,
    exit_code: int,
    duration_ms: int,
    caller_id: str | None = None,
    pin: ReaderPin | None = None,
    root_fd: int | None = None,
) -> dict[str, str | None]:
    """Record one MCP invocation while keeping audit loss fail-visible.

    Audit persistence is deliberately non-fatal to the operation.  The return
    value therefore reports its own observation state instead of changing the
    tool's exit contract or silently swallowing a failed write.
    """
    from datetime import datetime, timezone

    ts = datetime.now(timezone.utc).isoformat()
    entry = AccessEntry(
        timestamp=ts,
        tool_name=tool_name,
        root=str(root),
        exit_code=exit_code,
        duration_ms=duration_ms,
        caller_id=caller_id,
        server_pid=os.getpid(),
        server_version=__version__,
        server_started_at=pin.process_start if pin is not None else None,
        runtime_commit=pin.runtime_commit if pin is not None else None,
    )
    # Audit persistence must not follow a pre-existing .hyodo directory or
    # ledger link outside the configured workspace. A failed audit remains
    # visible in the tool result instead of becoming a false OBSERVED receipt.
    if root_fd is None:
        try:
            _resolve_workspace_path(root, ".hyodo/mcp-access.jsonl")
        except (ValueError, OSError, RuntimeError):
            return {"state": "UNOBSERVED", "reason": "audit_path_escape"}
    try:
        observation = record_access_result(entry, root=root, root_fd=root_fd)
    except Exception:
        return {"state": "UNOBSERVED", "reason": "record_access_exception"}
    return {"state": observation.state, "reason": observation.reason}


def _run_git(root: Path, *args: str) -> tuple[bool, str]:
    """Read a small git fact without treating an unavailable repository as green."""
    from hyodo.provenance import clean_git_env

    try:
        process = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
            env=clean_git_env(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return False, ""
    return process.returncode == 0, process.stdout


def create_server(
    root: Path,
    *,
    host: str = _LOOPBACK_HOST,
    port: int = 8000,
    allow_full_body: bool = False,
    caller_id: str | None = None,
) -> Any:
    """Create one root-locked MCP server without owning gate logic.

    ``allow_full_body`` is the operator's consent to store raw prompt/output text. It
    defaults to off and can only be turned on when the server is started — never by a
    connected client. Otherwise the agent being audited could raise its own privacy
    ceiling simply by passing ``full_body=True``.

    ``caller_id`` is recorded on every access-ledger entry this server instance
    writes. The paired HTTP bridge passes its pairing's ``workspace_id`` here so
    the ledger can attribute requests to a workspace without ever recording the
    bearer token itself.
    """
    try:
        workspace, root_fd = open_workspace_root(root)
    except OSError as exc:
        raise ValueError("workspace root is not a directory or is not directly accessible") from exc
    # Bind runtime_commit directly through the pinned root_fd without reopening
    # the root pathname, keeping symlinked or swapped roots fail-closed.
    pin = ReaderPin.at_startup(root, workspace, root_fd=root_fd)

    def _record(tool_name: str, exit_code: int, duration_ms: int) -> dict[str, str | None]:
        return _record_access(
            tool_name,
            workspace,
            exit_code,
            duration_ms,
            caller_id=caller_id,
            pin=pin,
            root_fd=root_fd,
        )

    def _reader_status() -> dict[str, Any]:
        """Join path/version observations with the descriptor-pinned root identity."""
        reader = pin.status()
        try:
            pinned_stat = os.fstat(root_fd)
            current_stat = os.stat(workspace, follow_symlinks=False)
            root_replaced = (pinned_stat.st_dev, pinned_stat.st_ino) != (
                current_stat.st_dev,
                current_stat.st_ino,
            )
        except OSError:
            root_replaced = True
        if root_replaced:
            reader["state"] = STALE
            reader["reasons"] = [*reader["reasons"], "root_identity_changed"]
            reader["action"] = "RECONNECT_REQUIRED"
        return reader

    def _stale(tool_name: str, started_at: float) -> dict[str, Any] | None:
        """Refuse protected tools once the shared root/code observation is stale."""
        reader = _reader_status()
        if reader["state"] != STALE:
            return None
        result = {
            "exit_code": 2,
            "stdout": "",
            "stderr": "",
            "error": STALE_RUNTIME_ERROR,
            "reader": reader,
        }
        return _finish(tool_name, result, started_at)

    def _finish(tool_name: str, result: dict[str, Any], started_at: float) -> dict[str, Any]:
        elapsed_ms = int((time.monotonic() - started_at) * 1000)
        raw_exit_code = result.get("exit_code", 0)
        exit_code = raw_exit_code if isinstance(raw_exit_code, int) else 2
        result["audit"] = _record(tool_name, exit_code, elapsed_ms)
        return result

    server_class = get_mcp_server_class()
    constructor_kwargs: dict[str, Any] = {}
    if constructor_accepts_transport_options():
        # MCP SDK v1 (mcp.server.fastmcp.FastMCP): transport options are
        # constructor options. v2 (MCPServer) moved them into
        # streamable_http_app() / the transport runner, so we pass nothing here.
        constructor_kwargs = {
            "json_response": True,
            "host": host,
            "port": port,
            "streamable_http_path": _MCP_PATH,
        }
    if constructor_accepts_version():
        # Without this the v2 SDK advertises an empty serverInfo.version, so a
        # client cannot tell which HyoDo it is talking to. Under v1 the field
        # carries the SDK's version, which is honest about the transport but
        # says nothing about this adapter.
        constructor_kwargs["version"] = __version__
    try:
        server = server_class(
            "HyoDo",
            instructions=(
                "Local HyoDo CLI adapter. Tools act only on the configured host workspace; observe before change; evidence, scores, and receipts never grant authority. "
                "The six virtues are independent lenses; UNOBSERVED is not GREEN; the host still owns execution and approval."
            ),
            **constructor_kwargs,
        )
    except BaseException:
        os.close(root_fd)
        raise
    weakref.finalize(server, os.close, root_fd)
    server._hyodo_root_fd = root_fd
    server._hyodo_workspace = workspace

    @server.tool()
    def get_local_context() -> dict[str, Any]:
        """Read the configured host workspace root and small git context."""
        t0 = time.monotonic()
        reader = _reader_status()
        # A stale diagnostic may name its original pin, but must not read Git
        # facts through a pathname that now identifies a different workspace.
        status_ok, status = False, ""
        diff_ok, diff = False, ""
        if reader["state"] != STALE:
            status_ok, status = _run_git(workspace, "status", "--short")
            diff_ok, diff = _run_git(workspace, "diff", "--stat")
        result = {
            "exit_code": 0,
            "root": str(workspace),
            "git_status": status.splitlines() if status_ok else [],
            "git_diff_stat": diff.strip() if diff_ok else "",
            "git_observed": status_ok and diff_ok,
            "reader": reader,
        }
        return _finish("get_local_context", result, t0)

    @server.tool()
    def hyodo_safe(max_files: int | None = None) -> dict[str, Any]:
        """Run ``hyodo safe --json`` against the configured host workspace.

        ``max_files`` overrides the directory scan cap (``0`` = unlimited). Without it
        the CLI default applies, and on a large repository everything past that many
        files — in sorted order — is simply never looked at. The client had no way to
        ask for a full scan before this parameter existed.
        """
        t0 = time.monotonic()
        if (refused := _stale("hyodo_safe", t0)) is not None:
            return refused
        args = ["safe", "--json", str(workspace)]
        if max_files is not None:
            args.extend(["--max-files", str(max_files)])
        result = _run_cli(workspace, args)
        return _finish("hyodo_safe", result, t0)

    @server.tool()
    def hyodo_check() -> dict[str, Any]:
        """Run ``hyodo check`` against the configured host workspace."""
        t0 = time.monotonic()
        if (refused := _stale("hyodo_check", t0)) is not None:
            return refused
        result = _run_cli(workspace, ["check", str(workspace)])
        return _finish("hyodo_check", result, t0)

    @server.tool()
    def hyodo_event_record(
        event: dict[str, Any],
        policy_path: str | None = None,
        full_body: bool = False,
        actor_id: str | None = None,
    ) -> dict[str, Any]:
        """Record one event through ``hyodo event record`` using digest-only storage by default.

        ``full_body`` is a *request*, not a switch: it only takes effect when the
        operator started this server with full-body storage allowed.

        ``actor_id`` is an opaque label (session id, seat name, model alias)
        passed through to ``--actor-id`` — it only fills in when *event*
        does not already carry one. HyoDo never derives identity from it.
        """
        t0 = time.monotonic()
        if (refused := _stale("hyodo_event_record", t0)) is not None:
            return refused
        try:
            _resolve_workspace_path(workspace, ".hyodo/agent-events.jsonl")
        except ValueError as exc:
            return _finish("hyodo_event_record", {"exit_code": 2, "error": str(exc)}, t0)
        args = ["event", "record", "--stdin", "--root", str(workspace), "--json"]
        if policy_path is not None:
            try:
                args.extend(["--policy", str(_resolve_workspace_path(workspace, policy_path))])
            except ValueError as exc:
                result = {"exit_code": 2, "stdout": "", "stderr": "", "error": str(exc)}
                return _finish("hyodo_event_record", result, t0)
        if actor_id is not None:
            args.extend(["--actor-id", actor_id])
        full_body_applied = bool(full_body and allow_full_body)
        if full_body_applied:
            args.append("--full-body")
        result = _run_cli(workspace, args, stdin=json.dumps(event))
        # Surfaced even when it matches the request: a silent downgrade would let a
        # client believe raw bodies were stored when they were not.
        result["full_body_requested"] = bool(full_body)
        result["full_body_applied"] = full_body_applied
        if full_body and not allow_full_body:
            result["full_body_denied_reason"] = (
                "server started without operator consent for full-body storage"
            )
        return _finish("hyodo_event_record", result, t0)

    @server.tool()
    def hyodo_policy_check(
        event: dict[str, Any], policy_path: str = ".hyodo/policy.toml"
    ) -> dict[str, Any]:
        """Evaluate one event through ``hyodo policy check`` within the locked workspace.

        Exit ``0`` is ALLOW, ``1`` is DENY, ``2`` is UNOBSERVED, and ``3`` is
        ASK. The adapter forwards that CLI contract without making a second
        policy decision.
        """
        t0 = time.monotonic()
        if (refused := _stale("hyodo_policy_check", t0)) is not None:
            return refused
        try:
            config = _resolve_workspace_path(workspace, policy_path)
        except ValueError as exc:
            result = {"exit_code": 2, "stdout": "", "stderr": "", "error": str(exc)}
            return _finish("hyodo_policy_check", result, t0)
        result = _run_cli(
            workspace,
            ["policy", "check", "--stdin", "--config", str(config), "--json"],
            stdin=json.dumps(event),
        )
        return _finish("hyodo_policy_check", result, t0)

    @server.tool()
    def hyodo_agent_rules() -> dict[str, Any]:
        """Return the current agent rules for the workspace."""
        from hyodo.agent_rules import DEFAULT_RULES, load_agent_rules

        t0 = time.monotonic()
        if (refused := _stale("hyodo_agent_rules", t0)) is not None:
            return refused
        try:
            rules = load_agent_rules(workspace, root_fd=root_fd)
        except ValueError as exc:
            return _finish("hyodo_agent_rules", {"exit_code": 2, "error": str(exc)}, t0)
        if not rules:
            rules = list(DEFAULT_RULES)
        result: dict[str, Any] = {"rules": [r.to_dict() for r in rules]}
        return _finish("hyodo_agent_rules", result, t0)

    return server


def run_stdio(root: Path, *, allow_full_body: bool = False) -> None:
    """Start the M1 local stdio transport. No network listener is created."""
    server = create_server(root, allow_full_body=allow_full_body)
    with registered_reader(server._hyodo_workspace, "stdio", root_fd=server._hyodo_root_fd):
        server.run(transport="stdio")


class _BearerTokenMiddleware:
    """Reject unauthenticated HTTP requests before the MCP SDK dispatches tools."""

    def __init__(self, app: Any, token: str):
        self.app = app
        self.token = token

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            headers = dict(scope.get("headers", []))
            supplied = headers.get(b"authorization", b"").decode("latin-1")
            if not compare_digest(supplied, f"Bearer {self.token}"):
                await send(
                    {
                        "type": "http.response.start",
                        "status": 401,
                        "headers": [(b"content-length", b"0")],
                    }
                )
                await send({"type": "http.response.body", "body": b""})
                return
        await self.app(scope, receive, send)


class _PairedBearerMiddleware:
    """Reject HTTP requests unless the bearer token verifies against the pairing.

    Unlike :class:`_BearerTokenMiddleware`, this middleware re-reads
    the workspace pairing record from disk on every request instead of comparing
    against a token fixed at server start. A ``hyodo mcp revoke`` therefore
    takes effect on the very next request with no restart required.
    """

    def __init__(self, app: Any, root: Path):
        self.app = app
        self.root = root

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            headers = dict(scope.get("headers", []))
            supplied = headers.get(b"authorization", b"").decode("latin-1")
            token = supplied[len("Bearer ") :] if supplied.startswith("Bearer ") else ""
            state = verify_token(self.root, token)
            if state is not PairingState.PAIRED:
                status = 503 if state is PairingState.UNOBSERVED else 401
                body = json.dumps({"state": state.value}).encode("utf-8")
                await send(
                    {
                        "type": "http.response.start",
                        "status": status,
                        "headers": [
                            (b"content-type", b"application/json"),
                            (b"content-length", str(len(body)).encode("ascii")),
                        ],
                    }
                )
                await send({"type": "http.response.body", "body": body})
                return
            touch_last_seen(self.root)
        await self.app(scope, receive, send)


def _create_http_app(
    root: Path,
    host: str,
    token: str | None,
    *,
    port: int,
    paired: bool = False,
) -> Any:
    """Build one authenticated streamable-HTTP MCP app for a validated host."""
    caller_id: str | None = None
    if paired:
        record = load_pairing(root)
        caller_id = record.workspace_id if record is not None else None
    server = create_server(root, host=host, port=port, caller_id=caller_id)
    app_kwargs: dict[str, Any] = {}
    if http_app_accepts_options():
        # MCP SDK v2: transport options live on streamable_http_app().
        app_kwargs = {"json_response": True, "streamable_http_path": _MCP_PATH}
    app: Any = server.streamable_http_app(**app_kwargs)
    if paired:
        return _PairedBearerMiddleware(app, root)
    return _BearerTokenMiddleware(app, token) if token else app


def create_loopback_app(
    root: Path,
    token: str | None = None,
    *,
    port: int = 8769,
    paired: bool = False,
) -> Any:
    """Build the official streamable-HTTP MCP app for one loopback workspace."""
    return _create_http_app(root, _LOOPBACK_HOST, token, port=port, paired=paired)


def run_loopback(root: Path, *, port: int, token: str | None, paired: bool = False) -> None:
    """Serve MCP streamable HTTP only on the local IPv4 loopback interface."""
    import uvicorn

    app = create_loopback_app(root, token, port=port, paired=paired)
    with registered_reader(root, "serve"):
        uvicorn.run(app, host=_LOOPBACK_HOST, port=port, log_level="warning")


def run_tailscale(root: Path, *, host: str, port: int, token: str, paired: bool = False) -> None:
    """Serve authenticated MCP only on one caller-validated Tailscale address."""
    import uvicorn

    app = _create_http_app(root, host, token, port=port, paired=paired)
    with registered_reader(root, "serve"):
        uvicorn.run(app, host=host, port=port, log_level="warning")
