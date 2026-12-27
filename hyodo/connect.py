"""``hyodo connect`` — wire a coding harness to HyoDo's gates.

Dry-run first, ``--write`` to act. This module never re-implements a gate: it
generates harness configuration (Claude Code hooks JSON, a pre-commit repo
entry, a GitHub Actions workflow) that *calls* the ``hyodo`` commands already
shipped elsewhere in this package (``policy check``, ``event record``,
``check``, ``safe``).

Mirrors the ``_detect_X`` pattern already established for gate detection
(``hyodo/gates.py``): one function per target that computes "what would be
written" without writing anything, so dry-run and ``--write`` share one code
path (:func:`plan_target`).

Data lives under ``.hyodo/connect.json`` (schema ``hyodo.connect/v1``): which
targets were written, when, shadow or enforced, and the digest of every file
written — the source of truth :func:`status` reads back to report drift.

Shadow mode (owner decision, 2026-09-06): ``--shadow`` installs the same
Claude Code hooks, but the generated ``PreToolUse`` command carries an extra
``--shadow`` flag. That flag (added to ``hyodo policy check`` and ``hyodo
event record`` in ``hyodo/cli/main.py``) makes the hook record the decision
it *would* have made — stamped ``policy.shadow: true`` — while always exiting
0, so nothing is actually blocked. Leaving shadow mode is a fresh
``hyodo connect claude-code --write`` without ``--shadow``.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TypeGuard
from urllib.parse import urlsplit

from hyodo import __version__
from hyodo.events import AGENT_EVENT_SCHEMA_VERSION, content_digest, count_run_events
from hyodo.file_write import back_up, with_line_ends, write_text
from hyodo.json_input import (
    UnreadableConfigError,
    dump_object,
    read_existing_object,
    read_existing_text,
    require_type,
)
from hyodo.policy import POLICY_RELATIVE_PATH, POLICY_SCHEMA_ID

CONNECT_SCHEMA_VERSION = "hyodo.connect/v1"
CONNECT_RELATIVE_PATH = Path(".hyodo") / "connect.json"

#: Printed after a human ``connect claude-code`` run (never in ``--json``, and
#: not for targets that wire no Claude Code hook). The hook only emits a
#: decision; the host still has to enforce it.
HOOK_BOUNDARY_NOTICE: tuple[str, ...] = (
    "Note: the hook is a signal, not a sandbox.",
    "HyoDo emits decisions; your host must enforce them. Overlap",
    "`permissions.deny` with .hyodo/policy.toml. See docs/HOST_CONTRACT.md.",
)

CLAUDE_SETTINGS_RELATIVE_PATH = Path(".claude") / "settings.json"
PRECOMMIT_CONFIG_RELATIVE_PATH = Path(".pre-commit-config.yaml")
GITHUB_WORKFLOW_RELATIVE_PATH = Path(".github") / "workflows" / "hyodo.yml"

#: Targets this PR actually writes config for (Phase 1-D scope ruling).
WRITABLE_TARGETS = ("claude-code", "pre-commit", "github-actions")
#: Targets whose hook/config contract has not been verified against a live
#: install. ``connect`` never fabricates a config format for these — they are
#: always reported UNOBSERVED, whether detected or explicitly requested.
UNOBSERVED_TARGETS = ("cursor", "codex")
ALL_TARGETS = WRITABLE_TARGETS + UNOBSERVED_TARGETS

HYODO_REPO_URL = "https://github.com/lofibrainwav/HyoDo"
#: Pinned commit for actions/checkout, matching every other workflow this
#: repo ships (see .github/workflows/*.yml) so a drive-by diff review can
#: recognize the same trust boundary immediately.
_CHECKOUT_PIN = "3d3c42e5aac5ba805825da76410c181273ba90b1"  # v7

_PRECOMMIT_MARKER_BEGIN = "  # hyodo:connect:begin"
_PRECOMMIT_MARKER_END = "  # hyodo:connect:end"

#: Command prefixes used both to build the hook command line and to
#: recognize (and safely replace) a HyoDo-owned entry already present in an
#: operator's ``.claude/settings.json`` — never touching hooks HyoDo did not
#: add.
HOOK_PRE_COMMAND_PREFIX = "hyodo policy check --stdin --hook claude-code"
HOOK_POST_COMMAND_PREFIX = "hyodo event record --stdin --hook claude-code"
#: Claude Code per-hook ``onFailure`` value that turns a hook that could not
#: run, timed out, or exited with a code other than 0 or 2 into a block
#: (treated as exit code 2). Written on the enforce-mode PreToolUse entry only.
HOOK_ON_FAILURE_BLOCK = "block"

UNOBSERVED_MESSAGE = (
    "hook/config contract not verified against a live install — UNOBSERVED, nothing written"
)


def _is_str(value: Any) -> TypeGuard[str]:
    return isinstance(value, str) and bool(value.strip())


# --------------------------------------------------------------------------
# Detection
# --------------------------------------------------------------------------


def detect(root: Path) -> dict[str, bool]:
    """Report which harnesses are present in *root* (never writes)."""
    return {
        "claude-code": (root / ".claude").is_dir(),
        "pre-commit": (root / ".pre-commit-config.yaml").is_file(),
        "github-actions": (root / ".github" / "workflows").is_dir(),
    }


# --------------------------------------------------------------------------
# Content builders — one per writable target. Pure functions: given the
# current file content (or None), return the *final* content connect would
# write. The caller diffs current vs. final to decide whether a write is a
# no-op (idempotency).
# --------------------------------------------------------------------------


def _claude_code_hook_command(prefix: str, *, shadow: bool, extra: str = "") -> str:
    command = prefix
    if extra:
        command += f" {extra}"
    if shadow:
        command += " --shadow"
    return command


def _hooks_with(entry: Any, owned_prefix: str) -> Iterator[dict[str, Any]]:
    if not isinstance(entry, dict) or not isinstance(entry.get("hooks"), list):
        return
    for item in entry["hooks"]:
        if isinstance(item, dict):
            command = item.get("command")
            if isinstance(command, str) and command.startswith(owned_prefix):
                yield item


def _merge_hook_list(
    existing: Any, owned_prefix: str, command: str, *, fail_closed: bool = False
) -> list[Any]:
    entries = list(existing) if isinstance(existing, list) else []
    hook: dict[str, Any] = {"type": "command", "command": command}
    if fail_closed:
        hook["onFailure"] = HOOK_ON_FAILURE_BLOCK
    # Only the exact command that HyoDo writes or wrote is its own.
    # With other options somebody wrote it for a reason that HyoDo cannot know: to replace
    # it loses that, and to leave it can block in shadow mode.
    plain = command.removesuffix(" --shadow")
    # The first version of connect also wrote `--root .` before the last option.
    own = {
        f"{text}{end}" for text in (plain, f"{owned_prefix} --root .") for end in ("", " --shadow")
    }
    # The owned hook is rebuilt whole, so re-running connect upgrades a legacy
    # hook that lacks onFailure and a switch to shadow mode drops it. Every copy of it goes,
    # and other hooks stay in their group, with the group's own matcher.
    owned_entry = {"matcher": "*", "hooks": [hook]}
    merged: list[Any] = []
    place: int | None = None
    for entry in entries:
        owned = list(_hooks_with(entry, owned_prefix))
        changed = next((item["command"] for item in owned if item["command"] not in own), None)
        if changed is not None:
            raise ValueError(f"it has a HyoDo hook with other options: {changed}")
        if not owned:
            merged.append(entry)
            continue
        others = [item for item in entry["hooks"] if not any(item is mine for mine in owned)]
        if others:
            merged.append({**entry, "hooks": others})
        if place is None:
            place = len(merged)
    merged.insert(len(merged) if place is None else place, owned_entry)
    return merged


def build_claude_code_settings(existing: dict[str, Any] | None, *, shadow: bool) -> dict[str, Any]:
    """Return the full ``.claude/settings.json`` content, merged key-level.

    Only ``hooks.PreToolUse``/``hooks.PostToolUse`` entries whose command
    HyoDo wrote are touched; every other key and every other hook entry in the
    file is passed through unchanged. Raises ``ValueError`` for a HyoDo hook whose
    command has other options.

    In enforce mode the HyoDo PreToolUse hook carries ``"onFailure": "block"``
    so a hook that fails to run blocks the tool call instead of letting it
    proceed; shadow mode and PostToolUse keep the host default.
    """
    settings: dict[str, Any] = dict(existing) if isinstance(existing, dict) else {}
    existing_hooks = settings.get("hooks")
    hooks: dict[str, Any] = dict(existing_hooks) if isinstance(existing_hooks, dict) else {}
    # No --root: an explicit root would pin the hook process cwd over the
    # payload cwd, while PostToolUse follows the payload cwd. Both halves use
    # the same fallback root this way.
    pre_command = _claude_code_hook_command(HOOK_PRE_COMMAND_PREFIX, shadow=shadow)
    post_command = _claude_code_hook_command(
        HOOK_POST_COMMAND_PREFIX, shadow=shadow, extra="--policy .hyodo/policy.toml"
    )
    # Enforce mode only: if the PreToolUse hook cannot run (hyodo missing from
    # PATH, interpreter start failure, timeout), Claude Code's default
    # onFailure "continue" lets the tool call proceed, so a policy DENY would
    # fail open. "block" makes the host treat that failure as exit code 2.
    # Shadow mode must never block, so it keeps the host default.
    hooks["PreToolUse"] = _merge_hook_list(
        hooks.get("PreToolUse"), HOOK_PRE_COMMAND_PREFIX, pre_command, fail_closed=not shadow
    )
    hooks["PostToolUse"] = _merge_hook_list(
        hooks.get("PostToolUse"), HOOK_POST_COMMAND_PREFIX, post_command
    )
    settings["hooks"] = hooks
    return settings


def _precommit_block(indent: str = "  ") -> str:
    rev = f"v{__version__}"
    return (
        f"{_PRECOMMIT_MARKER_BEGIN}\n"
        f"{indent}- repo: {HYODO_REPO_URL}\n"
        f"{indent}  rev: {rev}\n"
        f"{indent}  hooks:\n"
        f"{indent}    - id: hyodo-check\n"
        f"{_PRECOMMIT_MARKER_END}\n"
    )


_NOT_A_LIST = "its repos value is not a block list"


@dataclass(frozen=True)
class _RepoItem:
    """One entry of the ``repos`` list: where it starts, and everything it says."""

    offset: int
    says: tuple[Any, ...]


@dataclass(frozen=True)
class _PrecommitOutline:
    """What a YAML parser reads in a pre-commit config, apart from comments and layout."""

    #: Every top-level key with its value, in order. The value of ``repos`` is only its
    #: anchor and tag; the entries are in ``repos``.
    keys: tuple[tuple[Any, ...], ...]
    repos: tuple[_RepoItem, ...]
    #: Where the text after the ``repos:`` line starts; ``None`` without that key.
    position: int | None
    #: The indent of the list; ``None`` when it has no entry.
    indent: str | None


def _yaml_says(event: Any) -> tuple[Any, ...]:
    """Return what one parser event says, without its place or its quotes."""
    names = ("anchor", "tag", "implicit", "value", "version", "tags")
    return (type(event).__name__, *(getattr(event, name, None) for name in names))


#: How deeply a pre-commit file can be nested. Real files have about six levels.
_YAML_LEVELS = 100


class _TooDeepError(ValueError):
    """The file has more than ``_YAML_LEVELS`` levels."""


def _precommit_outline(text: str) -> _PrecommitOutline:
    """Read *text* with PyYAML, the parser that pre-commit uses.

    Raises ``ValueError`` when it is not one block mapping whose ``repos``, if present,
    is a block list or empty.
    """
    import yaml

    opens = (yaml.FlowSequenceStartToken, yaml.FlowMappingStartToken)
    opens += (yaml.BlockSequenceStartToken, yaml.BlockMappingStartToken)
    closes = (yaml.FlowSequenceEndToken, yaml.FlowMappingEndToken, yaml.BlockEndToken)
    try:
        dashes = []
        level = 0
        for token in yaml.scan(text, Loader=yaml.SafeLoader):
            if isinstance(token, yaml.BlockEntryToken):
                dashes.append(token.start_mark)
            level += isinstance(token, opens) - isinstance(token, closes)
            if level > _YAML_LEVELS:  # each level makes PyYAML slower: it would not end
                raise _TooDeepError("it is nested too deeply")
        events = list(yaml.parse(text, Loader=yaml.SafeLoader))
    except _TooDeepError:
        raise
    except (yaml.YAMLError, ValueError, OverflowError, RecursionError) as exc:
        raise ValueError("it is not valid YAML") from exc
    body = events[1:-1]  # without the start and the end of the stream
    if sum(isinstance(event, yaml.DocumentStartEvent) for event in body) > 1:
        raise ValueError("it has more than one YAML document")
    if not body or _yaml_says(body[1])[1:5] == (None, None, (True, False), ""):
        return _PrecommitOutline((), (), None, None)
    if not isinstance(body[1], yaml.MappingStartEvent) or body[1].flow_style:
        raise ValueError("it is not one YAML block mapping")

    # Cut the mapping into its keys and values, each one a list of events.
    nodes: list[list[Any]] = []
    depth = 0
    for event in body[2:-2]:
        if depth == 0:
            nodes.append([])
        nodes[-1].append(event)
        depth += isinstance(event, yaml.CollectionStartEvent)
        depth -= isinstance(event, yaml.CollectionEndEvent)
    keys: list[tuple[Any, ...]] = [
        tuple(_yaml_says(event) for event in (body[0], body[1], *body[-2:]))
    ]
    repos: list[_RepoItem] = []
    position: int | None = None
    indent: str | None = None
    unsure = False  # a key that could stand for `repos` in another spelling
    for key, value in zip(nodes[::2], nodes[1::2], strict=True):
        name = key[0]
        plain = isinstance(name, yaml.ScalarEvent) and name.tag is None
        if not plain or name.value != "repos":
            unsure = unsure or not plain or name.value == "<<"
            keys.append(tuple(_yaml_says(event) for event in (*key, *value)))
            continue
        if position is not None:
            raise ValueError("it has more than one repos key")
        first = value[0]
        empty = _yaml_says(first)[1:5] == (None, None, (True, False), "")
        if not empty and (not isinstance(first, yaml.SequenceStartEvent) or first.flow_style):
            raise ValueError(_NOT_A_LIST)
        newline = text.find("\n", name.end_mark.index)
        position = newline + 1 if newline >= 0 else len(text)
        keys.append((_yaml_says(name), getattr(first, "anchor", None), getattr(first, "tag", None)))
        if empty:
            continue
        dash = next(mark for mark in dashes if mark.index >= first.start_mark.index)
        indent = " " * dash.column
        depth = 0
        items: list[list[Any]] = []
        for event in value[1:-1]:
            if depth == 0:
                items.append([])
            items[-1].append(event)
            depth += isinstance(event, yaml.CollectionStartEvent)
            depth -= isinstance(event, yaml.CollectionEndEvent)
        repos = [
            _RepoItem(item[0].start_mark.index, tuple(_yaml_says(event) for event in item))
            for item in items
        ]
    if position is None and unsure:
        raise ValueError("it has a key that could already set repos")
    return _PrecommitOutline(tuple(keys), tuple(repos), position, indent)


#: The entry exactly as HyoDo writes it. Only the indent and the version in ``rev`` can
#: differ. An anchor or a tag there is refused: another entry can refer to it.
_PRECOMMIT_OWNED = re.compile(
    rf"""[ ]*\#[ ]hyodo:connect:begin[ ]*\n
    (?P<indent>[ ]*)-[ ]repo:[ ]{re.escape(HYODO_REPO_URL)}[ ]*\n
    (?P=indent)[ ]{{2}}rev:[ ]+(?P<quote>["']?)\w[\w.+/-]*(?P=quote)(?:[ ]+\#[^\n]*)?[ ]*\n
    (?P=indent)[ ]{{2}}hooks:[ ]*\n
    (?P=indent)[ ]{{2,}}-[ ]id:[ ]hyodo-check[ ]*\n
    [ ]*\#[ ]hyodo:connect:end[ ]*""",
    re.VERBOSE,
)


def _precommit_owned_span(text: str) -> tuple[int, int]:
    """Return where the block that HyoDo wrote starts and ends in *text*."""
    problem = ValueError("its HyoDo markers are not around the one entry that HyoDo wrote")
    if text.count("hyodo:connect:") != 2:
        raise problem
    start = text.rfind("\n", 0, text.index("hyodo:connect:")) + 1
    end = text.find("\n", text.rindex("hyodo:connect:"))
    end = len(text) if end < 0 else end + 1
    if _PRECOMMIT_OWNED.fullmatch(text[start:end].removesuffix("\n")) is None:
        raise problem
    return start, end


def _indented(block: str, indent: str) -> str:
    """Return the owned *block* with its entry moved to *indent*, and nothing else changed."""
    match = _PRECOMMIT_OWNED.match(block)
    old = match["indent"] if match is not None else ""
    begin, *entry, end = block.splitlines(keepends=True)
    return "".join([begin, *(indent + line.removeprefix(old) for line in entry), end])


def _without(outline: _PrecommitOutline, start: int, end: int) -> tuple[Any, ...]:
    """Return what the config says apart from the entries that start in this span."""
    keys = outline.keys
    others = tuple(item.says for item in outline.repos if not start <= item.offset < end)
    return (keys, others)


def build_precommit_config(existing_text: str | None) -> str:
    """Return the full ``.pre-commit-config.yaml`` content.

    The text outside the HyoDo block is copied as it is, so comments and layout stay.
    PyYAML reads the text before and after the change, and the only difference may be
    the one HyoDo entry. The result is also loaded as pre-commit loads it, and the entry must
    be there. Raises ``ValueError`` for any other result and for a layout that it cannot
    extend, such as ``repos: []``.
    """
    if existing_text is None:
        return f"repos:\n{_precommit_block()}"
    return with_line_ends(_extend_precommit_config, existing_text)


def _extend_precommit_config(existing_text: str) -> str:
    base = existing_text
    start: int | None = None
    end = 0
    if "hyodo:connect:" in existing_text:
        start, end = _precommit_owned_span(existing_text)
        base = existing_text[:start] + existing_text[end:]
    outline = _precommit_outline(base)
    said = _without(outline, 0, 0)
    if start is not None:
        if outline.position is None or start < outline.position:
            raise ValueError("its HyoDo markers are not in the repos list")
        try:
            before = _precommit_outline(existing_text)
        except ValueError:
            # 4.24.3 always wrote two spaces, which is not valid YAML beside entries with
            # another indent. If the same block is valid with that indent, only this was wrong.
            _precommit_outline(
                existing_text[:start]
                + _indented(
                    existing_text[start:end], "  " if outline.indent is None else outline.indent
                )
                + existing_text[end:]
            )
        else:
            if _without(before, start, end) != said or len(before.repos) != len(outline.repos) + 1:
                raise ValueError("its HyoDo markers are not around one entry of the repos list")
    block = _precommit_block("  " if outline.indent is None else outline.indent)
    if outline.position is None:
        start, block = len(base), f"repos:\n{block}"
        if not outline.keys:
            said = (_precommit_outline(block).keys, ())
        else:
            said = ((*outline.keys, *_precommit_outline(block).keys[1:]), ())
    elif start is None:
        start = outline.position
    if start and base[start - 1] != "\n":
        block = "\n" + block
    merged = base[:start] + block + base[start:]
    after = _precommit_outline(merged)
    own = [item.says for item in after.repos if start <= item.offset < start + len(block)]
    expected = [item.says for item in _precommit_outline(f"repos:\n{_precommit_block()}").repos]
    if own != expected or _without(after, start, start + len(block)) != said:
        raise ValueError("adding the HyoDo entry would change what the rest of the file says")
    index = next(n for n, item in enumerate(after.repos) if item.offset >= start)
    _require_loaded_entry(merged, index, len(after.repos))
    return merged


#: How many keys one mapping can have after its ``<<`` keys are read. Merged mappings can
#: refer to each other, so a small file could otherwise fill the memory.
_YAML_MERGED_KEYS = 10_000


def _require_loaded_entry(text: str, index: int, count: int) -> None:
    """Raise ``ValueError`` unless pre-commit would load the HyoDo entry from *text*.

    The parser events do not say what a tag, an alias or a repeated key turns into. Only the
    loader does: it can refuse the file, or take another ``repos`` value. Pre-commit uses the
    C loader if PyYAML has it, and otherwise the Python one, so both must agree.
    """
    import yaml

    class _Bounded:
        def flatten_mapping(self, node: Any) -> None:
            """Merge the ``<<`` keys of *node*, unless the result would be too big."""
            size = len(node.value)
            for key, value in node.value:
                if key.tag == "tag:yaml.org,2002:merge":
                    parts = value.value if isinstance(value, yaml.SequenceNode) else [value]
                    for part in parts:
                        if isinstance(part, yaml.MappingNode):
                            self.flatten_mapping(part)
                            size += len(part.value)
            if size > _YAML_MERGED_KEYS:
                raise ValueError("too many merged keys")
            super().flatten_mapping(node)  # type: ignore[misc]

    own = yaml.safe_load(_precommit_block())[0]
    for base in {yaml.SafeLoader, getattr(yaml, "CSafeLoader", yaml.SafeLoader)}:
        loader = type("BoundedLoader", (_Bounded, base), {})
        try:
            loaded = yaml.load(text, Loader=loader)
        except Exception as exc:  # a constructor can raise nearly anything for a bad value
            raise ValueError("pre-commit cannot load it") from exc
        repos = loaded.get("repos") if isinstance(loaded, dict) else None
        if not isinstance(repos, list) or len(repos) != count or repos[index] != own:
            raise ValueError("pre-commit would not read the HyoDo entry from it")


def build_github_actions_workflow() -> str:
    """Return the full ``.github/workflows/hyodo.yml`` content.

    A dedicated new file HyoDo owns outright (not a merge target) — there is
    no pre-existing "hyodo.yml" this could collide with.
    """
    return (
        "name: HyoDo quality gates\n"
        "\n"
        "on:\n"
        "  pull_request:\n"
        "  push:\n"
        "    branches: [main]\n"
        "\n"
        "jobs:\n"
        "  hyodo-check:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        f"      - uses: actions/checkout@{_CHECKOUT_PIN} # v7\n"
        f"      - uses: lofibrainwav/HyoDo/.github/actions/hyodo@v{__version__}\n"
    )


def build_starter_policy() -> str:
    """Return a permissive starter ``.hyodo/policy.toml``.

    Installed by ``hyodo connect claude-code`` only when no policy file is
    already present -- never overwrites an existing one (see
    :func:`plan_target`). Every restriction ships commented out: the
    operator opts in explicitly. ``blocked_path_globs`` is the one
    exception, uncommented, because a starter policy that lets a hook read
    ``.env``/private keys by default undersells "quality gate" -- these are
    the handful of paths almost nobody wants an agent touching.
    """
    return (
        f'schema = "{POLICY_SCHEMA_ID}"\n'
        "\n"
        "# Starter policy installed by `hyodo connect claude-code`.\n"
        "# Permissive by default: nothing else is restricted until you opt in.\n"
        "#\n"
        "# max_steps = 50                     # cap steps per run_id\n"
        '# allowed_tools = ["Read", "Bash"]   # restrict tool calls (unlisted -> DENY)\n'
        "\n"
        "blocked_path_globs = [\n"
        '    ".env",\n'
        '    "*.pem",\n'
        '    "id_rsa*",\n'
        '    ".hyodo/**",\n'
        "]\n"
    )


# --------------------------------------------------------------------------
# Planning — one PlannedFile per file a target touches, dry-run and --write
# share this.
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class PlannedFile:
    """One file ``connect`` would create or modify for a target."""

    path: Path
    content: str
    existed_before: bool
    will_change: bool


@dataclass(frozen=True)
class TargetPlan:
    """The outcome of planning one harness target."""

    name: str
    status: str  # "would_write" | "written" | "up_to_date" | "unobserved" | "unknown"
    message: str
    files: tuple[PlannedFile, ...] = field(default_factory=tuple)
    shadow_ignored: bool = False


def plan_target(name: str, root: Path, *, shadow: bool) -> TargetPlan:
    """Compute what ``connect`` would do for *name*, writing nothing.

    Raises :class:`~hyodo.json_input.UnreadableConfigError` when a file that the
    plan depends on exists but cannot be read, so it is never replaced as missing.
    """
    if name in UNOBSERVED_TARGETS:
        return TargetPlan(name=name, status="unobserved", message=UNOBSERVED_MESSAGE)
    if name not in WRITABLE_TARGETS:
        return TargetPlan(name=name, status="unknown", message=f"unknown target: {name}")

    # Every write updates this record, so a damaged one must stop the preview too.
    state = load_connect_state(root)
    shadow_ignored = False
    extra_files: tuple[PlannedFile, ...] = ()
    if name == "claude-code":
        path = CLAUDE_SETTINGS_RELATIVE_PATH
        existing = read_existing_object(root / path)
        current_text = read_existing_text(root / path)
        hooks = require_type(root / path, existing, "hooks", dict)
        for hook_event in ("PreToolUse", "PostToolUse"):
            require_type(root / path, hooks, hook_event, list)
        try:
            new_settings = build_claude_code_settings(existing, shadow=shadow)
        except ValueError as exc:
            raise UnreadableConfigError(
                f"{root / path} cannot be merged: {exc}. Change or remove that hook by hand"
            ) from exc
        content = dump_object(root / path, new_settings)
        # A missing policy.toml is what made shadow mode (and every hook) fail
        # closed with nothing to evaluate against -- bootstrap a permissive
        # starter policy alongside the hooks so a fresh `connect` leaves a
        # working policy in place, never leaving the file absent.
        policy_text = read_existing_text(root / POLICY_RELATIVE_PATH)
        if policy_text is None:
            extra_files = (
                PlannedFile(
                    path=POLICY_RELATIVE_PATH,
                    content=build_starter_policy(),
                    existed_before=False,
                    will_change=True,
                ),
            )
        elif str(POLICY_RELATIVE_PATH) in _tracked_paths(state):
            # HyoDo wrote this policy before (possibly since hand-edited by the
            # operator). Keep tracking it for --status drift, but the content is
            # always exactly what is on disk right now, so this is never a
            # rewrite -- an operator's edits to their own starter policy are
            # never reverted.
            extra_files = (
                PlannedFile(
                    path=POLICY_RELATIVE_PATH,
                    content=policy_text,
                    existed_before=True,
                    will_change=False,
                ),
            )
        # else: a policy.toml already existed that HyoDo never wrote (an
        # operator's own file) -- never overwrite it, and never start tracking
        # it either.
    elif name == "pre-commit":
        path = PRECOMMIT_CONFIG_RELATIVE_PATH
        current_text = read_existing_text(root / path, keep_line_ends=True)
        try:
            content = build_precommit_config(current_text)
        except ValueError as exc:
            raise UnreadableConfigError(
                f"{root / path} cannot be extended: {exc}. Add the HyoDo entry by hand"
            ) from exc
        shadow_ignored = shadow  # pre-commit always enforces; --shadow is a no-op here.
    else:  # github-actions
        path = GITHUB_WORKFLOW_RELATIVE_PATH
        current_text = read_existing_text(root / path)
        content = build_github_actions_workflow()
        shadow_ignored = shadow  # CI always enforces; --shadow is a no-op here.

    planned = PlannedFile(
        path=path,
        content=content,
        existed_before=current_text is not None,
        will_change=current_text != content,
    )
    files = (planned, *extra_files)
    status = "would_write" if any(f.will_change for f in files) else "up_to_date"
    messages = [
        (f"{f.path} would be created" if not f.existed_before else f"{f.path} would be updated")
        if f.will_change
        else f"{f.path} already up to date"
        for f in files
    ]
    message = "; ".join(messages)
    return TargetPlan(
        name=name, status=status, message=message, files=files, shadow_ignored=shadow_ignored
    )


# --------------------------------------------------------------------------
# .hyodo/connect.json — the "what did we write" ledger status/drift reads.
# --------------------------------------------------------------------------


def load_connect_state(root: Path) -> dict[str, Any]:
    """Read ``.hyodo/connect.json``, or an empty ``hyodo.connect/v1`` state.

    Raises :class:`~hyodo.json_input.UnreadableConfigError` for a damaged file.
    """
    empty: dict[str, Any] = {"schema_version": CONNECT_SCHEMA_VERSION, "targets": {}}
    data = read_existing_object(root / CONNECT_RELATIVE_PATH)
    if data is None:
        return empty
    targets = data.get("targets")
    supported = data.get("schema_version") == CONNECT_SCHEMA_VERSION
    if (
        not supported
        or not isinstance(targets, dict)
        or not all(
            isinstance(target, dict)
            and isinstance(target.get("files"), list)
            and all(
                isinstance(entry, dict)
                and isinstance(entry.get("path"), str)
                and isinstance(entry.get("digest"), str)
                for entry in target["files"]
            )
            for target in targets.values()
        )
    ):
        raise UnreadableConfigError(f"{root / CONNECT_RELATIVE_PATH} is not a valid connect record")
    return data


def save_connect_state(root: Path, state: dict[str, Any]) -> None:
    """Write *state* to ``.hyodo/connect.json``, creating the directory if needed."""
    path = root / CONNECT_RELATIVE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text(path, dump_object(path, state))


def _text_digest(text: str) -> str | None:
    """Digest of *text* as ``read_text`` returns it, whatever its line ends are."""
    return content_digest(text.replace("\r\n", "\n").replace("\r", "\n"))


def _written_digests(state: dict[str, Any]) -> dict[str, str | None]:
    """The digest of the exact text of each file as HyoDo last wrote it.

    ``digest`` ignores line ends, so ``--status`` does not report them as drift. Records of
    4.24.3 have only that one, and it is exact for them: 4.24.3 wrote ``\\n``.
    """
    files = [file for target in state.get("targets", {}).values() for file in target["files"]]
    return {file["path"]: file.get("written_digest", file["digest"]) for file in files}


def _tracked_paths(state: dict[str, Any]) -> set[str]:
    tracked: set[str] = set()
    for target_state in state.get("targets", {}).values():
        for entry in target_state.get("files", []):
            tracked.add(entry["path"])
    return tracked


def write_target(name: str, root: Path, *, shadow: bool, state: dict[str, Any]) -> TargetPlan:
    """Write *name*'s files (idempotent) and update *state* in place.

    Returns the same shape as :func:`plan_target`, with completed writes marked
    ``written``; ``state`` is mutated with
    a fresh ``targets[name]`` entry (path, digest, shadow flag, timestamp,
    backup path if one was made).
    """
    plan = plan_target(name, root, shadow=shadow)
    if plan.status in ("unobserved", "unknown"):
        return plan

    written_before = _written_digests(state)
    written_files: list[dict[str, Any]] = []
    for planned in plan.files:
        full = root / planned.path
        if planned.will_change:
            backup_rel: str | None = None
            # A copy is needed unless the file is still as HyoDo wrote it.
            current = read_existing_text(full, keep_line_ends=True)
            if current is not None and content_digest(current) != written_before.get(
                str(planned.path)
            ):
                backup_rel = str(planned.path.with_name(back_up(full).name))
            full.parent.mkdir(parents=True, exist_ok=True)
            write_text(full, planned.content)
            written_files.append(
                {
                    "path": str(planned.path),
                    "digest": _text_digest(planned.content),
                    "written_digest": content_digest(planned.content),
                    "backup": backup_rel,
                }
            )
        else:
            # Idempotent no-op write: keep the existing tracked record for this
            # file (digest unchanged) so --status has something to compare.
            existing_entry = next(
                (
                    entry
                    for target_state in state.get("targets", {}).values()
                    for entry in target_state.get("files", [])
                    if entry["path"] == str(planned.path)
                ),
                None,
            )
            written_files.append(
                existing_entry
                or {
                    "path": str(planned.path),
                    "digest": _text_digest(planned.content),
                    "written_digest": None,  # HyoDo did not write this file
                    "backup": None,
                }
            )

    state.setdefault("targets", {})[name] = {
        "shadow": shadow and not plan.shadow_ignored,
        "written_at": datetime.now(timezone.utc).isoformat(),
        "files": written_files,
    }
    if plan.status == "would_write":
        backups = {entry["path"]: entry["backup"] for entry in written_files if entry["backup"]}
        written = [str(file.path) for file in plan.files if file.will_change]
        return replace(
            plan,
            status="written",
            message="; ".join(
                f"{path} written"
                + (f" (the earlier file is kept as {backups[path]})" if path in backups else "")
                for path in written
            ),
        )
    return plan


# --------------------------------------------------------------------------
# --status drift check
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class DriftReport:
    """One file's drift status: whether it still matches what ``connect`` wrote."""

    target: str
    path: str
    status: str  # "ok" | "UNOBSERVED"
    reason: str | None = None


def check_claude_hook_shape(root: Path) -> list[str]:
    """Report an installed enforce-mode PreToolUse hook missing its failure guard."""
    try:
        settings = read_existing_object(root / CLAUDE_SETTINGS_RELATIVE_PATH)
    except OSError:
        return []
    hooks = settings.get("hooks") if settings else None
    if not isinstance(hooks, dict) or not isinstance(hooks.get("PreToolUse"), list):
        return []
    for entry in hooks["PreToolUse"]:
        for hook in _hooks_with(entry, HOOK_PRE_COMMAND_PREFIX):
            if "--shadow" in hook["command"].split():
                continue
            if hook.get("onFailure") != HOOK_ON_FAILURE_BLOCK:
                return [
                    "Warning: HyoDo PreToolUse hook lacks onFailure=block. "
                    "Re-run hyodo connect claude-code --write."
                ]
    return []


def check_status(root: Path) -> list[DriftReport]:
    """Compare every file ``connect`` wrote against its recorded digest."""
    try:
        state = load_connect_state(root)
    except UnreadableConfigError:
        path = str(CONNECT_RELATIVE_PATH)
        return [DriftReport("connect", path, "UNOBSERVED", "unreadable")]
    reports: list[DriftReport] = []
    for target_name, target_state in state.get("targets", {}).items():
        for entry in target_state.get("files", []):
            full = root / entry["path"]
            if not full.is_file():
                reports.append(
                    DriftReport(target_name, entry["path"], "UNOBSERVED", "file_missing")
                )
                continue
            try:
                current = full.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                reports.append(DriftReport(target_name, entry["path"], "UNOBSERVED", "unreadable"))
                continue
            if _text_digest(current) != entry["digest"]:
                reports.append(
                    DriftReport(target_name, entry["path"], "UNOBSERVED", "digest_mismatch")
                )
            else:
                reports.append(DriftReport(target_name, entry["path"], "ok"))
    return reports


# --------------------------------------------------------------------------
# Claude Code hook payload mapping (PreToolUse/PostToolUse -> hyodo.agent-event/v1)
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class MappedHookEvent:
    """A Claude Code hook payload, mapped to a raw ``hyodo.agent-event/v1`` dict."""

    raw: dict[str, Any]
    root: Path


def map_claude_code_hook_payload(
    payload: Any, default_root: Path
) -> tuple[MappedHookEvent | None, str | None]:
    """Map one Claude Code ``PreToolUse``/``PostToolUse`` hook JSON payload.

    Field mapping is fixed by the Phase 1-D spec (docs/CONNECT.md mirrors the
    table). Returns ``(None, reason)`` for anything that cannot be honestly
    mapped — callers must treat that as UNOBSERVED, never invent a decision.
    """
    if not isinstance(payload, dict):
        return None, "not_an_object"

    tool_use_id = payload.get("tool_use_id")
    session_id = payload.get("session_id")
    hook_event_name = payload.get("hook_event_name")
    if not _is_str(tool_use_id):
        return None, "missing_field:tool_use_id"
    if not _is_str(session_id):
        return None, "missing_field:session_id"
    if not _is_str(hook_event_name):
        return None, "missing_field:hook_event_name"
    if hook_event_name not in ("PreToolUse", "PostToolUse"):
        return None, "unsupported_hook_event_name"

    kind = "tool_call" if hook_event_name == "PreToolUse" else "tool_result"

    cwd = payload.get("cwd")
    effective_root = Path(cwd) if _is_str(cwd) else default_root
    step_index = count_run_events(effective_root, session_id)
    tags: list[str] = []
    if step_index is None:
        # The ledger could not be observed; zero is a placeholder, and the tag
        # keeps that fact in the record instead of handing out a free zero.
        step_index = 0
        tags.append("step_index:unobserved")

    tool_name = payload.get("tool_name")
    tool_input_raw = payload.get("tool_input")
    tool_input: dict[str, Any] = tool_input_raw if isinstance(tool_input_raw, dict) else {}
    tool: dict[str, Any] = {"name": tool_name if _is_str(tool_name) else None}

    file_path = tool_input.get("file_path")
    if _is_str(file_path):
        tool["paths"] = [file_path]

    url = tool_input.get("url")
    if _is_str(url):
        parsed = urlsplit(url)
        path_and_query = parsed.path + (f"?{parsed.query}" if parsed.query else "")
        tool["urls"] = [{"domain": parsed.netloc, "path": path_and_query or "/"}]

    command = tool_input.get("command")
    if _is_str(command):
        tool["args_digest"] = content_digest(command)

    raw: dict[str, Any] = {
        "schema_version": AGENT_EVENT_SCHEMA_VERSION,
        "event_id": tool_use_id,
        "run_id": session_id,
        # The hook payload carries no timestamp; synthesized at receipt time.
        "ts": datetime.now(timezone.utc).isoformat(),
        "kind": kind,
        "step_index": step_index,
        "actor": "agent",
        # The hook already uses session_id as run_id; actor_id additionally
        # carries the same value so two labelled agents in one run can be
        # told apart downstream (hyodo/graph_view.py build_actor_rows).
        "actor_id": session_id,
        "tool": tool,
    }
    if tags:
        raw["meta"] = {"tags": tags}
    return MappedHookEvent(raw=raw, root=effective_root), None
