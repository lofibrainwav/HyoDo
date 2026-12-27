"""One way to parse outside JSON, and one way to append a JSON Lines row.

``json.loads`` does not only raise ``JSONDecodeError``: an integer above the digit
limit is a plain ``ValueError`` and deep nesting is a ``RecursionError``. A reader
that handles only the first stops with a traceback instead of reporting
``UNOBSERVED``.

``json.loads`` also accepts ``NaN`` and ``Infinity``, which JSON does not have, and turns
a number that is too big for a float, which JSON allows, into ``Infinity``. The value would
be lost, or another reader would stop at it, so both are refused here.
"""

from __future__ import annotations

import json
import math
import stat
from pathlib import Path
from typing import Any


class NumberTooBigError(json.JSONDecodeError):
    """The text is JSON, but one of its numbers does not fit in a float."""


def refusal_code(error: ValueError) -> str:
    """Return the reason code to report for an *error* that ``parse_json`` raised."""
    return "number_too_big" if isinstance(error, NumberTooBigError) else "invalid_json"


def _no_constant(name: str) -> Any:
    raise json.JSONDecodeError(f"{name} is not a JSON value", "", 0)


def _finite(text: str) -> float:
    number = float(text)
    if math.isinf(number):
        raise NumberTooBigError("a number is too big for a float", "", 0)
    return number


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise json.JSONDecodeError("an object has the same key twice", "", 0)
    return result


def parse_json(data: str | bytes, *, unique_keys: bool = False) -> Any:
    """Parse *data*, raising only ``json.JSONDecodeError`` when it is unusable.

    An unpaired surrogate (JSON ``"\\ud800"``) is refused too: it parses, but no
    digest or file can encode it, so it would fail at a later step. *unique_keys* also
    refuses an object with the same key twice, for a file that will be written again.
    """
    try:
        # json.loads decodes bytes with "surrogatepass", so decode strictly first.
        text = data if isinstance(data, str) else data.decode(json.detect_encoding(data))
        # Standard input may carry undecodable bytes as raw surrogates.
        text.encode("utf-8")
        value = json.loads(
            text,
            parse_constant=_no_constant,
            parse_float=_finite,
            object_pairs_hook=_unique if unique_keys else None,
        )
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


def read_existing_text(path: Path, *, keep_line_ends: bool = False) -> str | None:
    """Return the text of *path*, or ``None`` only when there is no such file.

    A caller that plans to replace the file must be able to tell "missing" from
    "unreadable": the second one raises :class:`UnreadableConfigError`.
    """
    try:
        if not stat.S_ISREG(path.stat().st_mode):  # reading a pipe would block forever
            raise UnreadableConfigError(f"{path} exists but is not a regular file")
        with path.open(encoding="utf-8", newline="" if keep_line_ends else None) as file:
            return file.read()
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
        data = parse_json(text, unique_keys=True)
    except json.JSONDecodeError as exc:
        raise UnreadableConfigError(
            f"{path} exists but cannot be read as JSON ({exc.msg})"
        ) from exc
    if not isinstance(data, dict):
        raise UnreadableConfigError(f"{path} exists but is not a JSON object")
    return data


def dump_object(path: Path, value: dict[str, Any]) -> str:
    """Return *value* as the new text of *path*, after reading that text back."""
    problem = f"{path} cannot be written as the same JSON"
    try:
        text = json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n"
        same = parse_json(text, unique_keys=True) == value
    except (TypeError, ValueError, RecursionError) as exc:
        raise UnreadableConfigError(f"{problem} ({exc})") from exc
    if not same:
        raise UnreadableConfigError(problem)
    return text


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
