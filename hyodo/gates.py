"""Bring-Your-Own-Gates: absorb a user's existing quality tools into HyoDo.

HyoDo does not reinvent linters, type checkers, or test runners. Instead a
checkout can register its own commands in ``.hyodo/gates.toml`` (schema
``hyodo.gates/v1``) and HyoDo will execute them as first-class gates,
attributing each one to a pillar (truth/goodness/beauty/benevolence/hyo/
eternity).

This module is intentionally standalone: it has no dependency on
``hyodo.cli`` so it can be wired into a CLI surface, a library caller, or a
future automation without pulling in Typer/Rich. Every result is an honest,
directly-observed subprocess outcome -- a missing binary is reported as
``SKIP``, never silently upgraded to ``PASS``.

A checkout's ``.hyodo/gates.toml`` can define arbitrary commands, so
`run_user_gates` records the command set it executes and refuses to run an
unreviewed or changed one silently (see `resolve_gate_trust`): the first set
seen for a checkout must be approved interactively or explicitly pre-approved
for automation, and any later fingerprint is ``SKIP`` (never ``PASS``)
non-interactively, or shown to an operator for approval interactively.

**What this does and does not cover.** It catches *drift* and first use: a
repository that changes what it runs after you started trusting it, or a fresh
checkout whose commands have not been reviewed yet. Running ``hyodo check`` on
an unreviewed checkout will show the exact commands interactively and refuse
to execute them without approval; automation must opt in explicitly with
``HYODO_GATES_TRUST_ALL=1``. Read ``.hyodo/gates.toml`` before approving a
repository you do not trust; this module controls execution, but it does not
judge whether an approved command is semantically safe.
"""

from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TextIO

from hyodo.json_input import parse_json
from hyodo.user_state import (
    USER_STATE_ENV_VAR,
    checkout_shadow,
    read_json,
    state_home_symlink,
    workspace_identity,
    workspace_state_path,
    write_json_private,
)
from hyodo.virtues import CANONICAL_VIRTUE_KEYS

try:
    import tomllib  # pyright: ignore[reportMissingImports]
except ImportError:  # pragma: no cover - py3.10 checkouts without tomllib
    try:
        import tomli as tomllib  # type: ignore[no-redef]  # pyright: ignore[reportMissingImports]
    except ImportError as exc:  # pragma: no cover - environment guard
        raise ImportError(
            "hyodo.gates requires Python 3.11+ (stdlib tomllib) or the "
            "'tomli' backport installed for Python 3.10."
        ) from exc

SCHEMA_ID = "hyodo.gates/v1"
VALID_PILLARS = frozenset(CANONICAL_VIRTUE_KEYS)
DEFAULT_TIMEOUT_SECONDS = 120
#: Budget for a full pytest run: HyoDo's own checkout pytest gate, and the
#: `timeout` written for pytest gates that `hyodo init` proposes. A gate with
#: no `timeout` key still gets `DEFAULT_TIMEOUT_SECONDS`.
PYTEST_GATE_TIMEOUT_SECONDS = 600
GATES_CONFIG_RELATIVE_PATH = Path(".hyodo") / "gates.toml"
GATE_MESSAGE_TAIL_CHARS = 200
#: `reason` of a gate that hit its timeout. The run did not observe whether
#: the gate passes, so it is UNOBSERVED (status SKIP), never FAIL.
GATE_REASON_TIMEOUT = "timeout"

# Trust-on-first-use receipt for the BYOG command set (see module docstring).
# It lives in per-user state (`hyodo.user_state`), never in the checkout: a
# repository can ship a `.hyodo/gates-trust.json` as easily as a gates.toml, so
# a file at GATES_TRUST_RELATIVE_PATH carries no authority and is only reported.
GATES_TRUST_RELATIVE_PATH = Path(".hyodo") / "gates-trust.json"
GATES_TRUST_STATE_NAME = "gates-trust.json"
GATES_TRUST_SCHEMA_ID = "hyodo.gates-trust/v2"
# Escape hatch for automation that already trusts its own checkout (CI
# operators reviewed the repo out-of-band, e.g. via normal PR review) --
# pre-approves the current command set without an interactive prompt.
GATES_TRUST_ENV_VAR = "HYODO_GATES_TRUST_ALL"
_TRUTHY_ENV_VALUES = frozenset({"1", "true", "yes", "on"})

# How a command set came to be approved, recorded so a reader can tell an
# operator who looked at the commands apart from automation that pre-approved
# them out-of-band. These are observations of what happened, not instructions.
TRUST_VIA_PREVIOUSLY_APPROVED = "previously-approved"
TRUST_VIA_ENV = f"env:{GATES_TRUST_ENV_VAR}"
TRUST_VIA_PROMPT = "prompt"
TRUST_VIA_NONE = "none"
# A host-attested approval recorded by `approve_gate_trust`, for example a
# host that collects its operator's consent somewhere other than this terminal.
# HyoDo records the label the host gives; it cannot verify the consent itself.
TRUST_VIA_EXTERNAL_PREFIX = "external:"
_EXTERNAL_LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,79}$")
_FINGERPRINT_RE = re.compile(r"^[0-9a-f]{64}$")

# Whether the trust receipt for this decision is actually on disk. A read-only
# or full checkout still runs the gates it was told to run; it just cannot
# remember the approval, and saying so beats silently re-prompting next time.
TRUST_PERSISTENCE_OBSERVED = "OBSERVED"
TRUST_PERSISTENCE_UNOBSERVED = "UNOBSERVED"

# What the previously approved command set was. The store records digests, not
# argv, so a differing fingerprint proves *that* the set changed and can never
# show *what* it was -- naming the old commands would be fabrication.
TRUST_PREVIOUS_NONE = "NONE"
TRUST_PREVIOUS_UNOBSERVED = "UNOBSERVED"

# Terminal control sequences a gates.toml string could smuggle into the
# approval prompt: ESC-introduced CSI / OSC / two-byte sequences, then any other
# C0 control, DEL, and C1 controls. Each match becomes one visible U+241B, so a
# hostile name or argv cannot move the cursor, erase lines, or retitle the
# terminal. Tab, LF and CR are not matched here; CR and LF are handled by
# `_PROMPT_LINE_BREAKS` below, and tab passes through unchanged.
_PROMPT_CONTROL_RE = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])"
    r"|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]"
)
_PROMPT_CONTROL_REPLACEMENT = "\u241b"
# CR and LF need no ESC to forge a line: CR returns the cursor to column 0 so
# later text overwrites the real argv on screen, and LF prints an extra
# "[pillar] name: command" line no gate has. Each becomes its visible Control
# Pictures glyph (U+240D / U+240A) so one gate always renders as one line.
_PROMPT_LINE_BREAKS = str.maketrans({"\r": "\u240d", "\n": "\u240a"})

# A leading token shaped like ``KEY=VALUE`` (POSIX env-prefix assignment) that
# must be separated from the executable when running with shell=False.
_ENV_ASSIGNMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
# Argument characters that mark a token as a glob pattern needing expansion.
_GLOB_CHARS = ("*", "?", "[")

_HEADER_COMMENT = (
    "# HyoDo Bring-Your-Own-Gates: absorb your existing tools as command gates.\n"
    "# Any of the six pillars may take a command gate. Lens evidence reads only\n"
    "# gates, so a pillar with no attributed gate is UNOBSERVED there; native\n"
    "# pillar metrics (hyodo/pillars.py) appear in `hyodo dashboard` only.\n"
    "# Detected gates below are typically truth/goodness/beauty, absorbed from\n"
    "# tools this checkout already runs."
)


class GatesConfigError(ValueError):
    """Raise when ``.hyodo/gates.toml`` exists but fails schema validation."""


@dataclass(frozen=True)
class UserGate:
    """One user-supplied quality gate absorbed from ``.hyodo/gates.toml``."""

    name: str
    pillar: str
    command: tuple[str, ...]
    timeout: int
    # Leading ``KEY=VALUE`` assignments peeled from the command so shell=False
    # can still honor ``VAR=value bin args``. Empty means no env-prefix syntax.
    env: tuple[str, ...] = ()
    # Non-zero exit codes the command uses to say "I could not observe" rather
    # than "I observed a failure". They become SKIP, never PASS, so the lens
    # stays UNOBSERVED instead of showing a FAIL that was never measured.
    unobserved_exit_codes: tuple[int, ...] = ()


@dataclass(frozen=True)
class GatesConfig:
    """Parsed and validated ``.hyodo/gates.toml`` contents."""

    schema: str
    gates: tuple[UserGate, ...]


@dataclass(frozen=True)
class UserGateResult:
    """Outcome of executing one absorbed user gate."""

    name: str
    pillar: str
    status: str
    message: str
    execution_observed: bool = False
    # Why a non-PASS/FAIL outcome happened, when HyoDo knows. Only
    # `GATE_REASON_TIMEOUT` today: the gate launched but its result was not
    # observed before the timeout.
    reason: str | None = None


def load_gates_config(root: Path) -> GatesConfig | None:
    """Load and validate ``.hyodo/gates.toml`` under *root*.

    Returns ``None`` when the file does not exist (Bring-Your-Own-Gates is an
    opt-in feature). Raises `GatesConfigError` for any structural or schema
    problem so a caller never silently runs zero gates while believing it ran
    the user's suite.
    """
    path = root / GATES_CONFIG_RELATIVE_PATH
    try:
        if not path.exists():
            return None
        raw_text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise GatesConfigError(f"{path}: could not read file: {exc}") from exc

    try:
        raw = tomllib.loads(raw_text)
    except (ValueError, RecursionError) as exc:
        raise GatesConfigError(f"{path}: invalid TOML: {exc}") from exc

    schema = raw.get("schema")
    if schema != SCHEMA_ID:
        raise GatesConfigError(f"{path}: unsupported schema {schema!r}; expected {SCHEMA_ID!r}")

    gates_table = raw.get("gates")
    if not isinstance(gates_table, dict) or not gates_table:
        raise GatesConfigError(f"{path}: no gates defined under [gates.<name>]")

    gates: list[UserGate] = []
    for name, spec in gates_table.items():
        gates.append(_parse_gate_spec(path, name, spec))

    return GatesConfig(schema=schema, gates=tuple(gates))


def _parse_gate_spec(path: Path, name: str, spec: Any) -> UserGate:
    if not isinstance(spec, dict):
        raise GatesConfigError(f"{path}: gate {name!r} must be a table")

    pillar = spec.get("pillar")
    if pillar not in VALID_PILLARS:
        raise GatesConfigError(
            f"{path}: gate {name!r} has invalid pillar {pillar!r}; "
            f"expected one of {sorted(VALID_PILLARS)}"
        )

    command = spec.get("command")
    if isinstance(command, str) and command.strip():
        tokens: list[str] = shlex.split(command)
    elif isinstance(command, list) and command and all(isinstance(part, str) for part in command):
        tokens = list(command)
    else:
        raise GatesConfigError(
            f"{path}: gate {name!r} is missing a valid 'command' "
            "(non-empty string or array of strings)"
        )

    # Peel leading KEY=VALUE assignments off the command. With shell=False the
    # subprocess module would otherwise treat the first ``KEY=VALUE`` as the
    # executable path (surfacing as ``"<KEY>=value not installed"``). Emulating
    # POSIX ``VAR=value bin args`` means these tokens become an env override
    # and the real executable stays ``command[0]``.
    env_tokens: list[str] = []
    while tokens and _ENV_ASSIGNMENT_RE.match(tokens[0]):
        env_tokens.append(tokens.pop(0))
    if not tokens:
        raise GatesConfigError(
            f"{path}: gate {name!r} command has only env assignments; missing executable after them"
        )

    command_tuple = tuple(tokens)
    if not command_tuple:
        raise GatesConfigError(f"{path}: gate {name!r} command resolved to zero arguments")

    timeout = spec.get("timeout", DEFAULT_TIMEOUT_SECONDS)
    if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0:
        raise GatesConfigError(f"{path}: gate {name!r} has invalid timeout {timeout!r}")

    unobserved = spec.get("unobserved_exit_codes", [])
    if not isinstance(unobserved, list) or not all(
        type(code) is int and 1 <= code <= 255 for code in unobserved
    ):
        raise GatesConfigError(
            f"{path}: gate {name!r} has invalid unobserved_exit_codes {unobserved!r}; "
            "expected an array of integers from 1 to 255"
        )

    return UserGate(
        name=name,
        pillar=pillar,
        command=command_tuple,
        timeout=timeout,
        env=tuple(env_tokens),
        unobserved_exit_codes=tuple(sorted(set(unobserved))),
    )


def _tail(text: str | None) -> str:
    return (text or "").strip()[-GATE_MESSAGE_TAIL_CHARS:]


def _failure_message(stdout: str | None, stderr: str | None) -> str:
    """Keep evidence from both streams within the existing message budget.

    A notice on stderr must not erase the failing test printed to stdout.
    Preserve the single-stream contract. When both streams have content,
    reserve space for each tail and give unused space to the other stream.
    """
    out = (stdout or "").strip()
    err = (stderr or "").strip()
    if not out or not err:
        return _tail(err or out)

    prefix = "stdout: "
    separator = " | stderr: "
    budget = GATE_MESSAGE_TAIL_CHARS - len(prefix) - len(separator)
    out_limit = budget // 2
    err_limit = budget - out_limit
    if len(out) < out_limit:
        err_limit += out_limit - len(out)
        out_limit = len(out)
    elif len(err) < err_limit:
        out_limit += err_limit - len(err)
        err_limit = len(err)

    def _excerpt(value: str, limit: int) -> str:
        if len(value) <= limit:
            return value
        if limit <= 1:
            return "…"[:limit]
        return "…" + value[-(limit - 1) :]

    return prefix + _excerpt(out, out_limit) + separator + _excerpt(err, err_limit)


def _coerce_stream_text(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def _timeout_message(
    stdout: str | bytes | None, stderr: str | bytes | None, timeout_seconds: float
) -> str:
    """Name the timeout and keep a bounded tail of partial output.

    A timeout means the result was not observed, so the message says so
    instead of reading like a failure.
    """
    headline = f"timeout after {timeout_seconds:g}s (result not observed)"
    detail = _failure_message(_coerce_stream_text(stdout), _coerce_stream_text(stderr))
    if not detail:
        return headline
    prefix = headline + ": "
    budget = GATE_MESSAGE_TAIL_CHARS - len(prefix)
    if len(detail) <= budget:
        return prefix + detail
    if budget <= 1:
        return headline
    return prefix + "…" + detail[-(budget - 1) :]


@dataclass(frozen=True)
class GateTrustDecision:
    """Outcome of `resolve_gate_trust` for one `.hyodo/gates.toml` command set."""

    approved: bool
    fingerprint: str
    reason: str
    via: str = TRUST_VIA_NONE
    persistence: str = TRUST_PERSISTENCE_UNOBSERVED
    previous: str = TRUST_PREVIOUS_NONE


def _fingerprint_payload(config: GatesConfig) -> list[dict[str, list[str]]]:
    """Return the executable-content view of *config* used for hashing.

    Only ``command``, its leading ``env`` prefix and any
    ``unobserved_exit_codes`` are included -- they decide what runs and
    whether a non-zero exit counts as FAIL. ``name`` and ``pillar`` are
    labels, not behavior, so renaming a gate without touching its command
    does not force re-approval. ``unobserved_exit_codes`` appears only when
    set, so existing approvals keep their fingerprint. Sorted so TOML key
    reordering never changes the hash.
    """
    entries: list[dict[str, list[Any]]] = []
    for gate in config.gates:
        entry: dict[str, list[Any]] = {"command": list(gate.command), "env": list(gate.env)}
        if gate.unobserved_exit_codes:
            entry["unobserved_exit_codes"] = list(gate.unobserved_exit_codes)
        entries.append(entry)
    entries.sort(
        key=lambda entry: (
            entry["command"],
            entry["env"],
            entry.get("unobserved_exit_codes", []),
        )
    )
    return entries


def compute_gate_set_fingerprint(config: GatesConfig) -> str:
    """Stable sha256 hex digest over the command set *config* would execute."""
    encoded = json.dumps(_fingerprint_payload(config), separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _env_truthy(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in _TRUTHY_ENV_VALUES


def gate_trust_env_preapproves() -> bool:
    """Whether `GATES_TRUST_ENV_VAR` would pre-approve a command set right now."""
    return _env_truthy(GATES_TRUST_ENV_VAR)


def _is_noninteractive() -> bool:
    """Best-effort detection of an automated (CI / no-terminal) environment.

    ``CI`` is the near-universal marker automation platforms set (GitHub
    Actions, GitLab, CircleCI, Travis, ...). A non-TTY stdin/stdout is the
    stronger structural signal and also covers being driven from an MCP
    server subprocess, which has no terminal to prompt at all.
    """
    if _env_truthy("CI"):
        return True
    try:
        return not (sys.stdin.isatty() and sys.stdout.isatty())
    except (AttributeError, ValueError):
        return True


def _load_gate_trust_store(root: Path) -> dict[str, Any]:
    """Read approvals from per-user state; the checkout's copy is never read."""
    data, _error = read_json(workspace_state_path(root, GATES_TRUST_STATE_NAME))
    approved = data.get("approved") if isinstance(data, dict) else None
    if (
        isinstance(data, dict)
        and data.get("workspace_id") == workspace_identity(root)
        and isinstance(approved, dict)
    ):
        return {"schema": GATES_TRUST_SCHEMA_ID, "approved": approved}
    return {"schema": GATES_TRUST_SCHEMA_ID, "approved": {}}


def _save_gate_trust_store(root: Path, store: dict[str, Any], fingerprint: str) -> str:
    """Write the trust receipt and report whether it can be read back.

    A read-only checkout still gets the approval it just made for *this* run;
    it simply cannot remember it for the next one. That is reported as
    `TRUST_PERSISTENCE_UNOBSERVED` rather than swallowed, because "approved,
    and the receipt is on disk" and "approved, and nothing was recorded" are
    different facts for anyone reading the run afterwards. Confirmed by
    re-reading the file, not by the write returning without raising.
    """
    try:
        write_json_private(
            root,
            GATES_TRUST_STATE_NAME,
            {**store, "workspace_id": workspace_identity(root)},
        )
    except OSError:
        return TRUST_PERSISTENCE_UNOBSERVED
    readback = _load_gate_trust_store(root)
    if fingerprint in readback["approved"]:
        return TRUST_PERSISTENCE_OBSERVED
    return TRUST_PERSISTENCE_UNOBSERVED


def _remember_gate_trust(root: Path, store: dict[str, Any], fingerprint: str, *, via: str) -> str:
    store["approved"][fingerprint] = {
        "approved_at": datetime.now(timezone.utc).isoformat(),
        "via": via,
    }
    return _save_gate_trust_store(root, store, fingerprint)


@dataclass(frozen=True)
class GateTrustApproval:
    """Outcome of `approve_gate_trust` for one command-set fingerprint.

    ``approved`` is true only when *fingerprint* is the fingerprint of the
    command set the caller named and that fingerprint is now recorded as
    approved. ``persistence`` is `TRUST_PERSISTENCE_OBSERVED` only when a
    re-read of per-user state shows it.
    """

    approved: bool
    fingerprint: str
    expected: str
    via: str
    persistence: str
    reason: str


def approve_gate_trust(
    config: GatesConfig, root: Path, fingerprint: str, *, label: str
) -> GateTrustApproval:
    """Record a host-attested approval for exactly *config*'s command set.

    For hosts that gather their operator's consent outside this terminal (a
    signed approval, a review step) and need ``hyodo check`` to stop asking.
    The approval is bound to one fingerprint: *fingerprint* must equal the
    fingerprint of *config*, the command set the operator was shown, or
    nothing is written. A later change to ``.hyodo/gates.toml`` produces a
    new fingerprint, which stays unapproved until approved again.

    This is no wider than `GATES_TRUST_ENV_VAR`, which approves whatever set
    is present, and it is narrower in one way: it cannot approve a set the
    operator did not see. HyoDo cannot verify that a person approved; the
    host owns that, and the recorded ``via`` names the host's label so a
    reader can tell it apart from a prompt approval. An existing approval of
    the same fingerprint is kept as recorded and not overwritten.
    """
    if not _EXTERNAL_LABEL_RE.match(label):
        raise ValueError(
            f"invalid approval label {label!r}: 1-80 characters of letters, digits, '.', "
            "'_', ':' or '-', starting with a letter or digit"
        )
    via = f"{TRUST_VIA_EXTERNAL_PREFIX}{label}"
    expected = compute_gate_set_fingerprint(config)
    if not _FINGERPRINT_RE.match(fingerprint) or fingerprint != expected:
        return GateTrustApproval(
            False,
            fingerprint,
            expected,
            via=TRUST_VIA_NONE,
            persistence=TRUST_PERSISTENCE_UNOBSERVED,
            reason="fingerprint does not match the named command set; nothing was recorded",
        )
    store = _load_gate_trust_store(root)
    prior = store["approved"].get(fingerprint)
    if prior is not None:
        prior_via = (
            str(prior.get("via", TRUST_VIA_NONE)) if isinstance(prior, dict) else TRUST_VIA_NONE
        )
        return GateTrustApproval(
            True,
            fingerprint,
            expected,
            via=prior_via,
            persistence=TRUST_PERSISTENCE_OBSERVED,
            reason="command set was already approved; the earlier record is kept",
        )
    persistence = _remember_gate_trust(root, store, fingerprint, via=via)
    return GateTrustApproval(
        persistence == TRUST_PERSISTENCE_OBSERVED,
        fingerprint,
        expected,
        via=via,
        persistence=persistence,
        reason="approved by host attestation"
        if persistence == TRUST_PERSISTENCE_OBSERVED
        else _unrecorded_reason(),
    )


def _unrecorded_reason() -> str:
    """Name why an approval could not be recorded, when the cause is known."""
    link = state_home_symlink()
    if link is not None:
        return (
            f"approval was not recorded: the state home path contains a symlink ({link}); "
            "HyoDo never writes authority state through a symlink. Point "
            f"{USER_STATE_ENV_VAR} at the resolved path"
        )
    return "approval could not be read back from per-user state"


def gate_trust_status(config: GatesConfig, root: Path) -> dict[str, Any]:
    """Describe *config*'s command set and whether *root* has approved it.

    Read-only: never prompts, never records, never runs a gate.
    """
    fingerprint = compute_gate_set_fingerprint(config)
    approved = _load_gate_trust_store(root)["approved"]
    entry = approved.get(fingerprint)
    return {
        "fingerprint": fingerprint,
        "approved": entry is not None,
        "via": (
            str(entry.get("via", TRUST_VIA_NONE)) if isinstance(entry, dict) else TRUST_VIA_NONE
        )
        if entry is not None
        else None,
        "gates": [
            {"name": gate.name, "pillar": gate.pillar, "command": format_gate_command(gate)}
            for gate in config.gates
        ],
    }


@dataclass(frozen=True)
class GateTrustRevocation:
    """Outcome of `revoke_gate_trust` for one workspace's BYOG approvals.

    ``removed`` maps each withdrawn fingerprint to the ``via`` it was recorded
    with, so a reader can see whether an operator's prompt approval or an
    environment pre-approval was withdrawn. ``persistence`` is
    `TRUST_PERSISTENCE_OBSERVED` only when a re-read of per-user state shows
    none of the removed fingerprints still approved.
    """

    removed: dict[str, str]
    remaining: int
    persistence: str


def revoke_gate_trust(root: Path, *, env_only: bool = False) -> GateTrustRevocation:
    """Withdraw recorded BYOG approvals for *root* from per-user state.

    An approval recorded via `GATES_TRUST_ENV_VAR` outlives the variable: it
    is a receipt, and unsetting the variable does not remove it. This is the
    explicit way to take it back. With *env_only*, only approvals whose
    ``via`` is the environment pre-approval are removed and operator prompt
    approvals are kept; otherwise every approval for the workspace is removed.
    When nothing remains the state file is deleted rather than left empty.

    The checkout's own `GATES_TRUST_RELATIVE_PATH` is never touched: it never
    granted anything, so there is nothing in it to revoke.
    """
    path = workspace_state_path(root, GATES_TRUST_STATE_NAME)
    approved = _load_gate_trust_store(root)["approved"]
    removed = {
        fingerprint: str(entry.get("via", TRUST_VIA_NONE))
        if isinstance(entry, dict)
        else TRUST_VIA_NONE
        for fingerprint, entry in approved.items()
        if not env_only or (isinstance(entry, dict) and entry.get("via") == TRUST_VIA_ENV)
    }
    kept = {fp: entry for fp, entry in approved.items() if fp not in removed}
    try:
        if kept and removed:
            write_json_private(
                root,
                GATES_TRUST_STATE_NAME,
                {
                    "schema": GATES_TRUST_SCHEMA_ID,
                    "approved": kept,
                    "workspace_id": workspace_identity(root),
                },
            )
        elif path.exists() or path.is_symlink():
            # Also clears a malformed or foreign-workspace file: it approved
            # nothing, and leaving it would only confuse the next reader.
            path.unlink()
    except OSError:
        return GateTrustRevocation(removed, len(kept), TRUST_PERSISTENCE_UNOBSERVED)
    readback = _load_gate_trust_store(root)["approved"]
    persistence = (
        TRUST_PERSISTENCE_UNOBSERVED
        if any(fingerprint in readback for fingerprint in removed)
        else TRUST_PERSISTENCE_OBSERVED
    )
    return GateTrustRevocation(removed, len(readback), persistence)


def format_gate_command(gate: UserGate) -> str:
    """Render the exact argv (with any env prefix) a gate would execute."""
    env_prefix = " ".join(gate.env) + " " if gate.env else ""
    return f"{env_prefix}{' '.join(gate.command)}"


def _sanitize_for_prompt(text: str) -> str:
    """Neutralize terminal control sequences before *text* reaches the prompt.

    The approval prompt is the one place an operator decides what runs, so a
    gates.toml string must render as inert characters: an escape sequence that
    moved the cursor or erased a line could show one command while another is
    approved. Only the display is changed; the fingerprint still covers the
    exact bytes that would execute.
    """
    return _PROMPT_CONTROL_RE.sub(_PROMPT_CONTROL_REPLACEMENT, text).translate(_PROMPT_LINE_BREAKS)


def sanitize_gate_text(text: str) -> str:
    """Render gates.toml text inert for a terminal (same rule as the prompt)."""
    return _sanitize_for_prompt(text)


def _prompt_gate_trust(config: GatesConfig, fingerprint: str) -> bool:
    """Show the exact commands about to run and ask an operator to approve.

    Uses plain ``print``/``input`` (no Rich/Typer) to keep this module
    standalone -- see the module docstring.
    """
    print("HyoDo Bring-Your-Own-Gates: .hyodo/gates.toml command set changed or is new.")
    for gate in config.gates:
        # `pillar` is allow-listed at parse time and `fingerprint` is hex; name
        # and argv are free-form repository text and must not drive the terminal.
        name = _sanitize_for_prompt(gate.name)
        command = _sanitize_for_prompt(format_gate_command(gate))
        print(f"  [{gate.pillar}] {name}: {command}")
    print(f"  fingerprint: {fingerprint}")
    try:
        answer = input("Trust and run this command set now? [y/N] ")
    except EOFError:
        return False
    return answer.strip().lower() in {"y", "yes"}


CHECKOUT_TRUST_IGNORED_NOTE = (
    "checkout-local .hyodo/gates-trust.json ignored: a receipt the checkout can "
    "write carries no authority"
)


def resolve_gate_trust(config: GatesConfig, root: Path) -> GateTrustDecision:
    """Decide whether *config*'s command set may execute against *root*.

    Approvals are read only from per-user state (see `hyodo.user_state`). A
    `.hyodo/gates-trust.json` inside the checkout is never read; when one is
    present the decision says so, so a reader never mistakes it for the
    approval that was honored.
    """
    decision = _resolve_gate_trust(config, root)
    if checkout_shadow(root, GATES_TRUST_RELATIVE_PATH):
        return replace(decision, reason=f"{decision.reason}; {CHECKOUT_TRUST_IGNORED_NOTE}")
    return decision


def _resolve_gate_trust(config: GatesConfig, root: Path) -> GateTrustDecision:
    """Decide whether *config*'s command set may execute against *root*.

    Explicit approval is required before any command-set fingerprint is
    executed. Any unapproved fingerprint is never executed silently:
    - non-interactively (CI, or no attached terminal) it is refused unless
      `GATES_TRUST_ENV_VAR` pre-approves it.
    - interactively, the operator is shown the exact commands and asked.
    """
    fingerprint = compute_gate_set_fingerprint(config)
    store = _load_gate_trust_store(root)
    approved = store["approved"]
    # The store holds digests, never argv. When some other set was approved
    # before, that set can be proven to differ and can never be displayed.
    previous = TRUST_PREVIOUS_UNOBSERVED if approved else TRUST_PREVIOUS_NONE

    if fingerprint in approved:
        return GateTrustDecision(
            True,
            fingerprint,
            "previously approved command set",
            via=TRUST_VIA_PREVIOUSLY_APPROVED,
            persistence=TRUST_PERSISTENCE_OBSERVED,
            previous=previous,
        )

    if gate_trust_env_preapproves():
        persistence = _remember_gate_trust(root, store, fingerprint, via=TRUST_VIA_ENV)
        return GateTrustDecision(
            True,
            fingerprint,
            f"pre-approved via {GATES_TRUST_ENV_VAR}",
            via=TRUST_VIA_ENV,
            persistence=persistence,
            previous=previous,
        )

    if _is_noninteractive():
        # Deliberately does not name the environment variable that would skip
        # this refusal: an error message is read by whoever is blocked, and a
        # ready-made bypass printed next to a security decision gets pasted.
        # The variable stays documented for operators who choose it on purpose.
        unapproved = (
            "no command set has been approved for this checkout yet"
            if previous == TRUST_PREVIOUS_NONE
            else "this command set differs from the approved one, whose commands are "
            "UNOBSERVED (only its fingerprint was recorded)"
        )
        return GateTrustDecision(
            False,
            fingerprint,
            f"gates.toml command set is not approved -- {unapproved}; run "
            "`hyodo check` in a terminal to review the exact commands and record approval",
            via=TRUST_VIA_NONE,
            persistence=TRUST_PERSISTENCE_UNOBSERVED,
            previous=previous,
        )

    if _prompt_gate_trust(config, fingerprint):
        persistence = _remember_gate_trust(root, store, fingerprint, via=TRUST_VIA_PROMPT)
        return GateTrustDecision(
            True,
            fingerprint,
            "approved interactively",
            via=TRUST_VIA_PROMPT,
            persistence=persistence,
            previous=previous,
        )

    return GateTrustDecision(
        False,
        fingerprint,
        "declined interactively",
        via=TRUST_VIA_NONE,
        persistence=TRUST_PERSISTENCE_UNOBSERVED,
        previous=previous,
    )


def run_user_gates(config: GatesConfig, root: Path, verbose: bool = False) -> list[UserGateResult]:
    """Execute every gate in *config* against *root* and report honest outcomes.

    The command set is gated by `resolve_gate_trust` first -- an unapproved
    (new-drifted) set never reaches `subprocess.run`; every gate in *config*
    is reported ``SKIP`` with the trust reason instead, never ``PASS``.
    """
    return run_user_gates_with_trust(config, root, verbose=verbose)[1]


def run_user_gates_with_trust(
    config: GatesConfig,
    root: Path,
    verbose: bool = False,
    progress: GateProgress | None = None,
) -> tuple[GateTrustDecision, list[UserGateResult]]:
    """Same as `run_user_gates`, also returning how the command set was trusted.

    Callers that report on a run (the CLI) need the trust decision itself --
    how approval was obtained, whether the receipt persisted, and the exact
    commands that were refused -- none of which survives being flattened into
    a per-gate message.

    *progress*, when given, is told when the run starts and when each gate
    starts and finishes, so a long gate does not look like a frozen terminal.
    It only observes; it never changes a result.
    """
    trust = resolve_gate_trust(config, root)
    if not trust.approved:
        return trust, [
            UserGateResult(gate.name, gate.pillar, "SKIP", trust.reason) for gate in config.gates
        ]
    if progress is None:
        return trust, [_run_one_gate(gate, root, verbose=verbose) for gate in config.gates]
    total = len(config.gates)
    progress.run_started(total, trust.reason)
    results: list[UserGateResult] = []
    for index, gate in enumerate(config.gates, start=1):
        progress.gate_started(index, total, gate)
        try:
            result = _run_one_gate(gate, root, verbose=verbose)
        finally:
            progress.gate_stopped()
        progress.gate_finished(index, total, result)
        results.append(result)
    return trust, results


class GateProgress:
    """Plain-text progress lines for a gate run, written to *stream*.

    The default stream is stderr so stdout (and any ``--json`` document on it)
    is never touched. While a gate runs, a heartbeat line reports the elapsed
    time every *heartbeat_seconds*; the subprocess is still captured, so this
    reports that the gate is running, never what it has done so far.
    """

    def __init__(
        self,
        stream: TextIO | None = None,
        *,
        heartbeat_seconds: float = 30.0,
        clock: Any = time.monotonic,
    ) -> None:
        self._stream = stream
        self._heartbeat_seconds = heartbeat_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._stop: threading.Event | None = None
        self._thread: threading.Thread | None = None
        self._started_at = 0.0

    def _write(self, line: str) -> None:
        stream = self._stream if self._stream is not None else sys.stderr
        with self._lock:
            try:
                stream.write(line + "\n")
                stream.flush()
            except (OSError, ValueError):
                # A closed or broken progress stream must not fail the gates.
                pass

    def run_started(self, total: int, reason: str) -> None:
        """Announce that the trusted command set is about to run *total* gates."""
        noun = "gate" if total == 1 else "gates"
        self._write(f"HyoDo: command set trusted ({reason}) -- running {total} {noun}")

    def gate_started(self, index: int, total: int, gate: UserGate) -> None:
        """Announce gate *index* of *total* and start its elapsed-time heartbeat."""
        name = _sanitize_for_prompt(gate.name)
        self._write(f"[{index}/{total}] {name} ({gate.pillar}) ...")
        self._started_at = self._clock()
        if self._heartbeat_seconds <= 0:
            return
        stop = threading.Event()
        self._stop = stop
        self._thread = threading.Thread(
            target=self._heartbeat, args=(index, total, name, stop), daemon=True
        )
        self._thread.start()

    def _heartbeat(self, index: int, total: int, name: str, stop: threading.Event) -> None:
        while not stop.wait(self._heartbeat_seconds):
            elapsed = self._clock() - self._started_at
            self._write(f"[{index}/{total}] {name} still running ({_format_elapsed(elapsed)})")

    def gate_stopped(self) -> None:
        """Stop and join the heartbeat so no line follows the gate's result."""
        if self._stop is not None:
            self._stop.set()
        if self._thread is not None:
            self._thread.join()
        self._stop = None
        self._thread = None

    def gate_finished(self, index: int, total: int, result: UserGateResult) -> None:
        """Report gate *index*'s observed status and elapsed time."""
        elapsed = self._clock() - self._started_at
        name = _sanitize_for_prompt(result.name)
        self._write(f"[{index}/{total}] {name}: {result.status} ({_format_elapsed(elapsed)})")


def _format_elapsed(seconds: float) -> str:
    whole = max(0, int(seconds))
    minutes, secs = divmod(whole, 60)
    return f"{minutes}m{secs:02d}s" if minutes else f"{secs}s"


def _expand_glob_args(args: tuple[str, ...], root: Path) -> list[str]:
    """Expand wildcard args relative to *root* (POSIX nullglob=off).

    Only arguments containing ``*``, ``?`` or ``[`` are treated as patterns;
    literal arguments are passed through untouched. Zero matches keep the
    original literal so a stray pattern is surfaced to the underlying tool
    rather than dropped silently.

    ``glob.glob(..., root_dir=...)`` is not a sandbox: an absolute pattern
    (e.g. ``/etc/*``) ignores ``root_dir`` entirely and a ``../`` pattern can
    walk above *root*. Absolute patterns are therefore never expanded (kept
    literal), and relative-pattern matches are filtered to those that resolve
    to a path inside *root* before being accepted.
    """
    resolved_root = root.resolve()
    expanded: list[str] = []
    for arg in args:
        if any(ch in arg for ch in _GLOB_CHARS):
            if os.path.isabs(arg):
                expanded.append(arg)
                continue
            matches = sorted(glob.glob(arg, root_dir=str(root)))
            in_root_matches = [
                match for match in matches if _is_within_root(root, match, resolved_root)
            ]
            expanded.extend(in_root_matches if in_root_matches else [arg])
        else:
            expanded.append(arg)
    return expanded


def _is_within_root(root: Path, match: str, resolved_root: Path) -> bool:
    """Return whether *match* (relative to *root*) resolves inside *root*."""
    resolved_match = (root / match).resolve()
    return resolved_match == resolved_root or resolved_root in resolved_match.parents


#: Set to "1" for every approved gate unless the caller's environment already
#: sets it (any value, including empty, is kept) or the gate's own
#: ``KEY=VALUE`` prefix sets it. A Python gate (pytest, an import) otherwise
#: writes `__pycache__/*.pyc` into a checkout that has no `.gitignore`, and the
#: tree-integrity comparison -- which stays exactly as strict -- then reports
#: the first run as "target tree changed during the run" (issue #687). It only
#: stops CPython's implicit cache writes; anything a gate writes on purpose,
#: including a `.pyc`, is still a change.
BYTECODE_ENV_VAR = "PYTHONDONTWRITEBYTECODE"


def _build_env(env_tokens: tuple[str, ...]) -> dict[str, str] | None:
    """The gate's environment: ``os.environ``, `BYTECODE_ENV_VAR`, then the
    gate's leading ``KEY=VALUE`` assignments, in increasing precedence.
    """
    merged = dict(os.environ)
    merged.setdefault(BYTECODE_ENV_VAR, "1")
    for token in env_tokens:
        key, _, value = token.partition("=")
        merged[key] = value
    return merged


def _run_one_gate(gate: UserGate, root: Path, *, verbose: bool) -> UserGateResult:
    binary = gate.command[0]
    # subprocess runs with cwd=root; a checkout-relative executable must be
    # probed from that same directory or an existing gate is falsely SKIPped.
    probe = (
        str(root.absolute() / binary) if not os.path.isabs(binary) and os.sep in binary else binary
    )
    if shutil.which(probe) is None:
        return UserGateResult(gate.name, gate.pillar, "SKIP", f"{binary} not installed")

    args = _expand_glob_args(gate.command, root)
    env = _build_env(gate.env)

    try:
        completed = subprocess.run(
            args,
            cwd=root,
            capture_output=True,
            text=True,
            timeout=gate.timeout,
            env=env,
            shell=False,
        )
    except FileNotFoundError:
        return UserGateResult(gate.name, gate.pillar, "SKIP", f"{binary} not installed")
    except subprocess.TimeoutExpired as exc:
        # The gate ran out of time before it said pass or fail: UNOBSERVED
        # (SKIP, like `unobserved_exit_codes`), never an observed FAIL.
        return UserGateResult(
            gate.name,
            gate.pillar,
            "SKIP",
            _timeout_message(exc.stdout, exc.stderr, gate.timeout),
            execution_observed=True,
            reason=GATE_REASON_TIMEOUT,
        )

    if completed.returncode == 0:
        message = _tail(completed.stdout) if verbose else ""
        return UserGateResult(
            gate.name, gate.pillar, "PASS", message or "ok", execution_observed=True
        )

    message = _failure_message(completed.stdout, completed.stderr)
    if completed.returncode in gate.unobserved_exit_codes:
        detail = f"UNOBSERVED (exit code {completed.returncode})"
        return UserGateResult(
            gate.name,
            gate.pillar,
            "SKIP",
            f"{detail}: {message}" if message else detail,
            execution_observed=True,
        )
    return UserGateResult(
        gate.name,
        gate.pillar,
        "FAIL",
        message or f"exit code {completed.returncode}",
        execution_observed=True,
    )


#: Python tools HyoDo proposes from `pyproject.toml`: gate name, pillar,
#: command, and the `[tool.<name>]` table that configures it.
_PYPROJECT_TOOLS: tuple[tuple[str, str, str], ...] = (
    ("pytest", "truth", "pytest -q"),
    ("mypy", "truth", "mypy"),
    ("pyright", "truth", "pyright"),
    ("ruff", "beauty", "ruff check"),
)
_REQUIREMENT_NAME_RE = re.compile(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)")


def _requirement_name(spec: object) -> str | None:
    """The normalized (PEP 503) project name of a requirement string."""
    if not isinstance(spec, str):
        return None
    match = _REQUIREMENT_NAME_RE.match(spec)
    if match is None:
        return None
    return re.sub(r"[-_.]+", "-", match.group(1)).lower()


def _names_tool(name: str | None, tool: str) -> bool:
    # A pytest plugin cannot run without pytest, so it declares pytest too.
    # `mypy-extensions` is a runtime library, not mypy: the other tools match
    # only their exact name.
    if name is None:
        return False
    return name == tool or (tool == "pytest" and name.startswith("pytest-"))


def _table(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _pyproject_dependency_lists(data: dict[str, Any]) -> list[tuple[str, list[str]]]:
    """Every dependency list a pyproject.toml can carry, as (label, names)."""
    found: list[tuple[str, list[str]]] = []

    def _add(label: str, entries: object) -> None:
        if isinstance(entries, list):
            names = [_requirement_name(entry) for entry in entries]
        elif isinstance(entries, dict):
            names = [_requirement_name(key) for key in entries]
        else:
            return
        found.append((label, [name for name in names if name]))

    project = _table(data.get("project"))
    _add("[project] dependencies", project.get("dependencies"))
    for group, entries in _table(project.get("optional-dependencies")).items():
        _add(f"[project.optional-dependencies] {group}", entries)
    for group, entries in _table(data.get("dependency-groups")).items():
        _add(f"[dependency-groups] {group}", entries)
    tool = _table(data.get("tool"))
    poetry = _table(tool.get("poetry"))
    _add("[tool.poetry.dependencies]", poetry.get("dependencies"))
    _add("[tool.poetry.dev-dependencies]", poetry.get("dev-dependencies"))
    for group, spec in _table(poetry.get("group")).items():
        _add(f"[tool.poetry.group.{group}.dependencies]", _table(spec).get("dependencies"))
    for env, spec in _table(_table(tool.get("hatch")).get("envs")).items():
        _add(f"[tool.hatch.envs.{env}]", _table(spec).get("dependencies"))
        _add(f"[tool.hatch.envs.{env}]", _table(spec).get("extra-dependencies"))
    for group, entries in _table(_table(tool.get("pdm")).get("dev-dependencies")).items():
        _add(f"[tool.pdm.dev-dependencies] {group}", entries)
    for manager in ("uv", "rye"):
        _add(
            f"[tool.{manager}] dev-dependencies",
            _table(tool.get(manager)).get("dev-dependencies"),
        )
    return found


def _not_utf8_problem(display: str, exc: UnicodeDecodeError) -> str:
    return (
        f"{display} is not UTF-8 text ({exc.reason} at byte {exc.start}); "
        "HyoDo did not use it to propose gates."
    )


def _report(problems: list[str] | None, problem: str) -> None:
    if problems is not None:
        problems.append(problem)


def _read_utf8(path: Path, display: str, problems: list[str] | None) -> str | None:
    """Read *path* as strict UTF-8, the way the tools that own it do, or report why not."""
    try:
        raw = path.read_bytes()
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
        _report(
            problems,
            f"{display} could not be read ({reason}); HyoDo did not use it to propose gates.",
        )
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        _report(problems, _not_utf8_problem(display, exc))
        return None


def _read_pyproject(path: Path, display: str, problems: list[str] | None) -> dict[str, Any] | None:
    """Parse *path* exactly as TOML tools (pytest included) read it, or report why not."""
    text = _read_utf8(path, display, problems)
    if text is None:
        return None
    if text.startswith("\ufeff"):
        _report(
            problems,
            f"{display} starts with a UTF-8 byte-order mark, which TOML parsers "
            "(pytest's included) reject; HyoDo did not use it to propose gates.",
        )
        return None
    try:
        return tomllib.loads(text)
    except (ValueError, RecursionError) as exc:
        _report(
            problems,
            f"{display} is not valid TOML ({exc}); HyoDo did not use it to propose gates.",
        )
        return None


def _pyproject_tool_reasons(path: Path, display: str, problems: list[str] | None) -> dict[str, str]:
    """Map each `_PYPROJECT_TOOLS` name that *path* declares to why it counts.

    A declaration is a `[tool.<name>]` table or the tool in a dependency list.
    A comment, a description, a script line or any other string never counts:
    the file is parsed, not searched.
    """
    if not path.is_file():
        return {}
    data = _read_pyproject(path, display, problems)
    if data is None:
        return {}
    tool_tables = _table(data.get("tool"))
    dependency_lists = _pyproject_dependency_lists(data)
    reasons: dict[str, str] = {}
    for tool, _pillar, _command in _PYPROJECT_TOOLS:
        table = tool_tables.get(tool)
        if isinstance(table, dict):
            if tool == "pytest" and "ini_options" in table:
                reasons[tool] = "[tool.pytest.ini_options]"
            else:
                reasons[tool] = f"[tool.{tool}]"
            continue
        for label, names in dependency_lists:
            if any(_names_tool(name, tool) for name in names):
                reasons[tool] = label
                break
    return reasons


def _detect_pyproject_gates(
    root: Path, problems: list[str] | None = None
) -> dict[str, dict[str, str]]:
    reasons = _pyproject_tool_reasons(root / "pyproject.toml", "pyproject.toml", problems)
    return {
        tool: {"pillar": pillar, "command": command, "source": f"pyproject.toml ({reasons[tool]})"}
        for tool, pillar, command in _PYPROJECT_TOOLS
        if tool in reasons
    }


#: pytest's own configuration files and the section that makes each one a
#: pytest declaration (None: the file itself is). These are what a project
#: writes on purpose. `.pytest_cache/`, `__pycache__/` and `*.pyc` are left by
#: a past run and prove nothing about what should run, so they are not read.
_PYTEST_CONFIG_FILES: tuple[tuple[str, str | None], ...] = (
    ("pytest.ini", None),
    ("tox.ini", "[pytest]"),
    ("setup.cfg", "[tool:pytest]"),
)


def _pytest_config_source(
    directory: Path, problems: list[str] | None = None, display_prefix: str = ""
) -> str | None:
    """The first pytest config file in *directory* that declares pytest, if any."""
    for name, section in _PYTEST_CONFIG_FILES:
        path = directory / name
        if not path.is_file():
            continue
        display = f"{display_prefix}{name}"
        # pytest reads these files as strict UTF-8 (iniconfig), so a file it
        # could not read is not a declaration HyoDo can stand behind either.
        text = _read_utf8(path, display, problems)
        if text is None:
            continue
        if text.startswith("\ufeff"):
            _report(
                problems,
                f"{display} starts with a UTF-8 byte-order mark, which pytest's ini parser "
                "(iniconfig) rejects; HyoDo did not use it to propose gates.",
            )
            continue
        if section is not None and not any(line.strip() == section for line in text.splitlines()):
            continue
        return name
    return None


def _detect_pytest_config_gates(
    root: Path, problems: list[str] | None = None
) -> dict[str, dict[str, str]]:
    source = _pytest_config_source(root, problems)
    if source is None:
        return {}
    return {"pytest": {"pillar": "truth", "command": "pytest -q", "source": source}}


#: Directory names that hold a project's tests as a whole.
_PYTHON_TEST_DIRS = frozenset({"tests", "test", "testing"})
#: Bounds for the unrun-tests scan. It only feeds a hint, so it stops early
#: rather than walking a large checkout.
_PYTHON_TEST_SCAN_LIMIT = 2_000
_PYTHON_TEST_MAX_DEPTH = 4
_PYTHON_TEST_MAX_DIRS = 2_000
_PYTHON_TEST_MAX_LOCATIONS = 10
_PYTHON_TEST_SKIP_DIR_NAMES = frozenset({"site-packages"})
#: How the hint names test files that sit directly in the checkout root.
ROOT_TEST_LOCATION = "."


#: Commands that run a project's tests from the checkout root. A hint only, so
#: this is deliberately generous: a false match merely hides the hint.
_ROOT_TEST_RUNNER_RE = re.compile(
    r"(?:^|[\s/])(?:py\.?test|tox|nox|unittest|make\s+(?:tests?|check)|hatch\s+test)(?:\s|$)"
)
#: Nested-project gates `cd` into a subdirectory first; they run that
#: subproject's tests, not the root `tests/` directory.
_NESTED_GATE_PREFIX = "bash -c 'cd "


def gate_runs_root_tests(command: str) -> bool:
    """Whether *command* looks like it runs the tests of the checkout root."""
    if command.startswith(_NESTED_GATE_PREFIX):
        return False
    return bool(_ROOT_TEST_RUNNER_RE.search(command))


def _nested_gate_test_root(command: str) -> str | None:
    """The subproject a nested `bash -c 'cd REL && ...'` gate runs tests in."""
    if not command.startswith(_NESTED_GATE_PREFIX):
        return None
    rel, separator, rest = command[len(_NESTED_GATE_PREFIX) :].partition(" && ")
    if not separator or not _ROOT_TEST_RUNNER_RE.search(rest.rstrip("'")):
        return None
    return rel


def _is_python_test_file(name: str) -> bool:
    if not name.endswith(".py"):
        return False
    stem = name[:-3]
    return stem.startswith("test_") or stem.endswith("_test")


def _test_dir_has_tests(directory: Path) -> bool:
    try:
        for seen, path in enumerate(directory.rglob("*.py")):
            if seen >= _PYTHON_TEST_SCAN_LIMIT:
                return False
            if _is_python_test_file(path.name):
                return True
    except OSError:
        return False
    return False


def _scan_python_tests(root: Path) -> tuple[list[str], str | None]:
    """`python_test_dirs` plus why the walk stopped early (None: it did not)."""
    found: list[str] = []
    scanned = 0
    stopped: str | None = None
    frontier: deque[tuple[Path, int]] = deque([(root, 0)])
    while frontier:
        if len(found) >= _PYTHON_TEST_MAX_LOCATIONS:
            stopped = f"{_PYTHON_TEST_MAX_LOCATIONS} locations"
            break
        current, depth = frontier.popleft()
        try:
            entries = sorted(os.scandir(current), key=lambda entry: entry.name)
        except OSError:
            continue
        rel = current.relative_to(root).as_posix()
        location = ROOT_TEST_LOCATION if rel == "." else rel
        if any(e.is_file(follow_symlinks=False) and _is_python_test_file(e.name) for e in entries):
            found.append(location)
        if depth >= _PYTHON_TEST_MAX_DEPTH:
            continue
        for entry in entries:
            name = entry.name
            if (
                not entry.is_dir(follow_symlinks=False)
                or _is_nested_skip_dir(name)
                or name in _PYTHON_TEST_SKIP_DIR_NAMES
            ):
                continue
            if len(found) >= _PYTHON_TEST_MAX_LOCATIONS:
                stopped = f"{_PYTHON_TEST_MAX_LOCATIONS} locations"
                break
            if scanned >= _PYTHON_TEST_MAX_DIRS:
                stopped = f"{_PYTHON_TEST_MAX_DIRS} directories"
                break
            scanned += 1
            child = Path(entry.path)
            if name in _PYTHON_TEST_DIRS:
                if _test_dir_has_tests(child):
                    found.append(child.relative_to(root).as_posix())
                continue
            frontier.append((child, depth + 1))
        if stopped:
            break
    return found[:_PYTHON_TEST_MAX_LOCATIONS], stopped


def python_test_dirs(root: Path) -> list[str]:
    """Where under *root* files named `test_*.py` or `*_test.py` live.

    Returns POSIX paths relative to *root*; `.` is the root itself. A
    `tests/`, `test/` or `testing/` directory is reported as a whole; any
    other directory is reported when it holds such files directly. The walk
    is bounded (depth, directories, locations) and skips hidden, vendored
    and build directories and symlinks. A file is matched by its name only:
    it may hold no test at all.

    Test files are a convention, not a declaration: they never become a gate
    on their own. `init` and the sampled `check` use this only to say that
    tests exist which no gate runs, instead of passing in silence.
    """
    return _scan_python_tests(root)[0]


def unrun_python_test_scan(root: Path, commands: list[str]) -> tuple[list[str], str | None]:
    """Test locations under *root* that none of *commands* runs, and the scan limit hit.

    A command that runs tests from the root covers every location; a nested
    `bash -c 'cd REL && pytest -q'` gate covers locations at or under REL.
    The second value names the bound that stopped the walk early (for
    example "10 locations"), or is None when the walk finished.
    """
    if any(gate_runs_root_tests(command) for command in commands):
        return [], None
    covered = [rel for rel in map(_nested_gate_test_root, commands) if rel]
    locations, stopped = _scan_python_tests(root)
    unrun = [
        location
        for location in locations
        if not any(location == rel or location.startswith(f"{rel}/") for rel in covered)
    ]
    return unrun, stopped if unrun else None


def unrun_python_tests(root: Path, commands: list[str]) -> list[str]:
    """Test locations under *root* that none of *commands* runs (see `unrun_python_test_scan`)."""
    return unrun_python_test_scan(root, commands)[0]


def _requirements_files(directory: Path) -> list[Path]:
    candidates = sorted(directory.glob("*requirements*.txt"))
    requirements_dir = directory / "requirements"
    if requirements_dir.is_dir() and not requirements_dir.is_symlink():
        candidates += sorted(requirements_dir.glob("*.txt"))
    return [path for path in candidates[:20] if path.is_file()]


def _runner_signals_in(directory: Path, prefix: str) -> list[str]:
    seen: list[str] = []
    for path in _requirements_files(directory):
        try:
            lines = path.read_bytes().decode("utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            requirement = line.split("#", 1)[0].strip()
            if requirement.startswith("-"):
                continue
            if _names_tool(_requirement_name(requirement), "pytest"):
                seen.append(f"pytest in {prefix}{path.relative_to(directory).as_posix()}")
                break
    pipfile = directory / "Pipfile"
    if pipfile.is_file():
        try:
            data = tomllib.loads(pipfile.read_bytes().decode("utf-8"))
        except (OSError, ValueError, RecursionError):
            data = {}
        for section in ("packages", "dev-packages"):
            if any(
                _names_tool(_requirement_name(key), "pytest") for key in _table(data.get(section))
            ):
                seen.append(f"pytest in {prefix}Pipfile")
                break
    tox = directory / "tox.ini"
    if tox.is_file():
        try:
            tox_lines = tox.read_bytes().decode("utf-8", errors="replace").splitlines()
        except OSError:
            tox_lines = []
        if any(line.strip().lstrip("\ufeff").startswith("[testenv") for line in tox_lines):
            seen.append(f"{prefix}tox.ini [testenv]")
    pyproject = directory / "pyproject.toml"
    if pyproject.is_file():
        data = _read_pyproject(pyproject, "pyproject.toml", None) or {}
        if isinstance(_table(data.get("tool")).get("tox"), dict):
            seen.append(f"{prefix}pyproject.toml [tool.tox]")
    for name in ("noxfile.py", "conftest.py"):
        if (directory / name).is_file():
            seen.append(f"{prefix}{name}")
    return seen


def pytest_runner_signals(root: Path, locations: list[str] | None = None) -> list[str]:
    """Signs of pytest that HyoDo does not treat as a declaration.

    Looks at *root* and, for each test location in *locations*, at every
    directory between the root and that location (a subproject holding the
    tests). These feed the `init` hint only. They never become gates: a
    requirements file or a tox/nox session says how a developer may run
    tests, not which command this checkout has agreed to run.
    """
    directories: list[str] = [ROOT_TEST_LOCATION]
    for location in locations or []:
        if location == ROOT_TEST_LOCATION:
            continue
        parts = location.split("/")
        for end in range(1, len(parts) + 1):
            rel = "/".join(parts[:end])
            if rel not in directories:
                directories.append(rel)
    seen: list[str] = []
    for rel in directories:
        directory = root if rel == ROOT_TEST_LOCATION else root / rel
        if directory.is_symlink() or not directory.is_dir():
            continue
        prefix = "" if rel == ROOT_TEST_LOCATION else f"{rel}/"
        seen.extend(
            signal for signal in _runner_signals_in(directory, prefix) if signal not in seen
        )
    return seen


def _join_words(items: list[str]) -> str:
    if len(items) <= 1:
        return "".join(items)
    return f"{', '.join(items[:-1])} and {items[-1]}"


def _test_location_label(location: str) -> str:
    return "the project root" if location == ROOT_TEST_LOCATION else f"{location}/"


def unrun_tests_hint(
    directories: list[str],
    *,
    init_command: bool,
    seen: list[str] | None = None,
    stopped: str | None = None,
) -> str:
    """Plain sentences naming *directories*, what HyoDo checked, and how to run them.

    *seen* lists pytest signs HyoDo noticed but does not turn into a gate (see
    `pytest_runner_signals`); the hint names them so the user is not told that
    nothing was there. *stopped* names the scan bound that was hit, so a
    capped list is not read as complete.
    """
    where = ", ".join(_test_location_label(location) for location in directories)
    more = f" HyoDo stopped looking after {stopped}; there may be more." if stopped else ""
    found = f"Files named test_*.py or *_test.py found in {where}"
    if init_command:
        saw = (
            f"HyoDo also saw {_join_words(seen)}; it reads these as hints only and does not "
            "propose a gate from them. "
            if seen
            else ""
        )
        return (
            f"{found}, but no proposed gate runs them.{more} HyoDo proposes a pytest gate "
            "only where pytest is declared: a [tool.pytest] table or a pytest dependency in "
            "pyproject.toml, a pytest.ini, a [pytest] section in tox.ini, or a "
            f"[tool:pytest] section in setup.cfg. {saw}To have them run, add a "
            "[tool.pytest.ini_options] table to pyproject.toml (or a pytest.ini), then "
            "re-run `hyodo init` (with --force if .hyodo/gates.toml exists), or add a "
            "[gates.tests] command to .hyodo/gates.toml yourself."
        )
    return (
        f"{found} were not run: no gates are configured, and the sampled gates only check "
        f"syntax.{more} Run `hyodo init` to see how to set up a test gate."
    )


def _read_package_json(
    path: Path, display: str, problems: list[str] | None
) -> dict[str, Any] | None:
    text = _read_utf8(path, display, problems)
    if text is None:
        return None
    try:
        data = parse_json(text)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _detect_package_json_gates(
    root: Path, problems: list[str] | None = None
) -> dict[str, dict[str, str]]:
    path = root / "package.json"
    if not path.exists():
        return {}
    data = _read_package_json(path, "package.json", problems)
    if data is None:
        return {}

    scripts = data.get("scripts")
    if not isinstance(scripts, dict):
        return {}

    detected: dict[str, dict[str, str]] = {}
    test_script = scripts.get("test")
    if (
        isinstance(test_script, str)
        and test_script.strip()
        and "no test specified" not in test_script.lower()
    ):
        detected["npm-test"] = {
            "pillar": "truth",
            "command": "npm test",
            "source": "package.json",
        }
    lint_script = scripts.get("lint")
    if isinstance(lint_script, str) and lint_script.strip():
        detected["npm-lint"] = {
            "pillar": "beauty",
            "command": "npm run lint",
            "source": "package.json",
        }
    return detected


def _detect_tsconfig_gates(root: Path) -> dict[str, dict[str, str]]:
    if not (root / "tsconfig.json").exists():
        return {}
    return {"tsc": {"pillar": "truth", "command": "npx tsc --noEmit", "source": "tsconfig.json"}}


def _detect_go_gates(root: Path) -> dict[str, dict[str, str]]:
    if not (root / "go.mod").exists():
        return {}
    return {
        "go-vet": {"pillar": "truth", "command": "go vet ./...", "source": "go.mod"},
        "go-test": {"pillar": "truth", "command": "go test ./...", "source": "go.mod"},
    }


def _detect_cargo_gates(root: Path) -> dict[str, dict[str, str]]:
    if not (root / "Cargo.toml").exists():
        return {}
    return {
        "cargo-check": {"pillar": "truth", "command": "cargo check -q", "source": "Cargo.toml"},
        "cargo-test": {"pillar": "truth", "command": "cargo test -q", "source": "Cargo.toml"},
    }


def _entry_names(directory: Path) -> set[str]:
    """Names as the directory actually lists them (case preserved).

    `Path.exists()` answers yes for `makefile` when only `Makefile` exists
    on a case-insensitive filesystem; the listing does not.
    """
    try:
        return set(os.listdir(directory))
    except OSError:
        return set()


def _find_makefile(root: Path) -> Path | None:
    names = _entry_names(root)
    for name in ("Makefile", "makefile"):
        candidate = root / name
        if name in names and candidate.is_file():
            return candidate
    return None


#: A Makefile rule line: target names, then `:` or `::`, but not a `:=` /
#: `::=` variable assignment.
_MAKEFILE_RULE_RE = re.compile(r"^([A-Za-z0-9_.\-/ ]+?)\s*::?(?![:=])")


def _makefile_targets(makefile: Path) -> set[str]:
    try:
        # make does not decode its input; target names are plain ASCII, so a
        # Latin-1 comment must not hide (or crash on) the targets around it.
        text = makefile.read_bytes().decode("utf-8", errors="replace")
    except OSError:
        return set()
    targets: set[str] = set()
    for line in text.splitlines():
        if line.startswith("\t"):
            continue  # a recipe line, not a rule
        match = _MAKEFILE_RULE_RE.match(line.strip())
        if match:
            targets.update(match.group(1).split())
    return targets


def _makefile_gate_specs(makefile: Path) -> list[tuple[str, str, str]]:
    """(gate name, pillar, make target) for the targets HyoDo absorbs."""
    targets = _makefile_targets(makefile)
    specs: list[tuple[str, str, str]] = []
    if "test" in targets:
        specs.append(("make-test", "truth", "test"))
    elif "tests" in targets:
        specs.append(("make-tests", "truth", "tests"))
    if "lint" in targets:
        specs.append(("make-lint", "beauty", "lint"))
    return specs


def _detect_makefile_gates(root: Path) -> dict[str, dict[str, str]]:
    makefile = _find_makefile(root)
    if makefile is None:
        return {}
    return {
        name: {
            "pillar": pillar,
            "command": f"make {target}",
            "source": f"{makefile.name} ({target}: target)",
        }
        for name, pillar, target in _makefile_gate_specs(makefile)
    }


# Nested-project scan (BYOG for monorepos without root-level tooling): a
# checkout like `apps/<name>/package.json` with nothing at the root would
# otherwise be a silent false-empty from `hyodo init` -- no gates proposed at
# all. The scan is bounded on both axes so it stays cheap and predictable:
# depth (how deep under root a project marker may live) and count (how many
# nested projects get absorbed in one `hyodo init`).
_NESTED_MAX_DEPTH = 3
_NESTED_MAX_PROJECTS = 10
# A hard cap on directories visited during the walk itself, independent of
# how many *projects* are ultimately found -- guards against a pathological
# fan-out (thousands of sibling directories) before the project cap would
# ever kick in.
_NESTED_MAX_DIRS_SCANNED = 2000
_NESTED_SKIP_DIR_NAMES = frozenset(
    {
        "node_modules",
        "dist",
        "build",
        "__pycache__",
        ".venv",
        "venv",
        "target",
        ".tox",
        "vendor",
    }
)
_NESTED_PROJECT_MARKERS = (
    "package.json",
    "pyproject.toml",
    "tsconfig.json",
    "Makefile",
    "makefile",
)


def _is_subproject(directory: Path) -> bool:
    """Whether *directory* carries a project marker or a pytest config file that matters.

    `tox.ini` and `setup.cfg` are common outside pytest (a docs folder's
    `setup.cfg` with only `[metadata]`), so they count only when they declare
    pytest -- or cannot be read, so that the problem is still reported. They
    must not use up the subproject cap otherwise.
    """
    if any((directory / marker).exists() for marker in _NESTED_PROJECT_MARKERS):
        return True
    unreadable: list[str] = []
    return _pytest_config_source(directory, unreadable) is not None or bool(unreadable)


def _is_nested_skip_dir(name: str) -> bool:
    """Directories that never host, and are never themselves, a subproject.

    Hidden directories (``.git``, ``.hyodo``, a dotfile-style venv, ...) and
    known vendor/output directories are excluded from the walk entirely --
    both as scan targets and as potential project roots.
    """
    return name.startswith(".") or name in _NESTED_SKIP_DIR_NAMES


def _find_subproject_dirs(
    root: Path,
    *,
    max_depth: int = _NESTED_MAX_DEPTH,
    max_projects: int = _NESTED_MAX_PROJECTS,
) -> list[Path]:
    """Find subdirectories under *root* (excluding *root* itself) that look
    like an independent project -- see `_is_subproject`.

    Traversal is breadth-first so results are stable regardless of directory
    sizes deeper in the tree, capped at *max_depth* directory levels below
    *root* and at *max_projects* discovered projects. A directory that itself
    matches is still descended into (a monorepo package can nest another),
    but vendor/hidden directories are pruned unconditionally.
    """
    found: list[Path] = []
    scanned = 0
    frontier: deque[tuple[Path, int]] = deque([(root, 0)])
    while frontier and len(found) < max_projects:
        current, depth = frontier.popleft()
        if depth >= max_depth:
            continue
        try:
            children = sorted(current.iterdir(), key=lambda p: p.name)
        except OSError:
            continue
        for child in children:
            if scanned >= _NESTED_MAX_DIRS_SCANNED or len(found) >= max_projects:
                break
            if not child.is_dir() or _is_nested_skip_dir(child.name):
                continue
            scanned += 1
            if _is_subproject(child):
                found.append(child)
            frontier.append((child, depth + 1))
    return found[:max_projects]


def _nested_gate_prefix(rel: str) -> str:
    """Turn a project-relative path into a gate-name-safe, collision-free prefix."""
    return rel.replace("/", "-")


def _detect_nested_package_json_gates(
    project_dir: Path, rel: str, problems: list[str] | None = None
) -> dict[str, dict[str, str]]:
    path = project_dir / "package.json"
    if not path.exists():
        return {}
    data = _read_package_json(path, f"{rel}/package.json", problems)
    if data is None:
        return {}

    scripts = data.get("scripts")
    if not isinstance(scripts, dict):
        return {}

    prefix = _nested_gate_prefix(rel)
    source = f"{rel}/package.json"
    detected: dict[str, dict[str, str]] = {}
    test_script = scripts.get("test")
    if (
        isinstance(test_script, str)
        and test_script.strip()
        and "no test specified" not in test_script.lower()
    ):
        detected[f"{prefix}-npm-test"] = {
            "pillar": "truth",
            "command": f"npm --prefix {rel} test",
            "source": source,
        }
    lint_script = scripts.get("lint")
    if isinstance(lint_script, str) and lint_script.strip():
        detected[f"{prefix}-npm-lint"] = {
            "pillar": "beauty",
            "command": f"npm --prefix {rel} run lint",
            "source": source,
        }
    return detected


def _detect_nested_tsconfig_gates(project_dir: Path, rel: str) -> dict[str, dict[str, str]]:
    if not (project_dir / "tsconfig.json").exists():
        return {}
    prefix = _nested_gate_prefix(rel)
    return {
        f"{prefix}-tsc": {
            "pillar": "truth",
            "command": f"npx tsc --noEmit -p {rel}/tsconfig.json",
            "source": f"{rel}/tsconfig.json",
        }
    }


def _detect_nested_pyproject_gates(
    project_dir: Path, rel: str, problems: list[str] | None = None
) -> dict[str, dict[str, str]]:
    source = f"{rel}/pyproject.toml"
    reasons = _pyproject_tool_reasons(project_dir / "pyproject.toml", source, problems)
    prefix = _nested_gate_prefix(rel)
    return {
        f"{prefix}-{tool}": {
            "pillar": pillar,
            "command": f"bash -c 'cd {rel} && {command}'",
            "source": f"{source} ({reasons[tool]})",
        }
        for tool, pillar, command in _PYPROJECT_TOOLS
        if tool in reasons
    }


def _detect_nested_pytest_config_gates(
    project_dir: Path, rel: str, problems: list[str] | None = None
) -> dict[str, dict[str, str]]:
    source = _pytest_config_source(project_dir, problems, display_prefix=f"{rel}/")
    if source is None:
        return {}
    return {
        f"{_nested_gate_prefix(rel)}-pytest": {
            "pillar": "truth",
            "command": f"bash -c 'cd {rel} && pytest -q'",
            "source": f"{rel}/{source}",
        }
    }


def _detect_nested_makefile_gates(project_dir: Path, rel: str) -> dict[str, dict[str, str]]:
    makefile = _find_makefile(project_dir)
    if makefile is None:
        return {}
    prefix = _nested_gate_prefix(rel)
    return {
        f"{prefix}-{name}": {
            "pillar": pillar,
            "command": f"bash -c 'cd {rel} && make {target}'",
            "source": f"{rel}/{makefile.name} ({target}: target)",
        }
        for name, pillar, target in _makefile_gate_specs(makefile)
    }


def _detect_nested_project_gates(
    root: Path, problems: list[str] | None = None
) -> dict[str, dict[str, str]]:
    """Absorb BYOG gates from subdirectories (a monorepo's apps/packages).

    Additive only -- root-level detection always runs first and keeps its
    existing (unprefixed) gate names untouched; this only fills in gates for
    tooling that root-level detection cannot see because it lives one or more
    directories down (e.g. ``apps/<name>/package.json`` with nothing at the
    repo root).
    """
    detected: dict[str, dict[str, str]] = {}
    for project_dir in _find_subproject_dirs(root):
        rel = project_dir.relative_to(root).as_posix()
        # Same precedence as the root: a pyproject.toml declaration of pytest
        # names the gate's source when both exist.
        detected.update(_detect_nested_pytest_config_gates(project_dir, rel, problems))
        detected.update(_detect_nested_pyproject_gates(project_dir, rel, problems))
        detected.update(_detect_nested_package_json_gates(project_dir, rel, problems))
        detected.update(_detect_nested_tsconfig_gates(project_dir, rel))
        detected.update(_detect_nested_makefile_gates(project_dir, rel))
    return detected


#: Files whose presence marks "this is a project", which is a different claim
#: from "HyoDo recognised a tool here". Kept beside the detectors so the two
#: questions cannot drift apart.
PROJECT_MARKER_FILES = (
    "pyproject.toml",
    "package.json",
    "tsconfig.json",
    "go.mod",
    "Cargo.toml",
    "Makefile",
    "makefile",
    "GNUmakefile",
)


def detect_project_markers(root: Path) -> tuple[str, ...]:
    """Return the project marker files that exist directly under *root*.

    Answers only "what project files are here?" -- never "what will run?".
    `detect_project_gates` answers the second question, and a marker with no
    recognised tool inside it must not be reported as a detected gate. Names
    come from the directory listing, so a case-insensitive filesystem does
    not list one `Makefile` twice.
    """
    names = _entry_names(root)
    return tuple(name for name in PROJECT_MARKER_FILES if name in names and (root / name).is_file())


def detect_project_gates(
    root: Path, problems: list[str] | None = None
) -> dict[str, dict[str, str]]:
    """Scan *root* for existing tool footprints and propose gates to absorb.

    Returns a mapping of ``gate_name -> {"pillar", "command", "source"}``.
    Every entry carries its detection *source* so a human can see why HyoDo
    proposed it. An unrecognized/empty checkout returns an empty mapping --
    detection is honest about finding nothing rather than guessing.

    Root-level tooling (this checkout's own ``pyproject.toml``, pytest's
    ``pytest.ini`` / ``tox.ini [pytest]`` / ``setup.cfg [tool:pytest]``,
    ``package.json``, ``tsconfig.json``, ``go.mod``, ``Cargo.toml``,
    ``Makefile``) is detected first and always wins its existing gate names.
    Subdirectories are then scanned for the same markers (excluding
    ``node_modules``/hidden/vendor directories, depth-capped, project-count
    capped) so a monorepo with tooling only inside ``apps/<name>/`` still
    gets BYOG gates proposed instead of a silently empty ``gates.toml``.

    A file HyoDo cannot read (not UTF-8, a byte-order mark, invalid TOML)
    proposes nothing and never raises; when *problems* is given, one plain
    sentence per such file is appended to it so the caller can say why.
    """
    detected: dict[str, dict[str, str]] = {}
    detected.update(_detect_pytest_config_gates(root, problems))
    detected.update(_detect_pyproject_gates(root, problems))
    detected.update(_detect_package_json_gates(root, problems))
    detected.update(_detect_tsconfig_gates(root))
    detected.update(_detect_go_gates(root))
    detected.update(_detect_cargo_gates(root))
    detected.update(_detect_makefile_gates(root))
    detected.update(_detect_nested_project_gates(root, problems))
    return detected


def _proposed_timeout(command: str) -> int:
    """The `timeout` HyoDo writes for a newly proposed gate.

    A full pytest run routinely outlasts `DEFAULT_TIMEOUT_SECONDS`, so the
    pytest gates proposed above (``pytest -q``, or ``bash -c 'cd REL && pytest
    -q'`` for a subproject) are written with `PYTEST_GATE_TIMEOUT_SECONDS`.
    Only the rendered proposal changes: an existing gates.toml is never
    rewritten, and a gate without a `timeout` key still loads with the default.
    """
    if command == "pytest -q" or command.endswith("&& pytest -q'"):
        return PYTEST_GATE_TIMEOUT_SECONDS
    return DEFAULT_TIMEOUT_SECONDS


def render_gates_toml(detected: dict[str, Any]) -> str:
    """Render *detected* (as returned by `detect_project_gates`) as schema v1 TOML.

    Uses plain string formatting rather than a TOML writer dependency --
    the output shape is fixed and simple enough that a template is both
    sufficient and dependency-free.
    """
    lines: list[str] = [f'schema = "{SCHEMA_ID}"', "", _HEADER_COMMENT]

    for name in sorted(detected):
        spec = detected[name]
        pillar = spec["pillar"]
        command = spec["command"]
        source = spec.get("source")
        timeout = int(spec.get("timeout", _proposed_timeout(command)))

        lines.append("")
        if source:
            lines.append(f"# detected from: {source}")
        lines.append(f"[gates.{name}]")
        lines.append(f'pillar = "{pillar}"')
        lines.append(f'command = "{command}"')
        lines.append(f"timeout = {timeout}")

    lines.append("")
    return "\n".join(lines)
