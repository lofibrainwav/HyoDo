"""One way to parse outside JSON, and one way to append a JSON Lines row.

``json.loads`` does not only raise ``JSONDecodeError``: an integer above the digit
limit is a plain ``ValueError`` and deep nesting is a ``RecursionError``. A reader
that handles only the first stops with a traceback instead of reporting
``UNOBSERVED``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def parse_json(data: str | bytes) -> Any:
    """Parse *data*, raising only ``json.JSONDecodeError`` when it is unusable.

    An unpaired surrogate (JSON ``"\\ud800"``) is refused too: it parses, but no
    digest or file can encode it, so it would fail at a later step.
    """
    try:
        value = json.loads(data)
        if ("\\u" if isinstance(data, str) else b"\\u") in data:  # type: ignore[operator]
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


def row_separator(existing: bytes) -> str:
    """Return the newline that a ledger ending in *existing* still needs.

    A last row without its newline would otherwise be joined with the next row,
    which damages both.
    """
    return "\n" if existing and not existing.endswith(b"\n") else ""


def append_json_row(path: Path, row: str) -> None:
    """Append one serialized row to a JSON Lines file. Raises ``OSError``."""
    with path.open("a+b") as handle:
        size = handle.seek(0, 2)
        handle.seek(max(size - 1, 0))
        handle.write((row_separator(handle.read(1)) + row + "\n").encode("utf-8"))
