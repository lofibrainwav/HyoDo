"""``hyodo instrument``: print the six gauges, all wired, blank without evidence.

Read-only. Reads the operator's ``posture.yaml`` (``--posture``, else
``<root>/posture.yaml`` if present, else labelled builtin defaults) and
claim receipts (``--receipts`` JSONL, else existing
``<root>/.hyodo/history.jsonl`` gate receipts adapted by
:func:`hyodo.jin.records_from_history_rows`) and event records
(``--events`` JSONL: gate/policy/step/check-in dicts for Seon/Hyo plus
spec-conformance/human-verdict/friction/continuity dicts for
Mi/In/Yeong; one file feeds all five event gauges). Runs no gates and
writes nothing: a missing source reads UNOBSERVED, never zero.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any

import typer

from hyodo.instrument import instrument_payload, read_instrument, render_instrument
from hyodo.jin import ClaimRecord, record_from_mapping, records_from_history_rows
from hyodo.json_input import parse_json
from hyodo.posture import Posture, PostureError, default_posture, load_posture

app = typer.Typer(
    name="instrument",
    help="Six evidence gauges (Jin-seon-mi-in-hyo-yeong), read side by side, never summed.",
    add_completion=False,
    invoke_without_command=True,
)


def _load_posture(root: Path, posture_path: Path | None) -> Posture:
    candidate = posture_path if posture_path is not None else root / "posture.yaml"
    if posture_path is None and not candidate.is_file():
        return default_posture()
    try:
        return load_posture(candidate)
    except PostureError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=2) from exc


def _jsonl_rows(path: Path) -> list[dict[str, Any]]:
    try:
        lines = path.read_text(encoding="utf-8").split("\n")
    except (OSError, UnicodeError) as exc:
        typer.echo(f"Could not read receipts {path}: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    rows: list[dict[str, Any]] = []
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            row = parse_json(line)
        except json.JSONDecodeError as exc:
            typer.echo(f"{path}:{number} is not valid JSON: {exc}", err=True)
            raise typer.Exit(code=2) from exc
        if not isinstance(row, dict):
            typer.echo(f"{path}:{number} must be a JSON object", err=True)
            raise typer.Exit(code=2)
        rows.append(row)
    return rows


def _load_records(root: Path, receipts_path: Path | None) -> tuple[ClaimRecord, ...]:
    if receipts_path is not None:
        try:
            return tuple(record_from_mapping(row) for row in _jsonl_rows(receipts_path))
        except ValueError as exc:
            typer.echo(f"Invalid claim receipt in {receipts_path}: {exc}", err=True)
            raise typer.Exit(code=2) from exc
    history = root / ".hyodo" / "history.jsonl"
    if history.is_file():
        return records_from_history_rows(_jsonl_rows(history))
    return ()


@app.callback()
def instrument(
    root: Annotated[
        Path,
        typer.Option("--root", help="Workspace root holding posture.yaml / .hyodo/."),
    ] = Path("."),
    posture: Annotated[
        Path | None,
        typer.Option("--posture", help="Operator posture.yaml (declared norm)."),
    ] = None,
    receipts: Annotated[
        Path | None,
        typer.Option("--receipts", help="Claim-receipt JSONL for the Jin gauge."),
    ] = None,
    events: Annotated[
        Path | None,
        typer.Option("--events", help="Event JSONL for the Seon/Hyo/Mi/In/Yeong gauges."),
    ] = None,
    json_output: Annotated[
        bool, typer.Option("--json", help="Emit the machine-readable panel as JSON.")
    ] = False,
) -> None:
    """Print six gauges; axes without evidence read UNOBSERVED."""
    declared = _load_posture(root, posture)
    records = _load_records(root, receipts)
    try:
        event_rows = _jsonl_rows(events) if events is not None else []
        readings = read_instrument(
            declared,
            records,
            seon_hyo_records=event_rows,
            mi_in_yeong_records=event_rows,
        )
    except PostureError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=2) from exc
    if json_output:
        typer.echo(json.dumps(instrument_payload(readings), ensure_ascii=False, indent=2))
    else:
        typer.echo(render_instrument(readings))


__all__ = ["app"]
