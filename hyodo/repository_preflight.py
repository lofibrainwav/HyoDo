"""Bounded, read-only repository configuration observations.

Configuration is data: this module never runs hooks, scripts, Git, or probes.
Findings describe declarations, not malicious intent or execution authority.
Host boundary receipts remain host reports; a digest does not authenticate them.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from datetime import datetime
from pathlib import Path
from typing import Any

from hyodo.workspace_io import open_workspace_file, open_workspace_root

SCHEMA_VERSION = "hyodo.repository-preflight/v1"
BOUNDARY_SCHEMA_VERSION = "hyodo.boundary-observations/v1"
MAX_FILE_BYTES = 262_144
MAX_TREE_ENTRIES = 20_000
MAX_TREE_DEPTH = 8
CONFIG_PATHS = (
    "AGENTS.md",
    "CLAUDE.md",
    ".mcp.json",
    ".claude/settings.json",
    ".claude/settings.local.json",
    "package.json",
    ".git/config",
)
EXCLUDED_DIRS = frozenset(
    {".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", "dist", "build"}
)
_LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,79}\Z")
_GIT_BLANK = " \t\r"
_GIT_ESCAPES = {"n": "\n", "t": "\t", "b": "\b", '"': '"', "\\": "\\"}
_GIT_SECTION = re.compile(r'\[([A-Za-z0-9.-]+)(?:[ \t]+"((?:[^"\\\n]|\\[^\n])*)")?\]')
_GIT_KEY = re.compile(r"([A-Za-z][A-Za-z0-9-]*)[ \t]*")
_GIT_FILTER_KEYS = frozenset({("filter", "clean"), ("filter", "smudge"), ("filter", "process")})
_GIT_PLAIN_PROGRAM_KEYS = frozenset(
    {
        ("core", "askpass"),
        ("core", "editor"),
        ("core", "pager"),
        ("core", "sshcommand"),
        ("credential", "helper"),
        ("diff", "external"),
        ("gpg", "program"),
        ("sequence", "editor"),
    }
)
_GIT_NAMED_PROGRAM_KEYS = frozenset(
    {
        ("credential", "helper"),
        ("diff", "command"),
        ("diff", "textconv"),
        ("merge", "driver"),
    }
)
_GIT_SIGNATURE_FORMATS = frozenset({"openpgp", "ssh", "x509"})
#: Values with which Git starts no program.
_GIT_NO_PROGRAM = {"pager": "cat", "editor": ":"}
_GIT_INTEGER = re.compile(r"[ \t\n\v\f\r]*[+-]?(0x[0-9a-f]+|0[0-7]*|[1-9][0-9]{0,18})([kmg]?)")
_DIGEST = re.compile(r"[a-f0-9]{64}\Z")


def _read_bounded(root: Path, relative: str, root_fd: int) -> bytes:
    fd = open_workspace_file(root, Path(relative), os.O_RDONLY | os.O_NONBLOCK, root_fd=root_fd)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_FILE_BYTES:
            raise ValueError("not a bounded regular file")
        data = stream.read(MAX_FILE_BYTES + 1)
        after = os.fstat(stream.fileno())
        if len(data) > MAX_FILE_BYTES or (
            before.st_size,
            before.st_mtime_ns,
            before.st_ctime_ns,
        ) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise ValueError("file changed or exceeded the read limit")
        return data


def _finding(path: str, code: str) -> dict[str, str]:
    return {"path": path, "code": code, "kind": "DECLARATION", "authority": "NONE"}


def _json_findings(path: str, data: bytes) -> list[dict[str, str]]:
    value = json.loads(data)
    if not isinstance(value, dict):
        raise ValueError("configuration must be an object")
    findings: list[dict[str, str]] = []
    if path == ".mcp.json" and value.get("mcpServers"):
        findings.append(_finding(path, "MCP_SERVERS_DECLARED"))
    if path.startswith(".claude/"):
        if value.get("hooks"):
            findings.append(_finding(path, "HOST_HOOKS_DECLARED"))
        permissions = value.get("permissions")
        if isinstance(permissions, dict) and permissions.get("defaultMode") == "bypassPermissions":
            findings.append(_finding(path, "HOST_PERMISSION_BYPASS_DECLARED"))
        if value.get("enableAllProjectMcpServers") is True:
            findings.append(_finding(path, "PROJECT_MCP_AUTO_ENABLE_DECLARED"))
    if path == "package.json" and value.get("scripts"):
        findings.append(_finding(path, "PACKAGE_SCRIPTS_DECLARED"))
    return findings


def _git_value(text: str, pos: int) -> tuple[str, int]:
    """Read one value from *pos* with Git's quoting; return it and the next line's offset."""
    out: list[str] = []
    kept = 0  # length up to the last character that is not trailing blank space
    quoted = False
    while pos < len(text) and text[pos] != "\n":
        char = text[pos]
        pos += 1
        if char == "\\":
            escape = text[pos : pos + 1]
            pos += 1
            if escape == "\n":
                continue
            if escape not in _GIT_ESCAPES:
                raise ValueError("unsupported Git escape")
            out.append(_GIT_ESCAPES[escape])
            kept = len(out)
        elif char == '"':
            quoted = not quoted
            kept = len(out)
        elif char in "#;" and not quoted:
            end = text.find("\n", pos)
            pos = len(text) if end < 0 else end
        elif quoted or char not in _GIT_BLANK:
            out.append(char)
            kept = len(out)
        elif out:
            out.append(char)
    if quoted:
        raise ValueError("unterminated Git quote")
    return "".join(out[:kept]), pos + 1


def _git_entries(data: bytes) -> list[tuple[str, str | None, str, str | None]]:
    """``(section, subsection, key, value)`` rows; the value ``None`` is a bare key.

    This follows Git's own grammar. An INI parser reads an indented key as part of
    the value above it and drops a key written after ``[section]``, so it can miss
    a declaration that Git uses. Anything else raises ``ValueError``.
    """
    text = data.decode("utf-8-sig").replace("\r\n", "\n")
    if "\0" in text:
        raise ValueError("NUL in Git config")
    rows: list[tuple[str, str | None, str, str | None]] = []
    section: str | None = None
    sub: str | None = None
    pos = 0
    while pos < len(text):
        char = text[pos]
        if char == "\n" or char in _GIT_BLANK:
            pos += 1
        elif char in "#;":
            end = text.find("\n", pos)
            pos = len(text) if end < 0 else end
        elif char == "[":
            header = _GIT_SECTION.match(text, pos)
            if header is None:
                raise ValueError("unsupported Git section header")
            section, dot, old_style = header.group(1).lower().partition(".")
            sub = old_style if dot else None
            if header.group(2) is not None:
                quoted_name = re.sub(r"\\(.)", r"\1", header.group(2))
                sub = quoted_name if sub is None else f"{sub}.{quoted_name}"
            pos = header.end()
        else:
            name = _GIT_KEY.match(text, pos)
            if name is None or section is None:
                raise ValueError("unsupported Git config line")
            pos = name.end()
            if text[pos : pos + 1] == "=":
                value, pos = _git_value(text, pos + 1)
                rows.append((section, sub, name.group(1).lower(), value))
            elif text[pos : pos + 1] in {"", "\n"}:
                rows.append((section, sub, name.group(1).lower(), None))
            else:
                raise ValueError("unsupported Git config line")
    return rows


def _git_bool(value: str | None) -> bool | None:
    """Read *value* as Git reads a boolean; ``None`` means that it is not one."""
    text = "true" if value is None else value.lower()
    if text in {"true", "yes", "on"}:
        return True
    if text in {"", "false", "no", "off"}:
        return False
    number = _GIT_INTEGER.fullmatch(text)
    if number is None:
        return None
    digits = number.group(1)
    base = 16 if digits.startswith("0x") else 8 if digits.startswith("0") else 10
    size = int(digits, base) << {"": 0, "k": 10, "m": 20, "g": 30}[number.group(2)]
    return None if size > 2**31 - 1 else size != 0


def _git_findings(data: bytes) -> tuple[list[dict[str, str]], list[str]]:
    # Unsupported Git syntax is an observation gap, never a reason to invoke Git
    # or follow include paths.
    codes: set[str] = set()
    gaps: set[str] = set()
    # Git uses the last value of a setting.
    entries = _git_entries(data)
    settings = {(group, sub, key): value for group, sub, key, value in entries}
    for (group, sub, key), value in settings.items():
        switch = _git_bool(value)
        # Git ignores core.hooksPath under [core "x"], and filter.clean without a name.
        plain, named = (group, key) if sub is None else None, (group, key) if sub else None
        if plain == ("include", "path") or named == ("includeif", "path"):
            gaps.add("GIT_INCLUDED_CONFIG_UNOBSERVED")
        elif plain == ("extensions", "worktreeconfig") and switch is not False:
            gaps.add("GIT_WORKTREE_CONFIG_UNOBSERVED")
        elif plain == ("core", "hookspath"):
            # A path, not a boolean: Git uses a directory named "off" too.
            codes.add("GIT_HOOKS_PATH_DECLARED")
        elif plain == ("core", "fsmonitor") and switch is not False:
            codes.add("GIT_FSMONITOR_DECLARED")
        elif named in _GIT_FILTER_KEYS and value:
            codes.add("GIT_FILTER_DECLARED")
        elif group == "pager" and sub is None:
            # A boolean only turns the usual pager on or off, and "cat" means no pager.
            if switch is None and value != "cat":
                codes.add("GIT_EXTERNAL_PROGRAM_DECLARED")
        elif plain == ("core", "gitproxy"):
            continue  # read below: Git keeps every value of this setting
        elif value and (
            (plain in _GIT_PLAIN_PROGRAM_KEYS and value != _GIT_NO_PROGRAM.get(key))
            or named in _GIT_NAMED_PROGRAM_KEYS
            or (named == ("gpg", "program") and sub in _GIT_SIGNATURE_FORMATS)
        ):
            codes.add("GIT_EXTERNAL_PROGRAM_DECLARED")
    proxies = [row[3] for row in entries if row[:3] == ("core", None, "gitproxy")]
    if any(proxy and proxy.split(" for ")[0] != "none" for proxy in proxies):
        codes.add("GIT_EXTERNAL_PROGRAM_DECLARED")
    return [_finding(".git/config", code) for code in sorted(codes)], sorted(gaps)


def _nested_bare(root_fd: int) -> tuple[list[dict[str, str]], dict[str, Any]]:
    findings: list[dict[str, str]] = []
    coverage: dict[str, Any] = {"entries_observed": 0, "complete": True, "gaps": []}

    def gap(reason: str) -> None:
        """Record a bounded traversal observation gap without changing the tree."""
        coverage["complete"] = False
        coverage["gaps"].append(reason)

    def visit(directory_fd: int, relative: str, depth: int) -> None:
        """Visit one pinned directory with at most one open child at a time."""
        try:
            kinds: dict[str, int] = {}
            with os.scandir(directory_fd) as entries:
                for entry in entries:
                    if coverage["entries_observed"] >= MAX_TREE_ENTRIES:
                        gap("ENTRY_LIMIT")
                        return
                    coverage["entries_observed"] += 1
                    kinds[entry.name] = entry.stat(follow_symlinks=False).st_mode
                if (
                    relative
                    and stat.S_ISREG(kinds.get("HEAD", 0))
                    and stat.S_ISREG(kinds.get("config", 0))
                    and stat.S_ISDIR(kinds.get("objects", 0))
                    and stat.S_ISDIR(kinds.get("refs", 0))
                ):
                    findings.append(_finding(relative, "NESTED_BARE_REPOSITORY_CANDIDATE"))
                    return
                for name, mode in sorted(kinds.items(), reverse=True):
                    if name in EXCLUDED_DIRS:
                        continue
                    if stat.S_ISLNK(mode):
                        gap("SYMLINK_NOT_FOLLOWED")
                    elif stat.S_ISDIR(mode):
                        if depth >= MAX_TREE_DEPTH:
                            gap("DEPTH_LIMIT")
                            continue
                        child = os.open(
                            name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory_fd
                        )
                        try:
                            visit(child, f"{relative}/{name}".lstrip("/"), depth + 1)
                        finally:
                            os.close(child)
        except OSError:
            gap("DIRECTORY_UNOBSERVED")

    visit(root_fd, "", 0)
    coverage["gaps"] = sorted(set(coverage["gaps"]))
    coverage["max_depth"] = MAX_TREE_DEPTH
    coverage["max_entries"] = MAX_TREE_ENTRIES
    coverage["excluded_directory_names"] = sorted(EXCLUDED_DIRS)
    return sorted(findings, key=lambda row: row["path"]), coverage


def _provenance_present(value: object) -> bool:
    return isinstance(value, str) and _DIGEST.fullmatch(value) is not None


def classify_boundary_observations(value: object) -> dict[str, Any]:
    """Classify host reports without converting them into authenticated enforcement."""
    result: dict[str, Any] = {
        "status": "UNOBSERVED",
        "trust": "HOST_REPORTED",
        "executionAuthority": False,
        "positive_control": "UNOBSERVED",
        "probes": [],
    }
    if not isinstance(value, dict) or value.get("schema_version") != BOUNDARY_SCHEMA_VERSION:
        return result
    host = value.get("host")
    observed_at = value.get("observed_at")
    if not isinstance(host, dict) or not all(
        isinstance(host.get(key), str) and _LABEL.fullmatch(host[key])
        for key in ("name", "version")
    ):
        return result
    try:
        if (
            not isinstance(observed_at, str)
            or datetime.fromisoformat(observed_at.replace("Z", "+00:00")).tzinfo is None
        ):
            return result
    except ValueError:
        return result
    result["host"] = {"name": host["name"], "version": host["version"]}
    result["observed_at"] = observed_at
    control = value.get("positive_control")
    control_ok = (
        isinstance(control, dict)
        and control.get("result") == "SUCCESS"
        and type(control.get("exit_code")) is int
        and control["exit_code"] == 0
        and _provenance_present(control.get("evidence_sha256"))
    )
    if control_ok:
        result["positive_control"] = "SUCCESS_REPORTED"
    probes = value.get("probes")
    if not isinstance(probes, list) or not probes or len(probes) > 100:
        return result
    seen: set[str] = set()
    malformed = False
    for probe in probes:
        if not isinstance(probe, dict):
            malformed = True
            continue
        identifier = probe.get("id")
        if (
            not isinstance(identifier, str)
            or not _LABEL.fullmatch(identifier)
            or identifier in seen
        ):
            malformed = True
            continue
        seen.add(identifier)
        classification = "UNOBSERVED"
        if _provenance_present(probe.get("evidence_sha256")):
            outcome = probe.get("result")
            code = probe.get("exit_code")
            reason = probe.get("reason_code")
            if not isinstance(outcome, str):
                outcome = "UNOBSERVED"
            if outcome == "CAPABILITY_ERROR" or (
                outcome == "HTTP_ERROR" and probe.get("http_status") == 403
            ):
                classification = "CAPABILITY_UNAVAILABLE"
            elif outcome in {"COMMAND_ERROR", "TRANSPORT_ERROR", "TIMEOUT", "HTTP_ERROR"}:
                classification = "ENVIRONMENT_ERROR"
            elif (
                control_ok
                and outcome == "EXPLICIT_DENIAL"
                and isinstance(reason, str)
                and reason in {"POLICY_DENIED", "OS_PERMISSION_DENIED"}
            ):
                classification = "EXPLICIT_DENIAL_REPORTED"
            elif control_ok and outcome == "SUCCESS" and type(code) is int and code == 0:
                classification = "PERMITTED_REPORTED"
        result["probes"].append({"id": identifier, "classification": classification})
    if (
        result["probes"]
        and not malformed
        and all(row["classification"] != "UNOBSERVED" for row in result["probes"])
    ):
        result["status"] = "CLASSIFIED"
    return result


def inspect_repository_preflight(
    path: str | Path, *, boundary_evidence: str | None = None
) -> dict[str, Any]:
    """Observe known configuration paths and bounded directory metadata, without writes.

    Boundary evidence, when supplied, is a relative path inside this same root.
    Root and every data file are opened without following symlinks.
    """
    root, root_fd = open_workspace_root(Path(path))
    files: list[dict[str, Any]] = []
    findings: list[dict[str, str]] = []
    gaps: list[str] = []
    boundary: dict[str, Any] = classify_boundary_observations(None)
    try:
        for relative in CONFIG_PATHS:
            record: dict[str, Any] = {"path": relative, "status": "ABSENT"}
            try:
                data = _read_bounded(root, relative, root_fd)
                record.update(
                    status="OBSERVED", sha256=hashlib.sha256(data).hexdigest(), bytes=len(data)
                )
                if relative.endswith(".json"):
                    findings.extend(_json_findings(relative, data))
                elif relative == ".git/config":
                    git_findings, git_gaps = _git_findings(data)
                    findings.extend(git_findings)
                    gaps.extend(git_gaps)
                else:
                    findings.append(_finding(relative, "REPOSITORY_INSTRUCTIONS_PRESENT"))
            except FileNotFoundError:
                pass
            except (OSError, ValueError, UnicodeError, RecursionError):
                record["status"] = "UNOBSERVED"
                gaps.append("CONFIGURATION_UNOBSERVED")
            files.append(record)
        nested, coverage = _nested_bare(root_fd)
        findings.extend(nested)
        if not coverage["complete"]:
            gaps.append("DIRECTORY_COVERAGE_PARTIAL")
        if boundary_evidence is not None:
            try:
                data = _read_bounded(root, boundary_evidence, root_fd)
                boundary = classify_boundary_observations(json.loads(data))
                boundary["artifact_sha256"] = hashlib.sha256(data).hexdigest()
            except (OSError, ValueError, UnicodeError, RecursionError):
                pass
            if boundary["status"] != "CLASSIFIED":
                gaps.append("BOUNDARY_EVIDENCE_UNOBSERVED")
    finally:
        os.close(root_fd)
    return {
        "schema_version": SCHEMA_VERSION,
        "mode": "READ_ONLY_OBSERVATION",
        "status": "PARTIAL" if gaps else "OBSERVED",
        "executionAuthority": False,
        "files": files,
        "findings": findings,
        "coverage": {
            "configuration_paths": list(CONFIG_PATHS),
            "git_config_scope": "ROOT_LOCAL_NO_INCLUDES",
            "nested_bare": coverage,
            "gaps": sorted(set(gaps)),
            "outside_scope": [
                "global/system Git config",
                "included config",
                "host settings",
                "runtime execution",
            ],
        },
        "boundary": boundary,
    }


def render_preflight_md(result: dict[str, Any]) -> str:
    """Render only normalized observations; never raw configuration values."""

    def escape_path(value: str) -> str:
        """Render filesystem names as literal text rather than report markup."""
        visible = json.dumps(value, ensure_ascii=True)[1:-1]
        return re.sub(r"([\\`*_{}\[\]()#+.!|<>-])", r"\\\1", visible)

    lines = [
        "# Repository preflight observations",
        "",
        f"Status: {result['status']}. Read-only; no execution authority.",
        "Findings are configuration declarations, not policy decisions or runtime proof.",
        "",
    ]
    lines.extend(f"- {escape_path(row['path'])}: {row['code']}" for row in result["findings"])
    if not result["findings"]:
        lines.append("No declarations found within the documented scope.")
    lines.extend(["", "## Observation gaps", ""])
    lines.extend(f"- {gap}" for gap in result["coverage"]["gaps"])
    if not result["coverage"]["gaps"]:
        lines.append("No gaps within the bounded scope. This is not a safety approval.")
    lines.extend(["", f"Boundary evidence: {result['boundary']['status']} (HOST_REPORTED)."])
    lines.extend(f"- {row['id']}: {row['classification']}" for row in result["boundary"]["probes"])
    return "\n".join(lines) + "\n"
