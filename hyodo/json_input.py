"""One way to parse outside JSON, and one way to append a JSON Lines row.

``json.loads`` does not only raise ``JSONDecodeError``: an integer above the digit
limit is a plain ``ValueError`` and deep nesting is a ``RecursionError``. A reader
that handles only the first stops with a traceback instead of reporting
``UNOBSERVED``.
"""

from __future__ import annotations

import json
import stat
from pathlib import Path
from typing import Any


def parse_json(data: str | bytes) -> Any:
    """Parse *data*, raising only ``json.JSONDecodeError`` when it is unusable.

    An unpaired surrogate (JSON ``"\\ud800"``) is refused too: it parses, but no
    digest or file can encode it, so it would fail at a later step.
    """
    try:
        # json.loads decodes bytes with "surrogatepass", so decode strictly first.
        text = data if isinstance(data, str) else data.decode(json.detect_encoding(data))
        # Standard input may carry undecodable bytes as raw surrogates.
        text.encode("utf-8")
        value = json.loads(text)
        if "\\u" in text:
            json.dumps(value, ensure_ascii=False).encode("utf-8")
    except json.JSONDecodeError:
        raise
    except RecursionError as exc:
        raise json.JSONDecodeError("nesting is too deep", "", 0) from exc
    except UnicodeError as exc:
        raise json.JSONDecodeError("text is not valid Unicode", "", 0) from exc
    except ValueError as exc:
        raise json.JSONDecodeError("a number is too long", "", 0) from exc
    return value


class UnreadableConfigError(OSError):
    """An existing file cannot be read, so it must not be treated as missing."""


def read_existing_text(path: Path) -> str | None:
    """Return the text of *path*, or ``None`` only when there is no such file.

    A caller that plans to replace the file must be able to tell "missing" from
    "unreadable": the second one raises :class:`UnreadableConfigError`.
    """
    try:
        if not stat.S_ISREG(path.stat().st_mode):  # reading a pipe would block forever
            raise UnreadableConfigError(f"{path} exists but is not a regular file")
        return path.read_text(encoding="utf-8")
    except UnreadableConfigError:
        raise
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError) as exc:
        raise UnreadableConfigError(f"{path} exists but cannot be read ({exc})") from exc


def require_type(path: Path, section: dict[str, Any] | None, key: str, kind: type) -> Any:
    """Return ``section[key]`` or ``None``; refuse a value that a merge would discard."""
    value = section.get(key) if section else None
    if value is not None and not isinstance(value, kind):
        raise UnreadableConfigError(f"{path} has an unexpected value for {key!r}")
    return value


def read_existing_object(path: Path) -> dict[str, Any] | None:
    """Like :func:`read_existing_text`, for a file that must hold a JSON object."""
    text = read_existing_text(path)
    if text is None:
        return None
    try:
        data = parse_json(text)
    except json.JSONDecodeError as exc:
        raise UnreadableConfigError(f"{path} exists but is not valid JSON ({exc.msg})") from exc
    if not isinstance(data, dict):
        raise UnreadableConfigError(f"{path} exists but is not a JSON object")
    return data


def row_separator(existing: bytes) -> str:
    """Return the newline that a ledger ending in *existing* still needs.

    A last row without its newline would otherwise be joined with the next row,
    which damages both.
    """
    return "\n" if existing and not existing.endswith(b"\n") else ""


def append_json_row(path: Path, row: str) -> None:
    """Append one serialized row to a JSON Lines file. Raises ``OSError``.

    Only the write must succeed. If the last row cannot be read, as in a ledger that
    this user may only write, the row starts on a new line: readers skip empty lines.
    """
    separator = ""
    try:
        info = path.stat()
        if stat.S_ISREG(info.st_mode) and info.st_size:
            with path.open("rb") as existing:
                existing.seek(-1, 2)
                separator = row_separator(existing.read(1))
    except FileNotFoundError:
        pass
    except OSError:
        separator = "\n"
    with path.open("ab") as handle:
        handle.write((separator + row + "\n").encode("utf-8"))
