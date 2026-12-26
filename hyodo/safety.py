"""Lightweight safety scan helpers for the public HyoDo CLI.

These checks are early-warning signals only. They do not replace secret scanning,
SAST, dependency audit, tests, or human security review.
"""

from __future__ import annotations

import errno
import itertools
import json
import os
import posixpath
import re
import shutil
import subprocess
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

from hyodo.exceptions import (
    ScanExceptionsConfig,
    ScanExceptionsConfigError,
    load_scan_exceptions,
    safety_exception_reason,
)
from hyodo.json_input import parse_json
from hyodo.workspace_io import open_workspace_file, open_workspace_root

# Secret-like patterns (high signal, intentionally narrow to limit false positives).
SECRET_PATTERNS: Sequence[tuple[str, re.Pattern[str]]] = (
    ("aws_access_key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("github_token", re.compile(r"gh[pousr]_[A-Za-z0-9_]{20,}")),
    ("slack_token", re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}")),
    ("private_key_block", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    (
        "generic_api_key_assignment",
        re.compile(
            r"(?i)\b(api[_-]?key|secret[_-]?key|access[_-]?token|password)\b\s*[:=]\s*['\"](?P<value>[^'\"]{8,})['\"]"
        ),
    ),
)

# These values are conventional documentation placeholders, not a blanket
# exemption for tests/examples. Values containing only a generic word such as
# ``test`` remain findings because they may still be usable credentials.
_OBVIOUS_PLACEHOLDER_VALUES: Sequence[re.Pattern[str]] = (
    re.compile(
        r"(?i)^(?:example|placeholder|dummy)(?:[_-](?:api[_-]?key|secret[_-]?key|access[_-]?token|password|value))?$"
    ),
    re.compile(r"(?i)^changeme\d*$"),
    re.compile(r"(?i)^replace[_-]?me(?:[_-](?:api[_-]?key|secret))?$"),
    re.compile(r"(?i)^your[_-][a-z0-9_-]+[_-](?:here|goes[_-]?here)$"),
)

# Two levels, mapped onto the existing severities so the exit contract is unchanged:
#
#   ALWAYS BLOCK -> ``high``   (``hyodo safe --strict`` exits 1)
#   WARN         -> ``medium`` (reported and scored, never fails ``--strict`` by itself)
#   safe         -> no finding (build-artifact cleanup, ``--force-with-lease`` on a feature branch)
#
# A pattern below only *detects a candidate*. Labels whose level depends on the
# arguments (``rm_rf_root``, ``git_push_force``) are decided by a classifier in
# ``_DANGEROUS_CLASSIFIERS``; the rest have one fixed level in
# ``DANGEROUS_COMMAND_LEVELS``. The scanner reads text and cannot see the
# repository, so "default branch" means the names in ``_DEFAULT_BRANCH_NAMES``.
DANGEROUS_COMMAND_PATTERNS: Sequence[tuple[str, re.Pattern[str]]] = (
    # Target must begin with `/` (root/absolute), `~` (home) or `$HOME`. `\S*` consumes the
    # rest of the token, so bare `rm -rf /`, `rm -rf /*` and `rm -rf ~` at end of
    # line are detected (the previous trailing `\b` missed non-word-ending targets).
    # Relative targets (`./build`, `build/`) never start with one of those, so they
    # stay undetected.
    # Split flags at their first lowercase f: excluding f from the prefix avoids
    # retrying every possible split of a long force flag when no target follows.
    (
        "rm_rf_root",
        re.compile(
            r"\brm\s+(-[a-eg-zA-Z]*f[a-zA-Z]*\s+|--force\s+|--no-preserve-root\s+|--\s+)*"
            r"[\"']?(?:[/~]|\$HOME(?!\w)|\$\{HOME(?!\w))\S*"
        ),
    ),
    ("git_reset_hard", re.compile(r"\bgit\s+reset\s+--hard\b")),
    # Every `git push` is a candidate; the classifier keeps only forced ones.
    ("git_push_force", re.compile(r"\bgit\s+push\b[^\n;&|`)]*")),
    ("drop_database", re.compile(r"(?i)\bDROP\s+(DATABASE|SCHEMA)\b")),
    ("drop_table", re.compile(r"(?i)\bDROP\s+TABLE\b")),
    (
        "truncate_table",
        re.compile(
            # `TRUNCATE TABLE x` in any case; bare `TRUNCATE x` only in SQL's upper case and
            # only when a table name ends the statement, so prose ("truncate the output")
            # and code (`file.truncate(0)`, `truncate -s 0 log`) do not match.
            r"(?i:\bTRUNCATE\s+(?:TABLE|ONLY)\b)"
            r'|\bTRUNCATE\s+[A-Za-z_][\w."]*[ \t]*(?:;|$|\b(?:CASCADE|RESTART|CONTINUE)\b)',
            re.MULTILINE,
        ),
    ),
    ("chmod_777", re.compile(r"\bchmod\s+(-R\s+)?777\b")),
)

LEVEL_BLOCK = "block"
LEVEL_WARN = "warn"
_LEVEL_CLASSIFIED = "classified"

#: Level of every label in ``DANGEROUS_COMMAND_PATTERNS``. ``classified`` means the
#: argument-aware classifier decides per match. A new label must be added here.
DANGEROUS_COMMAND_LEVELS: dict[str, str] = {
    "rm_rf_root": _LEVEL_CLASSIFIED,
    "git_push_force": _LEVEL_CLASSIFIED,
    "git_reset_hard": LEVEL_BLOCK,
    "drop_database": LEVEL_BLOCK,
    "drop_table": LEVEL_BLOCK,
    "truncate_table": LEVEL_BLOCK,
    "chmod_777": LEVEL_BLOCK,
}

_LEVEL_SEVERITY = {LEVEL_BLOCK: "high", LEVEL_WARN: "medium"}

#: Legacy floor: the dangerous-command patterns as they were before the two-level check
#: (every match was ``high``, so ``hyodo safe --strict`` exited 1). The forced-push
#: pattern is run through a linear equivalent just below. The two-level classification may
#: only ADD coverage. Whatever one of these matches stays ALWAYS BLOCK, even where the
#: classifier above would warn or pass. Do not narrow these patterns; a new form belongs in
#: ``DANGEROUS_COMMAND_PATTERNS``. ``tests/test_safety_two_level.py`` checks this floor
#: against its own independent copy of the old patterns.
_LEGACY_BLOCK_PATTERNS: dict[str, re.Pattern[str]] = {
    "rm_rf_root": re.compile(r"\brm\s+(-[a-eg-zA-Z]*f[a-zA-Z]*\s+|--force\s+)*[/~]\S*"),
    "git_reset_hard": re.compile(r"\bgit\s+reset\s+--hard\b"),
    "drop_database": re.compile(r"(?i)\bDROP\s+(DATABASE|SCHEMA)\b"),
    "drop_table": re.compile(r"(?i)\bDROP\s+TABLE\b"),
    "chmod_777": re.compile(r"\bchmod\s+(-R\s+)?777\b"),
}

# The old forced-push pattern was ``\bgit\s+push\b[^\n]*\s--force\b``. Run as one regex it
# retries the rest of the line from every ``git push`` and goes quadratic on a line made of
# repeated ``git push``. This pair accepts exactly the same text in linear time: the first
# ``git push`` of a line is enough, because a later one only has a shorter tail to search.
# (``\s`` may be the line's own newline, so the search window reaches one line further.)
_LEGACY_PUSH_START = re.compile(r"\bgit\s+push\b")
_LEGACY_PUSH_FORCE = re.compile(r"\s--force\b")


def _legacy_push_force_hit(text: str) -> int | None:
    pos = 0
    checked_to = -1  # end of the last line whose tail was searched
    while (start := _LEGACY_PUSH_START.search(text, pos)) is not None:
        pos = start.end()
        if pos <= checked_to:
            continue  # same line as an earlier push, so a shorter tail: already searched
        eol = text.find("\n", pos)
        eol = len(text) if eol < 0 else eol
        force = _LEGACY_PUSH_FORCE.search(text, pos, min(len(text), eol + 9))
        if force is not None and force.start() <= eol:
            return start.start()
        checked_to = eol
    return None


def _legacy_floor_hit(label: str, text: str) -> int | None:
    """Offset of the first match of the pre-two-level pattern for *label*, else ``None``."""
    if label == "git_push_force":
        return _legacy_push_force_hit(text)
    pattern = _LEGACY_BLOCK_PATTERNS.get(label)
    match = pattern.search(text) if pattern is not None else None
    return match.start() if match is not None else None


_LEGACY_FLOOR_REASON = "blocked before the two-level check; kept at block"

#: Names read as "the default branch" when a push names its target.
_DEFAULT_BRANCH_NAMES = frozenset({"main", "master", "trunk"})

#: Top-level directories whose removal wipes a system or every user's data.
_SYSTEM_TOP_DIRS = frozenset(
    {
        "Applications",
        "Library",
        "System",
        "Users",
        "Volumes",
        "bin",
        "boot",
        "dev",
        "etc",
        "home",
        "lib",
        "lib32",
        "lib64",
        "media",
        "mnt",
        "opt",
        "private",
        "proc",
        "root",
        "sbin",
        "srv",
        "sys",
        "usr",
        "var",
    }
)

#: Directory names that are machine-written build or test output (besides
#: ``_SKIPPED_DIR_NAMES``): removing one is routine, not a warning.
_BUILD_ARTIFACT_DIRS = frozenset(
    {
        ".cache",
        ".next",
        ".nuxt",
        ".parcel-cache",
        ".tox",
        ".turbo",
        "coverage",
        "htmlcov",
    }
)

_HOME_SENTINEL = "~"


#: Letters that can stand before the opening quote of a string, as in ``f"..."``.
_STRING_PREFIXES = frozenset({"r", "b", "f", "u", "br", "rb", "fr", "rf"})
_TOKEN_BEFORE = re.compile(r"[^\W\d_]*\Z")


class _LineQuotes:
    """Tell which quotes are open before a command on its line, and where the line ends.

    Such a quote belongs to the text around the command, for example a string in
    source code, so it ends the command. Every other quote is shell syntax. Ask for
    ascending positions: each character is then read once.
    """

    def __init__(self, text: str) -> None:
        self._text = text
        self._pos = 0
        self._open = ""
        self.end = -1

    def before(self, pos: int) -> str:
        """Return the open quotes at *pos*, the outer one first."""
        text = self._text
        if pos > self.end:
            self._pos, self._open = text.rfind("\n", 0, pos) + 1, ""
            newline = text.find("\n", pos)
            self.end = len(text) if newline < 0 else newline
        while self._pos < pos:
            char = text[self._pos]
            if char == "\\":
                self._pos += 1
            elif char in self._open:
                self._open = self._open[: self._open.index(char)]
            elif char == '"' or (char == "'" and not self._is_apostrophe(self._pos)):
                self._open += char
            self._pos += 1
        return self._open

    def _is_apostrophe(self, pos: int) -> bool:
        """Whether the quote at *pos* is inside a word of prose, as in ``don't``."""
        found = _TOKEN_BEFORE.search(self._text, max(0, pos - 3), pos)
        letters = found.group() if found is not None else ""
        after = self._text[pos + 1 : pos + 2]
        return bool(letters) and after.isalpha() and letters.lower() not in _STRING_PREFIXES


# A shell does not expand these characters when they are quoted, so a quoted one is
# only a part of a name. Each is moved to a private code point to tell them apart.
# ``$`` is different: it expands in double quotes. ``${...}`` stays as it is there.
_LITERAL_WHEN_QUOTED = re.compile(r"\$\{[^}]*\}|[*?~,\[\]{}\\]")
_LITERAL_IN_SINGLE_QUOTES = re.compile(r"[*?~,\[\]{}\\$]")
_LITERAL_OFFSET = 0xE000
_UNMARK_LITERALS = {_LITERAL_OFFSET + ord(char): char for char in "*?~,[]{}\\$"}


def _mark_literals(quoted: str, *, expands: bool) -> str:
    """Mark the characters of a quoted part that a shell would not expand."""
    pattern = _LITERAL_WHEN_QUOTED if expands else _LITERAL_IN_SINGLE_QUOTES
    return pattern.sub(
        lambda found: found[0] if len(found[0]) > 1 else chr(_LITERAL_OFFSET + ord(found[0])),
        quoted,
    )


def _shell_words(text: str, pos: int, limit: int, outer: str) -> Iterator[str]:
    """Yield the shell words of a command in ``text[pos:limit]``, with quotes removed.

    *outer* holds the quotes that were open before the command. One of them ends the
    command, and so does a quote that is not closed again, because it closes a string
    that began on an earlier line. An unclosed quote at the start of a word is skipped.
    Quoted characters that a shell would not expand are marked: see `_mark_literals`.
    """
    skip = False  # the next word is the file of a redirection
    while pos < limit:
        word, started, done = "", False, False
        while pos < limit:
            char = text[pos]
            if char in outer:
                # `"rm -rf "$HOME`: the string ends just before the word and goes on with it.
                if started or not re.match(r"[\w/.$~*{]", text[pos + 1 : limit][:1]):
                    done = True
                    break
                outer = outer[: outer.index(char)]
                pos += 1
            elif char in "\"'":
                found = re.compile(f"[^{char}{outer}]*").match(text, pos + 1, limit)
                stop = found.end() if found is not None else limit
                if stop < limit and text[stop] == char:
                    # Inside a double-quoted string an outer shell expands `'$HOME'`.
                    expands = char == '"' or '"' in outer
                    word += _mark_literals(text[pos + 1 : stop], expands=expands)
                    pos = stop + 1
                elif started:
                    done = True
                    break
                else:
                    pos += 1
            elif char.isspace() or char in "`;|&)<>":
                break
            else:
                found = re.compile(r"[^\s\"'`;|&)<>]+").match(text, pos, limit)
                stop = found.end() if found is not None else pos + 1
                word, pos = word + text[pos:stop], stop
            started = True
        redirects = not done and text[pos : pos + 1] in ("<", ">") and pos < limit
        if started and not skip and not (redirects and word.isdigit()):
            yield word
        skip = redirects or (skip and not started)
        if done or (pos < limit and text[pos] in "`;|&)"):
            return
        if pos < limit and (redirects or text[pos].isspace()):
            pos += 1


def _rm_target_level(target: str) -> tuple[str | None, str]:
    """Classify the target of an ``rm``, given as one shell word."""
    home = re.match(r"\$(?:HOME|\{HOME(?::?[-=?+][^}]*)?\})", target)
    if home is not None:
        # `]`, `}` and `\n` can be text that follows the command, as in `[rm $HOME]`.
        if re.match(r"[^/*{\]}\\]|\\(?![nrt])", target[home.end() :]):
            return LEVEL_WARN, "a path beside the home folder"
        target = "~" + target[home.end() :]
    if not target.startswith(("/", "~")):
        return None, "a relative path"  # such as a quoted "~" or a single-quoted '$HOME'
    wild = False
    while True:  # peel trailing slashes and glob tails: `/*`, `/.*`
        stripped = target.rstrip("/")
        for tail in ("/.*", "/*"):
            if stripped.endswith(tail):
                stripped, wild = stripped[: -len(tail)], True
        if stripped == target:
            break
        target = stripped
    if target.startswith("~"):
        user = target[1:].split("/", 1)[0]
        rest = target[1 + len(user) :]
        target = "/Users/" + (user or _HOME_SENTINEL) + rest
    path = posixpath.normpath("/" + target.lstrip("/")) if target else "/"
    parts = [part for part in path.split("/") if part]
    if not parts:
        return LEVEL_BLOCK, "filesystem root"
    if len(parts) == 1 and parts[0] in _SYSTEM_TOP_DIRS:
        return LEVEL_BLOCK, "system or home-parent directory"
    if parts[0] in ("Users", "home") and len(parts) == 2:
        return LEVEL_BLOCK, "home folder"
    last = parts[-1]
    if last in _SKIPPED_DIR_NAMES or last in _BUILD_ARTIFACT_DIRS or last.endswith(".egg-info"):
        return None, "build artifact"
    if wild:
        return LEVEL_WARN, "everything under an absolute or home path"
    return LEVEL_WARN, "absolute or home path"


def _classify_rm(match: re.Match[str], quotes: _LineQuotes) -> tuple[str | None, str]:
    """``rm`` candidate -> (level, reason). The last token starts the matched target."""
    outer = quotes.before(match.start())
    token = match.group().split()[-1]
    words = _shell_words(match.string, match.end() - len(token), quotes.end, outer)
    level, reason = _rm_target_level(next(words, ""))
    if level == LEVEL_BLOCK and token.startswith("'$") and '"' in outer:
        # `"rm '$HOME'"`: a shell expands it before the command runs, Python does not.
        return LEVEL_WARN, "the home folder, or a plain name if no shell reads the outer quotes"
    return level, reason


_LONG_FORCE_FLAGS = frozenset({"--force", "--force-with-lease", "--force-if-includes"})


#: ``git push`` options whose value can be the next word.
_PUSH_VALUE_OPTIONS = frozenset(
    {"--exec", "--push-option", "--receive-pack", "--recurse-submodules", "--repo"}
)


def _classify_git_push(match: re.Match[str], quotes: _LineQuotes) -> tuple[str | None, str]:
    """``git push`` candidate -> (level, reason); a ``None`` level is not a forced push."""
    force = long_force = every_ref = mirror = False
    positional: list[str] = []
    options_done = False
    outer = quotes.before(match.start())
    words = _shell_words(match.string, match.start(), match.end(), outer)
    for marked in itertools.islice(words, 2, None):
        word = marked.translate(_UNMARK_LITERALS)  # Git reads `*` itself, quoted or not
        if options_done or not word.startswith("-") or word == "-":
            positional.append(word)
        elif word == "--":
            options_done = True
        elif word.startswith("--"):
            name = word.split("=", 1)[0]
            if name in _LONG_FORCE_FLAGS:
                long_force = True
            elif name in ("--all", "--branches"):  # two names for one option
                every_ref = True
            elif name in ("--mirror", "--no-mirror"):  # the last one counts
                mirror = name == "--mirror"
            elif word in _PUSH_VALUE_OPTIONS:
                next(words, "")
        else:  # a short cluster such as -f or -fu; `o` takes the rest or the next word
            flags, option, value = word[1:].partition("o")
            force = force or "f" in flags
            if option and not value:
                next(words, "")
    if long_force:
        return LEVEL_BLOCK, "long force flag"
    refspecs: list[str] = []
    rest = iter(positional[1:])  # the first positional argument is the remote
    for spec in rest:  # `tag <name>` is short for refs/tags/<name>
        refspecs.append("refs/tags/" + next(rest, "") if spec == "tag" else spec)
    plus = any(spec.startswith("+") for spec in refspecs)
    if not (force or plus):
        if mirror:
            return LEVEL_WARN, "a mirror push overwrites and deletes remote refs"
        return None, "not forced"
    # Git reads `heads/main` as refs/heads/main if the remote has that branch.
    destinations = [
        re.sub(r"^(?:refs/)?heads/", "", spec.lstrip("+").rsplit(":", 1)[-1]) for spec in refspecs
    ]
    # "*" and a bare ":" stand for several branches, so they can include the default.
    wide = any("*" in dest for dest in destinations) or any(
        spec.lstrip("+") == ":" for spec in refspecs
    )
    default = any(dest in _DEFAULT_BRANCH_NAMES for dest in destinations)
    if every_ref or mirror or wide or default:
        return LEVEL_BLOCK, "forced push to the default branch or to every ref"
    return LEVEL_WARN, "forced push without a lease"


_DANGEROUS_CLASSIFIERS = {
    "rm_rf_root": _classify_rm,
    "git_push_force": _classify_git_push,
}

_FIXED_REASONS = {
    "git_reset_hard": "discards uncommitted work",
    "drop_database": "drops a database or schema",
    "drop_table": "drops a table",
    "truncate_table": "empties a table",
    "chmod_777": "makes files world-writable",
}


def _classify_dangerous(
    label: str, match: re.Match[str], quotes: _LineQuotes
) -> tuple[str | None, str]:
    """Return ``(level, reason)`` for one candidate match; a ``None`` level passes."""
    classifier = _DANGEROUS_CLASSIFIERS.get(label)
    if classifier is not None:
        return classifier(match, quotes)
    return DANGEROUS_COMMAND_LEVELS[label], _FIXED_REASONS.get(label, "high-risk command")


PRODUCTION_IMPACT_PATTERNS: Sequence[tuple[str, re.Pattern[str]]] = (
    ("migration", re.compile(r"(?i)\b(alembic|django\.db\.migrations|flyway|liquibase)\b")),
    (
        "production_env",
        re.compile(r"(?i)\b(NODE_ENV|ENV|ENVIRONMENT)\b\s*[:=]\s*['\"]?prod(uction)?['\"]?"),
    ),
    ("deploy_keyword", re.compile(r"(?i)\b(kubectl\s+apply|terraform\s+apply|helm\s+upgrade)\b")),
    ("schema_change", re.compile(r"(?i)\b(ALTER\s+TABLE|CREATE\s+TABLE|DROP\s+COLUMN)\b")),
)

ROLLBACK_HINT_PATTERNS: Sequence[re.Pattern[str]] = (
    re.compile(r"(?i)\balembic\b"),
    re.compile(r"(?i)\bmigration(s)?\b"),
    re.compile(r"(?i)\brollback\b"),
    re.compile(r"(?i)\brevert\b"),
)

_BINARY_SUFFIXES = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".pdf",
    ".zip",
    ".gz",
    ".whl",
    ".so",
    ".dylib",
}

# Build/test caches: machine-written, never reviewed, and they crowd real
# sources out of the file cap. Matched by directory name so the guard also
# holds outside a git checkout.
_SKIPPED_DIR_NAMES = frozenset(
    {
        ".hypothesis",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        "__pycache__",
        "node_modules",
        ".venv",
        "venv",
        "dist",
        "build",
    }
)

# A suffix blocklist can only exclude what it already lists. `.coverage`
# (a SQLite database) has no suffix at all, so it slipped through, was decoded
# with errors="replace", and its internal `CREATE TABLE` text matched the
# schema_change pattern. Sniff content instead, the way git does.
_BINARY_SNIFF_BYTES = 8_000

#: Substring of an ``error:`` source string meaning the scanner binary was never found.
#: Distinguishes "you don't have this tool" (a known gap) from "the tool ran and broke"
#: (an unobserved scan) — the two deserve different severities. Deliberately the same
#: wording humans already read in the message, so there is one string and not two.
NOT_INSTALLED = "not installed"

#: Default ceiling on how many files a corpus sweep reads. Anything past it, in sorted
#: order, is never examined — so the number is a coverage statement, not a detail.
_DEFAULT_SCAN_CAP = 40


def _looks_binary(path: Path, sniff_bytes: int = _BINARY_SNIFF_BYTES) -> bool:
    """Return True when *path* holds binary data (a NUL byte in its head).

    Unreadable files are reported as non-binary so the caller's own OSError
    handling still runs — a read failure must not be silently swallowed here.
    """
    try:
        with path.open("rb") as handle:
            return b"\x00" in handle.read(sniff_bytes)
    except OSError:
        return False


def is_scannable_file(path: Path, root: Path | None = None) -> bool:
    """Single decision point for "does this file belong in the corpus?".

    Both corpus builders call this, so the rule cannot drift between them.

    Deliberately absent: any use of .gitignore. Ignored files are where live
    credentials actually sit (`.env` is the canonical example), so skipping
    them would blind the scanner precisely where it matters most. Narrow by
    content and by build-cache name, never by "git does not track it".
    """
    if not path.is_file():
        return False
    if any(part.startswith(".git") for part in path.parts):
        return False
    if any(part in _SKIPPED_DIR_NAMES for part in path.parts):
        return False
    if path.suffix.lower() in _BINARY_SUFFIXES:
        return False
    if root is None:
        return not _looks_binary(path)
    # Sniff through the same contained, no-follow read the scan uses, so a
    # swapped link cannot make even the binary probe open a file outside root.
    try:
        head = _read_contained_bytes(root, path, _BINARY_SNIFF_BYTES)
    except OSError:
        return True  # the caller's contained read fails and reports it
    return b"\x00" not in head


@dataclass(frozen=True)
class Finding:
    """Describe one immutable finding produced by a safety scan."""

    category: str
    severity: str  # high | medium | low | info
    label: str
    detail: str
    path: str | None = None
    line: int | None = None


def _line_at(text: str, index: int) -> int:
    """1-based line number for a character offset into *text*."""
    return text.count("\n", 0, index) + 1


def _is_obvious_placeholder(value: str) -> bool:
    """Return whether *value* is a conventional, non-secret placeholder."""
    return any(pattern.fullmatch(value) for pattern in _OBVIOUS_PLACEHOLDER_VALUES)


def _read_text_file(path: Path, max_bytes: int = 200_000) -> str:
    """Read file text. Propagates OSError so scan failures are not silent."""
    with path.open("rb") as stream:
        data = stream.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise OSError(errno.EFBIG, "text exceeds bounded scan size", str(path))
    return data.decode("utf-8", errors="replace")


def _read_contained_text(root: Path, target: Path, max_bytes: int = 200_000) -> str:
    """Read *target* beneath *root* without following a link at read time.

    A containment check by ``resolve()`` followed by a pathname read leaves a
    window in which a checked parent directory can be swapped for a link that
    points outside *root*. This reads through descriptors opened component by
    component with ``O_NOFOLLOW`` (see ``hyodo.workspace_io``), so such a swap
    makes the read fail with ``OSError`` instead of reading outside the root.
    """
    data = _read_contained_bytes(root, target, max_bytes + 1)
    if len(data) > max_bytes:
        raise OSError(errno.EFBIG, "text exceeds bounded scan size", str(target))
    return data.decode("utf-8", errors="replace")


def _read_contained_bytes(root: Path, target: Path, max_bytes: int) -> bytes:
    """Return up to *max_bytes* of *target*, read with *root* pinned by descriptor.

    The root is reopened from ``/`` one component at a time with ``O_NOFOLLOW``
    (``open_workspace_root``), so a root ancestor swapped for a link after
    ``resolve()`` fails the open instead of redirecting it. The target is
    resolved once (links inside the root stay readable) and then read beneath
    the pinned root without following any link.
    """
    resolved_root = root.resolve(strict=True)
    try:
        relative = target.resolve(strict=True).relative_to(resolved_root)
    except ValueError as exc:
        raise OSError(errno.EPERM, "path escapes the scan root", str(target)) from exc
    _, root_fd = open_workspace_root(resolved_root)
    try:
        fd = open_workspace_file(resolved_root, relative, os.O_RDONLY, root_fd=root_fd)
    finally:
        os.close(root_fd)
    with os.fdopen(fd, "rb") as stream:
        return stream.read(max_bytes)


def _iter_files_lexical(root: Path, errors: list[Path] | None = None):
    """Yield directory entries in sorted recursive-path order without materialising a tree.

    A directory that cannot be listed is appended to *errors* when given, so
    the caller can report an incomplete corpus instead of a clean one.
    """
    pending = [(root, True)]
    while pending:
        current, is_directory = pending.pop()
        if is_directory:
            try:
                with os.scandir(current) as entries:
                    children = sorted(entries, key=lambda entry: entry.name, reverse=True)
            except OSError:
                if errors is not None:
                    errors.append(current)
                continue
            for child in children:
                try:
                    if child.name.startswith(".git"):
                        continue
                    if child.is_symlink():
                        # Directory traversal never follows links. Resolve a file
                        # link only when its target remains in the scan root.
                        # strict=True: since Python 3.13 a non-strict resolve() returns a
                        # symlink loop unchanged instead of raising, which would drop the
                        # entry silently and make a partial corpus look complete. A
                        # dangling link has nothing to read and is still skipped.
                        try:
                            resolved = Path(child.path).resolve(strict=True)
                        except FileNotFoundError:
                            continue
                        try:
                            resolved.relative_to(root.resolve())
                        except ValueError:
                            continue
                        if resolved.is_file():
                            pending.append((resolved, False))
                        continue
                    child_is_directory = child.is_dir(follow_symlinks=False)
                    if child_is_directory and child.name in _SKIPPED_DIR_NAMES:
                        continue
                    pending.append((Path(child.path), child_is_directory))
                except (OSError, RuntimeError):
                    if errors is not None:
                        errors.append(Path(child.path))
            continue
        yield current


def collect_scan_corpus(
    path: str | None = None,
    cwd: Path | None = None,
    *,
    coverage: dict[str, int] | None = None,
) -> tuple[str, str]:
    """Return (corpus_text, source_description).

    source prefixes:
      - ``file:`` / ``dir:`` / ``git ...`` / ``empty-corpus`` — success paths
      - ``missing:`` — path does not exist
      - ``error:read:`` — path exists but could not be read (permission/IO)
    """
    root = (cwd or Path.cwd()).resolve()

    if path:
        target = Path(path)
        if not target.is_absolute():
            target = (root / target).resolve()
        if target.is_file():
            try:
                return _read_text_file(target), f"file:{target}"
            except OSError:
                return "", f"error:read:{target}"
        if target.is_dir():
            chunks: list[str] = []
            count = 0
            omitted = 0
            # Continue listing after the body-read cap. Otherwise a late unreadable
            # subtree disappears and a capped corpus looks complete (#562).
            unlisted: list[Path] = []
            for file_path in _iter_files_lexical(target, unlisted):
                if count >= _DEFAULT_SCAN_CAP:
                    # Listing only: no binary sniff or file-body read after the cap.
                    # Omitted count is conservative and may include binary files.
                    omitted += 1
                    continue
                if not is_scannable_file(file_path, target):
                    continue
                try:
                    chunks.append(_read_contained_text(target, file_path))
                except OSError:
                    return "", f"error:read:{file_path}"
                count += 1
            if coverage is not None:
                coverage.update(scanned=count, total=count + omitted, omitted=omitted)
            if unlisted:
                if coverage is not None:
                    coverage["unreadable"] = len(unlisted)
                return "", f"error:read:{unlisted[0]}"
            if omitted:
                return "\n".join(
                    chunks
                ), f"error:partial:dir:{target} ({count} files; {omitted} omitted)"
            return "\n".join(chunks), f"dir:{target} ({count} files)"
        return "", f"missing:{target}"

    # Default: prefer unstaged+staged git diff, fall back to working tree snapshot.
    from hyodo.provenance import clean_git_env

    git_env = clean_git_env()
    try:
        result = subprocess.run(
            ["git", "diff", "HEAD"],
            capture_output=True,
            text=True,
            timeout=20,
            cwd=str(root),
            check=False,
            env=git_env,
        )
        if result.returncode == 0 and result.stdout.strip():
            if coverage is not None:
                sections = re.split(r"(?m)^diff --git ", result.stdout)[1:]
                coverage.update(
                    total=len(sections),
                    scanned=sum(bool(re.search(r"(?m)^@@ ", section)) for section in sections),
                )
            return result.stdout, "git diff HEAD"
        status = subprocess.run(
            ["git", "status", "--porcelain"],
            capture_output=True,
            text=True,
            timeout=10,
            cwd=str(root),
            check=False,
            env=git_env,
        )
        if status.returncode == 0:
            listing = status.stdout or ""
            bodies, read_count = _read_working_tree_files(root, listing, coverage=coverage)
            source = "git status (no diff against HEAD)"
            if read_count:
                source += f" + {read_count} working-tree file(s)"
            return listing + ("\n" + bodies if bodies else ""), source
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        pass

    return "", "empty-corpus"


def _porcelain_paths(listing: str) -> list[str]:
    """Extract the paths from ``git status --porcelain`` output.

    Handles the ``XY path`` shape and the ``XY orig -> new`` rename shape, taking the
    destination for renames since that is the file present on disk.
    """
    paths: list[str] = []
    for line in listing.splitlines():
        if len(line) < 4:
            continue
        entry = line[3:].strip()
        if " -> " in entry:
            entry = entry.split(" -> ", 1)[1]
        entry = entry.strip().strip('"')
        if entry:
            paths.append(entry)
    return paths


def _read_working_tree_files(
    root: Path, listing: str, *, coverage: dict[str, int] | None = None
) -> tuple[str, int]:
    """Read the contents of files named in *listing*. Returns ``(text, files_read)``.

    ``git diff HEAD`` is empty exactly when the only changes are untracked files, so
    without this the default corpus saw ``?? .env.local`` and never the key inside it —
    the most dangerous case got the shallowest look.
    """
    chunks: list[str] = []
    count = 0
    resolved_root = root.resolve()
    total = 0
    unreadable = 0
    for entry in _porcelain_paths(listing):
        candidate = (root / entry).resolve()
        try:
            candidate.relative_to(resolved_root)
        except ValueError:
            continue  # never follow a path out of the workspace
        # git collapses a wholly untracked directory into one "?? dir/" line, so
        # expanding it is what reaches the files inside a newly created folder.
        targets = sorted(candidate.rglob("*")) if candidate.is_dir() else [candidate]
        for target in targets:
            if target.is_dir():
                continue
            try:
                target = target.resolve()
                target.relative_to(resolved_root)
            except ValueError:
                continue
            total += 1
            if count >= _DEFAULT_SCAN_CAP:
                continue
            if not is_scannable_file(target, resolved_root):
                continue
            try:
                chunks.append(_read_contained_text(resolved_root, target))
            except OSError:
                # Incomplete, not clean: the caller reports UNOBSERVED.
                unreadable += 1
                continue
            count += 1
    if coverage is not None:
        coverage.update(scanned=count, total=total, unreadable=unreadable)
    return "\n".join(chunks), count


def scan_text(text: str, *, path: str | None = None) -> list[Finding]:
    """Scan *text* for early-warning patterns.

    When *path* is provided it is attached to each finding. Line numbers are
    always set for pattern matches (1-based). Empty input yields a single
    info finding without a line.
    """
    findings: list[Finding] = []
    if not text:
        findings.append(
            Finding(
                category="corpus",
                severity="info",
                label="empty_input",
                detail="No file content or git diff available to scan",
                path=path,
                line=None,
            )
        )
        return findings

    for label, pattern in SECRET_PATTERNS:
        match = pattern.search(text)
        if match and not (
            label == "generic_api_key_assignment" and _is_obvious_placeholder(match.group("value"))
        ):
            findings.append(
                Finding(
                    category="secret",
                    severity="high",
                    label=label,
                    detail="Possible credential or secret material matched",
                    path=path,
                    line=_line_at(text, match.start()),
                )
            )

    for label, pattern in DANGEROUS_COMMAND_PATTERNS:
        worst: tuple[str, str, int] | None = None  # (level, reason, offset) of the first worst hit
        quotes = _LineQuotes(text)
        for match in pattern.finditer(text):
            level, reason = _classify_dangerous(label, match, quotes)
            if level is None:
                continue
            if worst is None or (level == LEVEL_BLOCK and worst[0] != LEVEL_BLOCK):
                worst = (level, reason, match.start())
        floor_offset = _legacy_floor_hit(label, text)
        # Also when a later match blocks by itself: the finding names the first blocked line.
        if floor_offset is not None and (
            worst is None or worst[0] != LEVEL_BLOCK or floor_offset < worst[2]
        ):
            worst = (LEVEL_BLOCK, _LEGACY_FLOOR_REASON, floor_offset)
        if worst is not None:
            level, reason, offset = worst
            heading = "ALWAYS BLOCK" if level == LEVEL_BLOCK else "WARN"
            findings.append(
                Finding(
                    category="dangerous_command",
                    severity=_LEVEL_SEVERITY[level],
                    label=label,
                    detail=f"{heading}: destructive command pattern matched ({reason})",
                    path=path,
                    line=_line_at(text, offset),
                )
            )

    for label, pattern in PRODUCTION_IMPACT_PATTERNS:
        match = pattern.search(text)
        if match:
            findings.append(
                Finding(
                    category="production_impact",
                    severity="medium",
                    label=label,
                    detail="Production/schema/deploy impact pattern matched",
                    path=path,
                    line=_line_at(text, match.start()),
                )
            )

    return findings


def assess_rollback_signal(text: str, *, path: str | None = None) -> Finding:
    """Return a finding that describes whether rollback wording is present."""
    if not text:
        return Finding(
            category="rollback",
            severity="info",
            label="rollback_hint_not_applicable",
            detail="No scan corpus observed; rollback wording is not applicable",
            path=path,
            line=None,
        )
    if any(p.search(text) for p in ROLLBACK_HINT_PATTERNS):
        return Finding(
            category="rollback",
            severity="info",
            label="rollback_hint_present",
            detail="Migration/rollback wording found (not proof of safe rollback)",
            path=path,
            line=None,
        )
    return Finding(
        category="rollback",
        severity="low",
        label="rollback_hint_missing",
        detail="No explicit rollback/migration hint found in scan corpus",
        path=path,
        line=None,
    )


def risk_score(findings: Iterable[Finding]) -> int:
    """Calculate the capped early-warning risk score for scan findings."""
    score = 0
    for finding in findings:
        if finding.severity == "high":
            score += 40
        elif finding.severity == "medium":
            score += 15
        elif finding.severity == "low":
            score += 5
    return min(score, 100)


def summarize_checks(findings: list[Finding], strict: bool = False) -> list[tuple[str, str, str]]:
    """Return display rows: (name, status_icon, color).

    *strict* is retained for call-site compatibility; empty production impact
    is always shown as OK so non-strict mode no longer invents a caution icon.
    """
    del strict  # display contract is mode-independent for empty rows
    secrets = [f for f in findings if f.category == "secret"]
    dangerous = [f for f in findings if f.category == "dangerous_command"]
    production = [f for f in findings if f.category == "production_impact"]
    rollback = [f for f in findings if f.category == "rollback"]
    external = [f for f in findings if f.category == "external_scan"]

    def status(items: list[Finding], empty_ok: str = "✅") -> tuple[str, str]:
        """Return the display icon and color for a group of findings."""
        if not items:
            return empty_ok, "green"
        worst = max(items, key=lambda f: {"high": 3, "medium": 2, "low": 1, "info": 0}[f.severity])
        if worst.severity == "high":
            return "❌", "red"
        if worst.severity == "medium":
            return "⚠️", "yellow"
        if worst.severity == "info":
            return empty_ok, "green"
        return "⚠️", "yellow"

    secret_icon, secret_color = status(secrets)
    danger_icon, danger_color = status(dangerous)
    prod_icon, prod_color = status(production, empty_ok="✅")

    rollback_icon, rollback_color = "✅", "green"
    if rollback and rollback[0].label == "rollback_hint_missing" and production:
        rollback_icon, rollback_color = "⚠️", "yellow"

    rows = [
        ("Secrets exposure", secret_icon, secret_color),
        ("Dangerous commands", danger_icon, danger_color),
        ("Production impact", prod_icon, prod_color),
        ("Rollback signal", rollback_icon, rollback_color),
    ]
    if external:
        ext_icon, ext_color = status(external)
        rows.append(("External scan", ext_icon, ext_color))
    return rows


def _run_external_scanner(
    tool: str, cwd: Path, path: str | None = None
) -> tuple[list[Finding], str]:
    """Run gitleaks or trufflehog as an external secret scanner.

    Returns (findings, source_description). On tool-not-found or execution
    failure, returns ([], "error:<detail>").

    Note: trufflehog performs live verification (candidate secrets are sent to
    the issuing service's API to test validity). Verified hits are reported as
    high severity; unverified hits as medium (frequent false positives).
    """
    tool_map = {
        "gitleaks": {
            "binary": "gitleaks",
            # gitleaks 8.x has no `--format` flag; the report is emitted with
            # `--report-format`/`--report-path` (`-` streams the report to stdout).
            "version_args": ["version"],
        },
        "trufflehog": {
            "binary": "trufflehog",
            # trufflehog prints its version on stdout or stderr depending on
            # release; the shared positive-control check below accepts either.
            "version_args": ["--version"],
        },
    }

    config = tool_map.get(tool)
    if not config:
        return [], f"error:unknown scanner '{tool}' (use gitleaks or trufflehog)"

    binary = shutil.which(config["binary"])
    if not binary:
        return [], f"error:{config['binary']} {NOT_INSTALLED} (brew install {config['binary']})"

    source_target = str(path) if path else "."
    if tool == "gitleaks":
        scan_cmd = [
            binary,
            "detect",
            "--source",
            source_target,
            "--no-banner",
            "--report-format",
            "json",
            "--report-path",
            "-",
            "--no-git",
        ]
    else:
        scan_cmd = [binary, "git", f"file://{source_target}", "--json", "--no-update"]

    version_suffix = ""
    version_args = config.get("version_args")
    if version_args:
        version_error: str | None = None
        version_output = ""
        try:
            version_result = subprocess.run(
                [binary, *version_args],
                capture_output=True,
                text=True,
                timeout=10,
                cwd=str(cwd),
            )
        except subprocess.TimeoutExpired:
            version_error = f"{tool} version check timed out (>10s)"
        except OSError as e:
            version_error = f"{tool} version check failed to execute: {e}"
        else:
            version_output = version_result.stdout.strip() or version_result.stderr.strip()
            if version_result.returncode != 0 or not version_output:
                version_error = (
                    f"{tool} did not answer 'version' (exit {version_result.returncode}, no output)"
                )
            elif not re.search(r"\d+\.\d+", version_output):
                # A binary can exit 0 with *some* output (a usage banner, an
                # "unknown flag" message) without actually reporting a version.
                # Require something that looks like a version number (digits
                # and dots) so that case is still caught as a failed control.
                version_error = (
                    f"{tool} version check produced no version-looking output: {version_output!r}"
                )

        if version_error is not None:
            return [
                Finding(
                    category="external_scan",
                    severity="high",
                    label=f"{tool}_failed",
                    detail=(
                        f"{tool} positive control failed: {version_error} — "
                        "binary present but not usable, scan not attempted"
                    ),
                    path=None,
                    line=None,
                )
            ], f"error:{version_error}"
        version_suffix = f" ({version_output})"

    try:
        result = subprocess.run(
            scan_cmd,
            capture_output=True,
            text=True,
            timeout=120,
            cwd=str(cwd),
        )
    except subprocess.TimeoutExpired:
        return [], f"error:{tool} scan timed out (>120s)"
    except OSError as e:
        return [], f"error:{tool} execution failed: {e}"

    findings: list[Finding] = []
    source = f"{tool}:scan{version_suffix}"
    raw = result.stdout.strip()

    if not raw:
        # No output is only "clean" when the process actually succeeded. A scanner that
        # crashed, was killed, or refused to start also prints nothing — reporting that
        # as clean is the exact failure-to-observe-as-healthy trap this tool exists to
        # catch. Severity must be high: --strict only blocks on high.
        if result.returncode != 0:
            findings.append(
                Finding(
                    category="external_scan",
                    severity="high",
                    label=f"{tool}_failed",
                    detail=(
                        f"{tool} exited {result.returncode} with no output — "
                        "scan did not run; this is not a clean result"
                    ),
                    path=None,
                    line=None,
                )
            )
            return findings, f"error:{tool} exited {result.returncode} without output"
        findings.append(
            Finding(
                category="external_scan",
                severity="info",
                label=f"{tool}_clean",
                detail=f"{tool} found no secrets",
                path=None,
                line=None,
            )
        )
        return findings, source

    try:
        if raw.startswith("["):
            items = parse_json(raw)
        else:
            items = [parse_json(line) for line in raw.split("\n") if line.strip()]
    except json.JSONDecodeError:
        # Unparseable output means we do not know what the scanner saw. That is an
        # unobserved scan, not an informational note. Only the byte count is reported —
        # the payload itself may contain the very secrets we are scanning for.
        findings.append(
            Finding(
                category="external_scan",
                severity="high",
                label=f"{tool}_unparseable",
                detail=(
                    f"{tool} produced non-JSON output ({len(raw)} bytes, "
                    f"exit {result.returncode}) — results could not be read"
                ),
                path=None,
                line=None,
            )
        )
        return findings, f"error:{tool} output could not be parsed"

    for item in items:
        desc = (
            item.get("Description")
            or item.get("DetectorName")
            or item.get("Reason", "secret detected")
        )
        file_path = item.get("File") or item.get("SourceMetadata", {}).get("data", {}).get(
            "filesystem", {}
        ).get("file", "")
        line_num = item.get("StartLine") or item.get("SourceMetadata", {}).get("data", {}).get(
            "filesystem", {}
        ).get("line")
        # trufflehog live-verifies candidates; unverified hits are common false
        # positives, so only verified ones carry high severity.
        severity = "high"
        if tool == "trufflehog" and not item.get("Verified", False):
            severity = "medium"
        findings.append(
            Finding(
                category="external_scan",
                severity=severity,
                label=f"{tool}_finding",
                detail=f"{tool}: {desc}",
                path=file_path if file_path else None,
                line=line_num if isinstance(line_num, int) else None,
            )
        )

    return findings, source


def _apply_safety_exceptions(
    findings: list[Finding], root: Path, config: ScanExceptionsConfig
) -> tuple[list[Finding], int]:
    """Suppress only findings covered by an audited path-and-rule exception."""
    kept: list[Finding] = []
    suppressed = 0
    for finding in findings:
        rule = f"{finding.category}/{finding.label}"
        if safety_exception_reason(finding.path, rule, root, config) is not None:
            suppressed += 1
        else:
            kept.append(finding)
    return kept, suppressed


def _scan_directory(
    target: Path, root: Path, config: ScanExceptionsConfig, max_files: int = 40
) -> tuple[list[Finding], str, str, int, int, int, int, int]:
    """Per-file scan for directories (path attached).

    Caps at *max_files* files; ``max_files <= 0`` means unlimited.

    Also reports how many corpus files exist under *target*, including skipped
    binaries and unreadable files, not just how many were read — "unobserved is never green" means a partial
    scan must say so, not just state the cap that produced it. Counting the
    full list costs a directory walk plus the binary sniff already required
    by ``is_scannable_file``; it never reads a file's full body.

    A file over the bounded read size is counted as unreadable and the scan
    continues, as the git status path does: one large file (a skill registry,
    a lockfile) must not hide findings in every file sorted after it. The last
    tuple element is that unreadable count; any non-zero value keeps coverage
    ``UNOBSERVED``. Every other read error still aborts the scan, because a
    path swapped mid-scan is not a size question.
    """
    unlisted: list[str] = []
    walked: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(
        target, onerror=lambda exc: unlisted.append(str(exc.filename))
    ):
        walked.extend(Path(dirpath, name) for name in dirnames + filenames)
    corpus_paths = [
        p
        for p in sorted(walked)
        if p.is_file()
        and not any(part.startswith(".git") or part in _SKIPPED_DIR_NAMES for part in p.parts)
    ]
    scannable_paths = [p for p in corpus_paths if is_scannable_file(p, target)]
    # `total_scannable` is a legacy/public result key whose existing semantics are
    # the selected corpus size, including files the built-in text scanner cannot
    # read (for example PNG/ICO). Keep that contract stable and expose the actual
    # text-eligible count separately so the CLI can distinguish a file-cap gap
    # from a non-text/binary gap.
    total_scannable = len(corpus_paths)
    text_scannable_files = len(scannable_paths)
    scan_targets = scannable_paths if max_files <= 0 else scannable_paths[:max_files]
    if unlisted:
        # Files under an unlistable directory were never counted: report the
        # whole directory scan as unobserved rather than a clean subset.
        return (
            [],
            "",
            f"error:read:{unlisted[0]}",
            0,
            0,
            total_scannable,
            text_scannable_files,
            0,
        )

    findings: list[Finding] = []
    chunks: list[str] = []
    count = 0
    suppressed_count = 0
    oversize: list[Path] = []
    for file_path in scan_targets:
        try:
            text = _read_contained_text(target, file_path)
        except OSError as exc:
            if exc.errno == errno.EFBIG:
                oversize.append(file_path)
                continue
            return (
                findings,
                "\n".join(chunks),
                f"error:read:{file_path}",
                suppressed_count,
                count,
                total_scannable,
                text_scannable_files,
                len(oversize),
            )
        scanned, suppressed = _apply_safety_exceptions(
            scan_text(text, path=str(file_path)), root, config
        )
        findings.extend(scanned)
        suppressed_count += suppressed
        chunks.append(text)
        count += 1
    corpus = "\n".join(chunks)
    findings.append(assess_rollback_signal(corpus))
    source = f"dir:{target} ({count} files)"
    if oversize:
        # Keep the `error:read:` prefix callers already key on; the suffix says
        # the remaining files were still scanned.
        source = (
            f"error:read:{oversize[0]} ({len(oversize)} over the scan size cap; "
            f"scan continued: {count} files in dir:{target})"
        )
    return (
        findings,
        corpus,
        source,
        suppressed_count,
        count,
        total_scannable,
        text_scannable_files,
        len(oversize),
    )


def _risk_level_action(score: int) -> tuple[str, str]:
    """Map a risk score to its (level, action) verdict — single source of truth."""
    if score >= 31:
        return "high", "Review required — do not proceed without human approval"
    if score >= 11:
        return "caution", "Caution — explicit human review before any proceed decision"
    return "low", "Low early-warning risk — final approval remains human"


#: Valid values for the ``scope`` payload field — named at the point where the
#: corpus is chosen, never inferred later from the free-text ``source`` string.
SCAN_SCOPES = frozenset({"diff", "status", "file", "directory", "external", "none"})


def _classify_coverage(
    scanned_files: int | None, total_scannable: int | None, *, errored: bool
) -> str:
    """Return ``FULL`` / ``PARTIAL`` / ``UNOBSERVED`` for a non-external scope.

    ``errored`` covers a missing, unreadable, or otherwise failed corpus.
    ``FULL`` requires both counts known, equal, and greater than zero — an
    empty corpus (0/0) is not proof of complete coverage, it is nothing
    observed at all.
    """
    if errored or scanned_files is None or total_scannable is None:
        return "UNOBSERVED"
    if total_scannable > 0 and scanned_files == total_scannable:
        return "FULL"
    if scanned_files < total_scannable:
        return "PARTIAL"
    return "UNOBSERVED"


def _result_payload(
    source: str,
    findings: list[Finding],
    strict: bool,
    exceptions_applied: int = 0,
    scanned_files: int | None = None,
    total_scannable: int | None = None,
    text_scannable_files: int | None = None,
    *,
    scope: str,
    unreadable_files: int = 0,
) -> dict:
    """Assemble the scan result dict from findings — single source of truth.

    Counts describe observed files versus the selected corpus, including skipped
    binaries and unreadable files in the total. External scanners and unavailable
    corpora leave coverage unknown because no file inventory is reported.

    ``scope`` names which corpus this scan looked at (see ``SCAN_SCOPES``); the
    caller sets it explicitly at the point the corpus was chosen, so readers
    never have to infer it from parsing ``source``. ``coverage`` is derived
    from ``scope`` plus the observed/total counts (or, for ``external``,
    from whether the scanner ran).
    """
    score = risk_score(findings)
    level, action = _risk_level_action(score)
    errored = source.startswith(("error:", "missing:")) or unreadable_files > 0
    if scope == "external":
        coverage = "UNOBSERVED" if source.startswith("error:") else "FULL"
    else:
        coverage = _classify_coverage(scanned_files, total_scannable, errored=errored)
    if coverage == "UNOBSERVED" and level == "low":
        # A low score over content that was not (fully) observed is not a low
        # risk verdict. Findings can still raise the level (a lower bound), but
        # the absence of findings cannot lower it. Exit codes are unchanged.
        level = "unobserved"
        action = (
            "Not observed: no risk verdict without scan coverage — final approval remains human"
        )
    return {
        "source": source,
        "scope": scope,
        "coverage": coverage,
        "findings": findings,
        "rows": summarize_checks(findings, strict=strict),
        "risk_score": score,
        "level": level,
        "action": action,
        "exceptions_applied": exceptions_applied,
        "scanned_files": scanned_files,
        "total_scannable": total_scannable,
        "text_scannable_files": text_scannable_files,
    }


def _run_merged_external_scan(root: Path, path: str | None, strict: bool) -> dict:
    """Run gitleaks + trufflehog and merge results.

    A scanner that fails to run is surfaced as a medium `*_unavailable` finding
    (failure to observe is never reported as healthy). If neither scanner runs,
    the source is an ``error:`` value so callers treat it as a failed scan.
    """
    merged: list[Finding] = []
    sources: list[str] = []
    errors: list[str] = []
    for tool in ("gitleaks", "trufflehog"):
        tool_findings, tool_source = _run_external_scanner(tool, root, path)
        if tool_source.startswith("error:"):
            errors.append(tool_source)
            # A tool that is simply absent is a known gap, not a broken observation —
            # medium keeps --scan all usable for people who installed only one scanner.
            # A tool that *is* installed and still failed means we ran a scan and cannot
            # trust the outcome, so it must be high or --strict (high-only) sails past it.
            absent = NOT_INSTALLED in tool_source
            merged.append(
                Finding(
                    category="external_scan",
                    severity="medium" if absent else "high",
                    label=f"{tool}_unavailable" if absent else f"{tool}_failed",
                    detail=f"{tool} did not run — {tool_source.removeprefix('error:')}",
                    path=None,
                    line=None,
                )
            )
        else:
            merged.extend(tool_findings)
            sources.append(tool_source)
    if not sources:
        return _result_payload(
            "error:external scanners unavailable (" + "; ".join(errors) + ")",
            merged,
            strict,
            scope="external",
        )
    label = "+".join(sources) + f" ({len(merged)} findings)"
    if errors:
        label += " [partial: " + "; ".join(errors) + "]"
    return _result_payload(label, merged, strict, scope="external")


def run_safety_scan(
    path: str | None = None,
    strict: bool = False,
    cwd: Path | None = None,
    max_files: int = 40,
    scan_tool: str | None = None,
) -> dict:
    """Scan a target and return findings, display rows, and risk metadata.

    ``scan_tool`` may be ``gitleaks``, ``trufflehog``, or ``all`` (runs both
    and merges findings). ``max_files <= 0`` disables the directory scan cap.
    """
    root = (cwd or Path.cwd()).resolve()
    findings: list[Finding]
    source: str

    # External scanner integration (gitleaks/trufflehog)
    if scan_tool == "all":
        return _run_merged_external_scan(root, path, strict)
    if scan_tool:
        ext_findings, ext_source = _run_external_scanner(scan_tool, root, path)
        return _result_payload(ext_source, ext_findings, strict, scope="external")

    try:
        exceptions = load_scan_exceptions(root)
    except ScanExceptionsConfigError as exc:
        return _result_payload(f"error:scan-exceptions:{exc}", [], strict, scope="none")

    exceptions_applied = 0
    unreadable_files = 0
    scanned_files: int | None = None
    total_scannable: int | None = None
    text_scannable_files: int | None = None
    scope: str

    if path:
        target = Path(path)
        if not target.is_absolute():
            target = (root / target).resolve()
        if target.is_file():
            scope = "file"
            scanned_files, total_scannable = 0, 1
            try:
                if target.suffix.lower() in _BINARY_SUFFIXES or _looks_binary(target):
                    return _result_payload(
                        f"file:{target}",
                        [],
                        strict,
                        scanned_files=0,
                        total_scannable=1,
                        text_scannable_files=0,
                        scope="file",
                    )
                text = _read_text_file(target)
                text_scannable_files = 1
            except OSError:
                findings = []
                source = f"error:read:{target}"
            else:
                scanned_files = 1
                findings, exceptions_applied = _apply_safety_exceptions(
                    scan_text(text, path=str(target)), root, exceptions
                )
                findings.append(assess_rollback_signal(text, path=str(target)))
                source = f"file:{target}"
        elif target.is_dir():
            scope = "directory"
            (
                findings,
                _corpus,
                source,
                exceptions_applied,
                scanned_files,
                total_scannable,
                text_scannable_files,
                unreadable_files,
            ) = _scan_directory(target, root, exceptions, max_files=max_files)
        else:
            scope = "none"
            findings = []
            source = f"missing:{target}"
    else:
        coverage: dict[str, int] = {}
        corpus, source = collect_scan_corpus(path=None, cwd=root, coverage=coverage)
        scanned_files = coverage.get("scanned")
        total_scannable = coverage.get("total")
        unreadable_files = coverage.get("unreadable", 0)
        if source.startswith("git diff"):
            scope = "diff"
        elif source.startswith("git status"):
            scope = "status"
        else:
            scope = "none"
        findings = scan_text(corpus)
        findings.append(assess_rollback_signal(corpus))

    result = _result_payload(
        source,
        findings,
        strict,
        exceptions_applied,
        scanned_files=scanned_files,
        total_scannable=total_scannable,
        text_scannable_files=text_scannable_files,
        scope=scope,
        unreadable_files=unreadable_files,
    )
    # A repository-authored exceptions file applies only once an operator
    # approved its digest; say so instead of letting withheld entries vanish.
    result["exceptions_status"] = exceptions.status
    result["exceptions_withheld"] = exceptions.withheld
    return result
