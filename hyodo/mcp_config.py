"""``hyodo mcp config`` — print (or write) the MCP client configuration that
registers HyoDo's local stdio adapter (``hyodo mcp stdio --root <root>``) for
one host.

Mirrors ``hyodo/connect.py``'s shape: a pure "what would be written" planner
(:func:`plan_host`) that dry-run and ``--write`` both call, so the two paths
can never drift. Every host uses the same underlying server entry
(:func:`build_server_entry`) — command ``hyodo``, args
``mcp stdio --root <absolute root>`` — no bearer token, no secret, ever.

Hosts and files:

- ``claude-code``    -> ``<root>/.mcp.json``                (``mcpServers.hyodo``)
- ``claude-desktop``  -> platform-specific (see
  :func:`resolve_claude_desktop_path`)                       (``mcpServers.hyodo``)
- ``cursor``          -> ``<root>/.cursor/mcp.json``          (``mcpServers.hyodo``)
- ``vscode``          -> ``<root>/.vscode/mcp.json``          (``servers.hyodo``, VS Code's shape)
- ``codex``           -> ``~/.codex/config.toml``             (``[mcp_servers.hyodo]`` table)
- ``chatgpt``         -> always ``UNOBSERVED`` (remote connector is not live; see
  ``docs/M5_REMOTE_CONNECTOR_CONTRACT.md``)

``codex``'s TOML table format is documented, not verified against a live
install — the same caution ``hyodo connect`` applies to the cursor/codex hook
contracts. JSON files are merged key-level (existing servers/keys preserved);
the TOML file is merged with a marked block, the same technique
``hyodo/connect.py`` uses for ``.pre-commit-config.yaml``. A file HyoDo did
not create itself gets a ``.bak`` alongside it on its first write; while the
``hyodo`` entry is as HyoDo wrote it, later writes update it in place without
another backup (idempotent). An entry that someone edited is backed up first.
"""

from __future__ import annotations

import base64
import json
import re
import sys
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from urllib.parse import quote

from hyodo.connector_contract import REMOTE_CONNECTOR_URL
from hyodo.file_write import back_up, with_line_ends, write_text
from hyodo.json_input import (
    UnreadableConfigError,
    dump_object,
    read_existing_object,
    read_existing_text,
    require_type,
)

if sys.version_info >= (3, 11):
    import tomllib  # pyright: ignore[reportMissingImports]
else:
    import tomli as tomllib  # pyright: ignore[reportMissingImports]

#: Hosts that get a real, generated MCP client config.
MCP_HOSTS: tuple[str, ...] = ("claude-code", "claude-desktop", "cursor", "vscode", "codex")
#: Hosts this command always reports UNOBSERVED for (no live remote connector).
UNOBSERVED_HOSTS: tuple[str, ...] = ("chatgpt",)
ALL_HOSTS: tuple[str, ...] = MCP_HOSTS + UNOBSERVED_HOSTS

#: Hosts whose config format is documented but not verified against a live
#: install — mirrors ``hyodo/connect.py``'s UNOBSERVED_TARGETS caution for
#: cursor/codex hooks, applied here to codex's MCP table format.
UNVERIFIED_HOSTS: tuple[str, ...] = ("codex",)

#: Hosts with a documented one-click deep link (text only — never claimed
#: tested against a live install).
DEEP_LINK_HOSTS: tuple[str, ...] = ("vscode", "cursor")

DEEP_LINK_LABEL = "generated from the documented URL scheme, not verified against a live install"
UNVERIFIED_FORMAT_LABEL = "documented format, not verified against a live install"

CHATGPT_UNOBSERVED_MESSAGE = (
    f"remote connector ({REMOTE_CONNECTOR_URL}) is not live — UNOBSERVED, "
    "nothing written. See `hyodo mcp contract`."
)
UNKNOWN_HOST_MESSAGE_PREFIX = "unknown host"

STDIO_COMMAND = "hyodo"
_STDIO_ARGS_PREFIX = ("mcp", "stdio", "--root")

_TOML_MARKER_BEGIN = "# hyodo:mcp-config:begin"
_TOML_MARKER_END = "# hyodo:mcp-config:end"


def stdio_args(root: Path) -> list[str]:
    """Return the stdio adapter's argv tail for *root* (always an absolute path)."""
    return [*_STDIO_ARGS_PREFIX, str(root)]


def build_server_entry(root: Path) -> dict[str, Any]:
    """The server entry shared by claude-code/claude-desktop/cursor (``mcpServers``)."""
    return {"command": STDIO_COMMAND, "args": stdio_args(root)}


def build_vscode_server_entry(root: Path) -> dict[str, Any]:
    """VS Code's shape adds an explicit ``"type": "stdio"`` field."""
    return {"type": "stdio", "command": STDIO_COMMAND, "args": stdio_args(root)}


# --------------------------------------------------------------------------
# Host -> file target resolution
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class HostTarget:
    """Where a host's config lives and how HyoDo's entry is keyed inside it."""

    host: str
    path: Path
    key_path: tuple[str, str]
    entry_format: str  # "json" | "toml"
    verified: bool


def resolve_claude_desktop_path(platform: str, home: Path, appdata: str | None) -> Path:
    """Resolve Claude Desktop's config path for *platform* (``sys.platform`` value).

    macOS: ``~/Library/Application Support/Claude/claude_desktop_config.json``.
    Windows: ``%APPDATA%\\Claude\\claude_desktop_config.json`` (falls back to
    ``<home>/AppData/Roaming`` if ``appdata`` is unset). Anything else: the
    documented Linux convention, ``~/.config/Claude/claude_desktop_config.json``
    — Claude Desktop is not officially shipped for Linux; this path is
    documented, not verified against a live install.
    """
    if platform.startswith("darwin"):
        return home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
    if platform.startswith("win"):
        base = Path(appdata) if appdata else home / "AppData" / "Roaming"
        return base / "Claude" / "claude_desktop_config.json"
    return home / ".config" / "Claude" / "claude_desktop_config.json"


def detect_hosts(
    root: Path,
    *,
    platform: str | None = None,
    home: Path | None = None,
    appdata: str | None = None,
) -> dict[str, bool]:
    """Report which MCP hosts already look set up under *root* (never writes).

    "Detected" means the host's own directory (or, for ``claude-code``, its
    MCP config file) already exists — the same "presence, not content"
    signal ``hyodo/connect.py``'s ``detect()`` uses for ``.claude``. Used by
    ``hyodo start`` to narrow "connect which host now?" to hosts worth
    asking about.
    """
    if home is None:
        home = Path.home()
    claude_desktop_dir = host_target(
        "claude-desktop", root, platform=platform, home=home, appdata=appdata
    ).path.parent
    return {
        "claude-code": (root / ".claude").is_dir() or (root / ".mcp.json").is_file(),
        "claude-desktop": claude_desktop_dir.is_dir(),
        "cursor": (root / ".cursor").is_dir(),
        "vscode": (root / ".vscode").is_dir(),
        "codex": (home / ".codex").is_dir(),
    }


def host_target(
    host: str,
    root: Path,
    *,
    platform: str | None = None,
    home: Path | None = None,
    appdata: str | None = None,
) -> HostTarget:
    """Resolve *host*'s config file, key path, and format. ``root`` must be absolute.

    ``platform``/``home``/``appdata`` are injectable seams for tests
    (``claude-desktop`` is the only host whose path depends on them); real
    callers leave them ``None`` to read ``sys.platform``/``Path.home()``/
    ``os.environ["APPDATA"]``.
    """
    if platform is None:
        platform = sys.platform
    if home is None:
        home = Path.home()
    if host == "claude-code":
        return HostTarget(host, root / ".mcp.json", ("mcpServers", "hyodo"), "json", True)
    if host == "claude-desktop":
        if appdata is None:
            import os

            appdata = os.environ.get("APPDATA")
        path = resolve_claude_desktop_path(platform, home, appdata)
        return HostTarget(host, path, ("mcpServers", "hyodo"), "json", True)
    if host == "cursor":
        return HostTarget(
            host, root / ".cursor" / "mcp.json", ("mcpServers", "hyodo"), "json", True
        )
    if host == "vscode":
        return HostTarget(host, root / ".vscode" / "mcp.json", ("servers", "hyodo"), "json", True)
    if host == "codex":
        return HostTarget(
            host, home / ".codex" / "config.toml", ("mcp_servers", "hyodo"), "toml", False
        )
    raise ValueError(f"unknown host: {host}")


# --------------------------------------------------------------------------
# Content builders
# --------------------------------------------------------------------------


def _json_already_owned(existing: dict[str, Any] | None, key_path: tuple[str, str]) -> bool:
    if not isinstance(existing, dict):
        return False
    section = existing.get(key_path[0])
    entry = section.get(key_path[1]) if isinstance(section, dict) else None
    args = entry.get("args") if isinstance(entry, dict) else None
    if not isinstance(args, list) or not args or not isinstance(args[-1], str):
        return False
    root = Path(args[-1])
    return entry in (build_server_entry(root), build_vscode_server_entry(root))


def build_json_config(
    existing: dict[str, Any] | None, key_path: tuple[str, str], entry: dict[str, Any]
) -> dict[str, Any]:
    """Merge *entry* into ``existing[key_path[0]][key_path[1]]``, key-level.

    Every other top-level key and every other server already under
    ``key_path[0]`` is passed through unchanged.
    """
    config: dict[str, Any] = dict(existing) if isinstance(existing, dict) else {}
    top_key, leaf_key = key_path
    existing_section = config.get(top_key)
    section: dict[str, Any] = dict(existing_section) if isinstance(existing_section, dict) else {}
    section[leaf_key] = entry
    config[top_key] = section
    return config


def _toml_string(value: str) -> str:
    return json.dumps(value)  # TOML basic strings are a subset of JSON string escaping.


def _codex_toml_block(root: Path) -> str:
    args_toml = ", ".join(_toml_string(a) for a in stdio_args(root))
    return (
        f"{_TOML_MARKER_BEGIN}\n"
        "[mcp_servers.hyodo]\n"
        f"command = {_toml_string(STDIO_COMMAND)}\n"
        f"args = [{args_toml}]\n"
        f"{_TOML_MARKER_END}\n"
    )


_CODEX_OWNED = re.compile(
    rf"^{_TOML_MARKER_BEGIN}\n.*\n.*\nargs = (\[.*\])\n{_TOML_MARKER_END}(?:\n|\Z)", re.MULTILINE
)


def _codex_owned_span(text: str) -> tuple[int, int] | None:
    """Where the block that HyoDo wrote is, or ``None`` if *text* has no markers."""
    if _TOML_MARKER_BEGIN not in text and _TOML_MARKER_END not in text:
        return None
    problem = ValueError("its HyoDo markers are not around the one entry that HyoDo wrote")
    match = _CODEX_OWNED.search(text)
    if match is None or text.count(_TOML_MARKER_BEGIN) + text.count(_TOML_MARKER_END) != 2:
        raise problem
    try:
        args = tomllib.loads(f"args = {match[1]}")["args"]
        block = _codex_toml_block(Path(str(args[-1]) if args else ""))
        rest = tomllib.loads(text[: match.start()] + text[match.end() :], parse_float=str)
        servers = {**rest.get("mcp_servers", {}), **tomllib.loads(block)["mcp_servers"]}
        whole = tomllib.loads(text, parse_float=str)
    except (TypeError, ValueError, RecursionError) as exc:
        raise problem from exc
    # The same text inside a string, or a key after the end marker, changes the result.
    if match[0].rstrip("\n") != block.rstrip("\n") or {**rest, "mcp_servers": servers} != whole:
        raise problem
    return match.start(), match.end()


def build_codex_config(existing_text: str | None, root: Path) -> str:
    """Return the full ``~/.codex/config.toml`` content, marker-merged.

    Only a block that is exactly what HyoDo writes is replaced; the text around
    it stays. ``ValueError`` if markers are there, but not around such a block.
    """
    block = _codex_toml_block(root)
    if existing_text is None:
        return block
    owned = _codex_owned_span(existing_text)
    if owned is not None:
        return existing_text[: owned[0]] + block + existing_text[owned[1] :]
    separator = "" if existing_text == "" or existing_text.endswith("\n") else "\n"
    return existing_text + separator + block


def _toml_already_owned(existing_text: str | None) -> bool:
    return existing_text is not None and _TOML_MARKER_BEGIN in existing_text


# --------------------------------------------------------------------------
# Planning — dry run and --write share this.
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class HostPlan:
    """What ``mcp config <host>`` would do, or did."""

    host: str
    status: str  # "would_write" | "up_to_date" | "unobserved" | "unknown"
    message: str
    path: Path | None = None
    content: str = ""
    existed_before: bool = False
    will_change: bool = False
    needs_backup: bool = False
    backup: Path | None = None  # where the earlier file was copied to
    verified: bool = True
    deep_links: dict[str, str] = field(default_factory=dict)


def plan_host(
    host: str,
    root: Path,
    *,
    platform: str | None = None,
    home: Path | None = None,
    appdata: str | None = None,
) -> HostPlan:
    """Compute what ``mcp config`` would do for *host*, writing nothing."""
    if host in UNOBSERVED_HOSTS:
        return HostPlan(host=host, status="unobserved", message=CHATGPT_UNOBSERVED_MESSAGE)
    if host not in MCP_HOSTS:
        message = f"{UNKNOWN_HOST_MESSAGE_PREFIX}: {host}. Known hosts: {', '.join(ALL_HOSTS)}"
        return HostPlan(host=host, status="unknown", message=message)

    target = host_target(host, root, platform=platform, home=home, appdata=appdata)
    deep_links = {name: _build_deep_link(name, root) for name in DEEP_LINK_HOSTS if name == host}

    if target.entry_format == "json":
        existing = read_existing_object(target.path)
        current_text = read_existing_text(target.path)
        require_type(target.path, existing, target.key_path[0], dict)
        already_owned = _json_already_owned(existing, target.key_path)
        entry = build_vscode_server_entry(root) if host == "vscode" else build_server_entry(root)
        new_config = build_json_config(existing, target.key_path, entry)
        content = dump_object(target.path, new_config)
    else:  # toml (codex)
        current_text = read_existing_text(target.path, keep_line_ends=True)
        already_owned = _toml_already_owned(current_text)
        # Check the old text and the result: a server table that already exists
        # without the markers would make the merged file invalid.
        problem = "is not valid TOML"
        try:
            tomllib.loads(current_text or "")
            problem = "cannot be merged"
            content = with_line_ends(
                lambda text: build_codex_config(text, root), current_text or ""
            )
            tomllib.loads(content)
        except (ValueError, RecursionError) as exc:
            raise UnreadableConfigError(f"{target.path} {problem} ({exc})") from exc

    existed_before = current_text is not None
    will_change = current_text != content
    needs_backup = existed_before and not already_owned
    status = "would_write" if will_change else "up_to_date"
    message = (
        (
            f"{target.path} would be created"
            if not existed_before
            else f"{target.path} would be updated"
        )
        if will_change
        else f"{target.path} already up to date"
    )
    return HostPlan(
        host=host,
        status=status,
        message=message,
        path=target.path,
        content=content,
        existed_before=existed_before,
        will_change=will_change,
        needs_backup=needs_backup,
        verified=target.verified,
        deep_links=deep_links,
    )


def write_host(
    host: str,
    root: Path,
    *,
    platform: str | None = None,
    home: Path | None = None,
    appdata: str | None = None,
) -> HostPlan:
    """Write *host*'s config file (idempotent, ``.bak`` on first foreign write)."""
    plan = plan_host(host, root, platform=platform, home=home, appdata=appdata)
    if plan.status in ("unobserved", "unknown") or plan.path is None:
        return plan
    if not plan.will_change:
        return plan
    full = plan.path
    if plan.needs_backup:
        plan = replace(plan, backup=back_up(full))
    full.parent.mkdir(parents=True, exist_ok=True)
    write_text(full, plan.content)
    return plan


# --------------------------------------------------------------------------
# Deep links — documented one-click install URLs, never claimed tested.
# --------------------------------------------------------------------------


def vscode_deep_link(root: Path) -> str:
    """The documented VS Code one-click MCP install link for *root*."""
    payload = {"name": "hyodo", **build_server_entry(root)}
    return "vscode:mcp/install?" + quote(json.dumps(payload), safe="")


def cursor_deep_link(root: Path) -> str:
    """The documented Cursor one-click MCP install link for *root*."""
    encoded = base64.b64encode(json.dumps(build_server_entry(root)).encode("utf-8")).decode("ascii")
    return f"cursor://anysphere.cursor-deeplink/mcp/install?name=hyodo&config={encoded}"


def _build_deep_link(host: str, root: Path) -> str:
    if host == "vscode":
        return vscode_deep_link(root)
    if host == "cursor":
        return cursor_deep_link(root)
    raise ValueError(f"no deep link for host: {host}")
