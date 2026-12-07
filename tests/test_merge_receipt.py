"""Merge receipts and the parallel / batch-check / serial planner."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
import typer.testing

from hyodo.cli.main import app
from hyodo.events import validate_event
from hyodo.merge_receipt import (
    MERGE_RECEIPT_SCHEMA_VERSION,
    MERGE_RECEIPTS_RELATIVE_PATH,
    append_merge_receipt,
    latest_single_receipts,
    normalize_path,
    paths_digest,
    plan_merge,
    read_merge_receipts,
    receipt_passed,
    shared_paths,
    validate_merge_receipt,
)

_runner = typer.testing.CliRunner()

MAIN = "a" * 40
MAIN2 = "b" * 40


def _sha(n: int) -> str:
    return f"{n:040x}"


def _check(name: str = "ci", run_id: int = 100, conclusion: str = "success") -> dict[str, Any]:
    return {"name": name, "run_id": run_id, "conclusion": conclusion}


def _single(**over: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "schema": MERGE_RECEIPT_SCHEMA_VERSION,
        "receipt_kind": "single",
        "repo": "lofibrainwav/bb",
        "request": 1331,
        "head_sha": _sha(1331),
        "base_sha": MAIN,
        "lane": "code",
        "paths": ["src/a.py", "docs/a.md"],
        "checks": [_check("ci", 101), _check("shellcheck", 102)],
        "ts": "2026-12-07T19:30:00Z",
        "actor": "agent",
        "actor_id": "keeper",
    }
    row.update(over)
    return row


def _batch(**over: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "schema": MERGE_RECEIPT_SCHEMA_VERSION,
        "receipt_kind": "batch",
        "members": [
            {"request": 2, "head_sha": _sha(2), "paths": ["b.py"]},
            {"request": 1, "head_sha": _sha(1), "paths": ["a.py"]},
        ],
        "combined_sha": _sha(99),
        "base_sha": MAIN,
        "lane": "code",
        "checks": [_check("ci", 201)],
        "ts": "2026-12-07T19:31:00+00:00",
        "actor": "agent",
    }
    row.update(over)
    return row


def _cand(n: int, paths: list[str], lane: str = "notes", base: str | None = MAIN) -> dict[str, Any]:
    row: dict[str, Any] = {"request": n, "head_sha": _sha(n), "lane": lane, "paths": paths}
    if base is not None:
        row["base_sha"] = base
    return row


# --------------------------------------------------------------------------- #
# Receipt shape
# --------------------------------------------------------------------------- #


def test_single_receipt_carries_every_requested_field() -> None:
    ok, reasons, norm = validate_merge_receipt(_single())
    assert ok, reasons
    assert norm is not None
    assert norm["request"] == 1331
    assert norm["head_sha"] == _sha(1331)
    assert norm["base_sha"] == MAIN
    assert norm["lane"] == "code"
    assert norm["paths"] == ["docs/a.md", "src/a.py"]
    assert norm["paths_digest"] == paths_digest(["src/a.py", "docs/a.md"])
    assert [c["name"] for c in norm["checks"]] == ["ci", "shellcheck"]
    assert norm["checks"][0] == {"name": "ci", "run_id": 101, "conclusion": "success"}
    assert norm["ts"] == "2026-12-07T19:30:00Z"
    assert norm["actor"] == "agent"
    assert norm["actor_id"] == "keeper"
    assert norm["receipt_id"].startswith("mr-")


def test_batch_receipt_carries_members_and_combined_commit() -> None:
    ok, reasons, norm = validate_merge_receipt(_batch())
    assert ok, reasons
    assert norm is not None
    assert norm["combined_sha"] == _sha(99)
    assert [m["request"] for m in norm["members"]] == [1, 2]
    assert norm["members"][0]["paths_digest"] == paths_digest(["a.py"])


def test_receipt_id_is_content_derived_and_checked() -> None:
    _, _, first = validate_merge_receipt(_single())
    assert first is not None
    ok, _, again = validate_merge_receipt(first)  # normalized form round-trips
    assert ok
    assert again == first
    ok, reasons, _ = validate_merge_receipt({**first, "receipt_id": "mr-" + "0" * 32})
    assert not ok
    assert reasons == ["receipt_id_mismatch"]
    _, _, other = validate_merge_receipt(_single(ts="2026-12-07T20:00:00Z"))
    assert other is not None
    assert other["receipt_id"] != first["receipt_id"]


def test_paths_digest_alone_is_accepted_but_wrong_digest_is_not() -> None:
    digest = paths_digest(["x.md"])
    row = _single(lane="notes")
    del row["paths"]
    ok, reasons, norm = validate_merge_receipt({**row, "paths_digest": digest})
    assert ok, reasons
    assert norm is not None
    assert "paths" not in norm
    ok, reasons, _ = validate_merge_receipt(_single(paths_digest=paths_digest(["other.md"])))
    assert not ok
    assert "digest_mismatch:paths_digest" in reasons


@pytest.mark.parametrize(
    ("override", "reason"),
    [
        ({"schema": "hyodo.merge-receipt/v0"}, "unsupported_schema"),
        ({"receipt_kind": "pair"}, "invalid_field:receipt_kind"),
        ({"head_sha": "abc123"}, "invalid_field:head_sha"),
        ({"head_sha": "A" * 40}, "invalid_field:head_sha"),
        ({"base_sha": None}, "invalid_field:base_sha"),
        ({"request": 0}, "invalid_field:request"),
        ({"request": True}, "invalid_field:request"),
        ({"lane": "docs"}, "invalid_field:lane"),
        ({"ts": "yesterday"}, "invalid_field:ts"),
        ({"ts": "2026-12-07T19:30:00"}, "invalid_field:ts"),  # no timezone
        ({"actor": "bot"}, "invalid_field:actor"),
        ({"actor_id": "has space"}, "invalid_field:actor_id"),
        ({"repo": "not a repo"}, "invalid_field:repo"),
        ({"checks": []}, "invalid_field:checks"),
        ({"checks": [_check(conclusion="green")]}, "invalid_field:checks"),
        ({"checks": [_check(run_id=0)]}, "invalid_field:checks"),
        ({"checks": [_check("ci", 1), _check("ci", 2)]}, "duplicate_check_name:ci"),
        ({"paths": []}, "invalid_field:paths"),
        ({"paths": ["../etc/passwd"]}, "invalid_field:paths"),
        ({"paths": ["/abs/path"]}, "invalid_field:paths"),
        ({"surprise": 1}, "unsupported_field:surprise"),
    ],
)
def test_invalid_single_receipts_are_refused_with_stable_reasons(
    override: dict[str, Any], reason: str
) -> None:
    ok, reasons, norm = validate_merge_receipt(_single(**override))
    assert not ok
    assert norm is None
    assert reason in reasons


@pytest.mark.parametrize(
    "missing", ["request", "head_sha", "base_sha", "lane", "checks", "ts", "actor"]
)
def test_missing_required_fields_are_named(missing: str) -> None:
    row = _single()
    del row[missing]
    ok, reasons, _ = validate_merge_receipt(row)
    assert not ok
    assert f"missing_field:{missing}" in reasons


def test_missing_paths_and_digest_is_refused() -> None:
    row = _single()
    del row["paths"]
    ok, reasons, _ = validate_merge_receipt(row)
    assert not ok
    assert "missing_field:paths" in reasons


@pytest.mark.parametrize(
    ("override", "reason"),
    [
        (
            {"members": [{"request": 1, "head_sha": _sha(1), "paths": ["a"]}]},
            "invalid_field:members",
        ),
        (
            {
                "members": [
                    {"request": 1, "head_sha": _sha(1), "paths": ["a"]},
                    {"request": 1, "head_sha": _sha(2), "paths": ["b"]},
                ]
            },
            "duplicate_member:request",
        ),
        (
            {
                "members": [
                    {"request": 1, "head_sha": _sha(1), "paths": ["a"]},
                    {"request": 2, "head_sha": _sha(1), "paths": ["b"]},
                ]
            },
            "duplicate_member:head_sha",
        ),
        (
            {
                "members": [
                    {"request": 1, "head_sha": _sha(1), "paths": ["a"]},
                    {"request": 2, "head_sha": _sha(2)},
                ]
            },
            "missing_field:members[1].paths",
        ),
        ({"combined_sha": "nope"}, "invalid_field:combined_sha"),
        ({"lane": "notes"}, "invalid_field:lane"),  # notes never get a batch check
        ({"request": 5}, "unsupported_field:request"),
    ],
)
def test_invalid_batch_receipts_are_refused(override: dict[str, Any], reason: str) -> None:
    ok, reasons, _ = validate_merge_receipt(_batch(**override))
    assert not ok
    assert reason in reasons


def test_receipt_passed_needs_every_check_to_succeed() -> None:
    _, _, good = validate_merge_receipt(_single())
    _, _, bad = validate_merge_receipt(
        _single(checks=[_check("ci", 1), _check("lint", 2, "failure")])
    )
    _, _, skipped = validate_merge_receipt(_single(checks=[_check("ci", 1, "skipped")]))
    assert good is not None
    assert bad is not None
    assert skipped is not None
    assert receipt_passed(good) is True
    assert receipt_passed(bad) is False  # a failed-check receipt is a valid record, never a pass
    assert receipt_passed(skipped) is False


def test_old_agent_events_stay_valid_and_unchanged() -> None:
    event = {
        "schema_version": "hyodo.agent-event/v1",
        "event_id": "e1",
        "run_id": "r1",
        "ts": "2026-12-07T19:00:00Z",
        "kind": "decision",
        "step_index": 0,
        "actor": "agent",
    }
    before = deepcopy(event)
    ok, reasons, norm = validate_event(event)
    assert ok, reasons
    assert event == before
    assert norm is not None
    assert "merge_receipt" not in norm


# --------------------------------------------------------------------------- #
# Path handling
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "bad", ["", "/a", "a/", "a//b", "./a", "a/./b", "../a", "a/../b", "a\\b", "a\nb", None, 3]
)
def test_unsafe_paths_are_not_comparable(bad: object) -> None:
    assert normalize_path(bad) is None


def test_shared_paths_detects_exact_case_unicode_and_directory_overlap() -> None:
    cands = [
        {"request": 1, "paths": ["notes/Index.jsonl", "dir/file"]},
        {"request": 2, "paths": ["NOTES/index.jsonl"]},
        {"request": 3, "paths": ["dir/file/inner.txt"]},
        {"request": 4, "paths": ["caf\u00e9.md"]},
        {"request": 5, "paths": ["cafe\u0301.md"]},
        {"request": 6, "paths": ["solo.md"]},
    ]
    found = {tuple(s["requests"]) for s in shared_paths(cands)}
    assert found == {(1, 2), (1, 3), (4, 5)}


# --------------------------------------------------------------------------- #
# Planner rules
# --------------------------------------------------------------------------- #


def test_notes_without_shared_paths_is_parallel_with_no_recheck() -> None:
    plan = plan_merge([_cand(3, ["a.md"]), _cand(1, ["b.jsonl"]), _cand(2, ["c.md"])])
    assert plan["verdict"] == "parallel"
    assert plan["reason"] == "notes_disjoint"
    assert plan["recheck"] is False
    assert plan["requests"] == [1, 2, 3]


def test_notes_with_different_bases_are_still_parallel() -> None:
    plan = plan_merge([_cand(1, ["a.md"], base=MAIN), _cand(2, ["b.md"], base=MAIN2)])
    assert plan["verdict"] == "parallel"


def test_notes_without_base_commit_are_still_parallel() -> None:
    assert plan_merge([_cand(1, ["a.md"], base=None), _cand(2, ["b.md"], base=None)])[
        "verdict"
    ] == ("parallel")


def test_code_without_shared_paths_is_one_batch_check_never_parallel() -> None:
    plan = plan_merge([_cand(n, [f"f{n}.py"], lane="code") for n in (4, 2, 3, 1)])
    assert plan["verdict"] == "batch-check"
    assert plan["reason"] == "code_disjoint"
    assert plan["recheck"] is True
    assert plan["on_failure"] == "split_in_half"
    assert plan["failure_split"] == [[1, 2], [3, 4]]


def test_failure_split_handles_odd_sizes() -> None:
    plan = plan_merge([_cand(n, [f"f{n}.py"], lane="code") for n in (1, 2, 3)])
    assert plan["failure_split"] == [[1, 2], [3]]
    plan = plan_merge([_cand(n, [f"f{n}.py"], lane="code") for n in (1, 2)])
    assert plan["failure_split"] == [[1], [2]]


@pytest.mark.parametrize("lane", ["notes", "code"])
def test_shared_paths_force_serial(lane: str) -> None:
    plan = plan_merge([_cand(1, ["x/a", "x/shared"], lane), _cand(2, ["x/shared"], lane)])
    assert plan["verdict"] == "serial"
    assert plan["reason"] == "shared_paths"
    assert plan["shared_paths"] == [{"path": "x/shared", "requests": [1, 2]}]


def test_code_with_different_bases_is_serial() -> None:
    plan = plan_merge([_cand(1, ["a.py"], "code", MAIN), _cand(2, ["b.py"], "code", MAIN2)])
    assert plan["verdict"] == "serial"
    assert plan["reason"] == "base_differs"


def test_code_must_sit_on_current_main_when_main_is_given() -> None:
    cands = [_cand(1, ["a.py"], "code", MAIN), _cand(2, ["b.py"], "code", MAIN)]
    assert plan_merge(cands, main_sha=MAIN)["verdict"] == "batch-check"
    stale = plan_merge(cands, main_sha=MAIN2)
    assert stale["verdict"] == "serial"
    assert stale["reason"] == "code_not_up_to_date"
    # notes are exempt from the up-to-date rule
    notes = [_cand(1, ["a.md"], "notes", MAIN), _cand(2, ["b.md"], "notes", MAIN)]
    assert plan_merge(notes, main_sha=MAIN2)["verdict"] == "parallel"


def test_code_without_base_commit_is_doubt() -> None:
    plan = plan_merge([_cand(1, ["a.py"], "code", None), _cand(2, ["b.py"], "code", MAIN)])
    assert plan["verdict"] == "serial"
    assert plan["reason"].startswith("invalid_candidate:1")


def test_mixed_lanes_are_serial() -> None:
    plan = plan_merge([_cand(1, ["a.md"], "notes"), _cand(2, ["b.py"], "code")])
    assert plan["verdict"] == "serial"
    assert plan["reason"] == "mixed_lanes"


@pytest.mark.parametrize(
    ("candidates", "reason_prefix"),
    [
        ([], "fewer_than_two_requests"),
        ([_cand(1, ["a.md"])], "fewer_than_two_requests"),
        ([_cand(1, ["a.md"]), _cand(1, ["b.md"])], "duplicate_request"),
        (
            [_cand(1, ["a.md"]), {**_cand(2, ["b.md"]), "head_sha": _sha(1)}],
            "duplicate_head_sha",
        ),
        ([_cand(1, ["a.md"]), _cand(2, [])], "invalid_candidate:2"),
        ([_cand(1, ["a.md"]), {**_cand(2, ["b.md"]), "paths": None}], "invalid_candidate:2"),
        ([_cand(1, ["a.md"]), _cand(2, ["../b.md"])], "invalid_candidate:2"),
        ([_cand(1, ["a.md"]), {**_cand(2, ["b.md"]), "lane": "maybe"}], "invalid_candidate:2"),
        ([_cand(1, ["a.md"]), {**_cand(2, ["b.md"]), "lane": None}], "invalid_candidate:2"),
        ([_cand(1, ["a.md"]), {**_cand(2, ["b.md"]), "head_sha": "zz"}], "invalid_candidate:2"),
        ([_cand(1, ["a.md"]), {**_cand(2, ["b.md"]), "request": "2"}], "invalid_candidate:2"),
        ([_cand(1, ["a.md"]), "not an object"], "invalid_candidate:1"),
        ({"not": "a list"}, "not_a_list"),
    ],
)
def test_any_doubt_is_serial(candidates: Any, reason_prefix: str) -> None:
    plan = plan_merge(candidates)
    assert plan["verdict"] == "serial"
    assert plan["reason"].startswith(reason_prefix)


def test_invalid_main_sha_is_serial() -> None:
    plan = plan_merge([_cand(1, ["a.md"]), _cand(2, ["b.md"])], main_sha="main")
    assert plan["verdict"] == "serial"
    assert plan["reason"] == "invalid_main_sha"


def test_receipts_work_as_planner_input_and_failed_checks_block() -> None:
    r1 = _single(request=1, head_sha=_sha(1), lane="notes", paths=["a.md"])
    r2 = _single(request=2, head_sha=_sha(2), lane="notes", paths=["b.md"])
    assert plan_merge([r1, r2])["verdict"] == "parallel"
    failed = _single(
        request=2,
        head_sha=_sha(2),
        lane="notes",
        paths=["b.md"],
        checks=[_check("ci", 1, "failure")],
    )
    plan = plan_merge([r1, failed])
    assert plan["verdict"] == "serial"
    assert plan["reason"] == "checks_not_passed"


def test_digest_only_receipt_cannot_prove_disjointness() -> None:
    r1 = _single(request=1, head_sha=_sha(1), lane="notes", paths=["a.md"])
    r2 = _single(request=2, head_sha=_sha(2), lane="notes")
    del r2["paths"]
    r2["paths_digest"] = paths_digest(["b.md"])
    plan = plan_merge([r1, r2])
    assert plan["verdict"] == "serial"
    assert plan["reason"].startswith("invalid_candidate:2")


def test_batch_receipt_is_not_a_planner_candidate() -> None:
    plan = plan_merge([_batch(), _single()])
    assert plan["verdict"] == "serial"


def test_planner_does_not_mutate_its_input() -> None:
    cands = [_cand(2, ["b.py"], "code"), _cand(1, ["a.py"], "code")]
    before = deepcopy(cands)
    plan_merge(cands)
    assert cands == before


# --------------------------------------------------------------------------- #
# Ledger
# --------------------------------------------------------------------------- #


def test_append_is_idempotent_and_mode_0600(tmp_path: Path) -> None:
    recorded, receipt_id = append_merge_receipt(tmp_path, _single())
    assert recorded
    assert receipt_id.startswith("mr-")
    assert append_merge_receipt(tmp_path, _single()) == (True, receipt_id)
    path = tmp_path / MERGE_RECEIPTS_RELATIVE_PATH
    assert len(path.read_text().splitlines()) == 1
    assert path.stat().st_mode & 0o777 == 0o600


def test_invalid_receipt_is_refused_and_nothing_is_written(tmp_path: Path) -> None:
    recorded, detail = append_merge_receipt(tmp_path, _single(lane="docs"))
    assert not recorded
    assert "invalid_field:lane" in detail
    assert not (tmp_path / MERGE_RECEIPTS_RELATIVE_PATH).exists()


def test_damaged_ledger_blocks_a_write_rather_than_guessing(tmp_path: Path) -> None:
    path = tmp_path / MERGE_RECEIPTS_RELATIVE_PATH
    path.parent.mkdir(parents=True)
    path.write_text("{not json\n")
    recorded, detail = append_merge_receipt(tmp_path, _single())
    assert not recorded
    assert detail == "ledger_unobserved"


def test_read_drops_rows_that_no_longer_validate(tmp_path: Path) -> None:
    append_merge_receipt(tmp_path, _single())
    path = tmp_path / MERGE_RECEIPTS_RELATIVE_PATH
    with path.open("a") as handle:
        handle.write(json.dumps({"schema": MERGE_RECEIPT_SCHEMA_VERSION, "lane": "code"}) + "\n")
        handle.write("garbage\n")
    assert len(read_merge_receipts(tmp_path)) == 1


def test_latest_single_receipt_wins_and_missing_is_reported(tmp_path: Path) -> None:
    append_merge_receipt(tmp_path, _single(request=7, ts="2026-12-07T10:00:00Z"))
    append_merge_receipt(
        tmp_path,
        _single(request=7, head_sha=_sha(77), ts="2026-12-07T12:00:00-08:00"),  # 20:00Z
    )
    append_merge_receipt(tmp_path, _batch())  # batch rows are not single receipts
    rows, missing = latest_single_receipts(tmp_path, [7, 8])
    assert [r["head_sha"] for r in rows] == [_sha(77)]
    assert missing == [8]


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def _write(tmp_path: Path, name: str, payload: object) -> str:
    path = tmp_path / name
    path.write_text(json.dumps(payload))
    return str(path)


def test_cli_validate_exit_codes(tmp_path: Path) -> None:
    good = _runner.invoke(
        app,
        ["merge-receipt", "validate", "--file", _write(tmp_path, "g.json", _single()), "--json"],
    )
    assert good.exit_code == 0
    body = json.loads(good.stdout)
    assert body["ok"] is True
    assert body["all_checks_passed"] is True
    bad = _runner.invoke(
        app,
        [
            "merge-receipt",
            "validate",
            "--file",
            _write(tmp_path, "b.json", _single(lane="x")),
            "--json",
        ],
    )
    assert bad.exit_code == 1
    assert "invalid_field:lane" in json.loads(bad.stdout)["reasons"]
    missing = _runner.invoke(
        app, ["merge-receipt", "validate", "--file", str(tmp_path / "no.json")]
    )
    assert missing.exit_code == 2


def test_cli_validate_reports_failed_checks_as_valid_but_not_passed(tmp_path: Path) -> None:
    row = _single(checks=[_check("ci", 1, "failure")])
    result = _runner.invoke(
        app, ["merge-receipt", "validate", "--file", _write(tmp_path, "f.json", row), "--json"]
    )
    assert result.exit_code == 0
    body = json.loads(result.stdout)
    assert body["ok"] is True
    assert body["all_checks_passed"] is False


def test_cli_record_then_plan_from_the_ledger(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    for n, name in ((1, "a.md"), (2, "b.md")):
        row = _single(request=n, head_sha=_sha(n), lane="notes", paths=[name])
        out = _runner.invoke(
            app,
            [
                "merge-receipt",
                "record",
                "--file",
                _write(tmp_path, f"{n}.json", row),
                "--root",
                str(root),
                "--json",
            ],
        )
        assert out.exit_code == 0, out.output
        assert json.loads(out.stdout)["recorded"] is True
    plan = _runner.invoke(
        app, ["merge-receipt", "plan", "--requests", "1,2", "--root", str(root), "--json"]
    )
    assert plan.exit_code == 0
    assert json.loads(plan.stdout)["verdict"] == "parallel"
    unknown = _runner.invoke(
        app, ["merge-receipt", "plan", "--requests", "1,9", "--root", str(root), "--json"]
    )
    assert unknown.exit_code == 1
    body = json.loads(unknown.stdout)
    assert body["verdict"] == "serial"
    assert body["reason"] == "no_receipt"


def test_cli_plan_file_exit_codes(tmp_path: Path) -> None:
    code = [_cand(1, ["a.py"], "code"), _cand(2, ["b.py"], "code")]
    batch = _runner.invoke(
        app, ["merge-receipt", "plan", "--file", _write(tmp_path, "c.json", code), "--json"]
    )
    assert batch.exit_code == 0
    assert json.loads(batch.stdout)["verdict"] == "batch-check"
    serial = _runner.invoke(
        app,
        [
            "merge-receipt",
            "plan",
            "--file",
            _write(tmp_path, "s.json", [_cand(1, ["a.py"], "code"), _cand(2, ["a.py"], "code")]),
        ],
    )
    assert serial.exit_code == 1
    assert serial.stdout.startswith("SERIAL shared_paths")
    unreadable = _runner.invoke(app, ["merge-receipt", "plan", "--file", str(tmp_path / "no.json")])
    assert unreadable.exit_code == 2
    both = _runner.invoke(
        app, ["merge-receipt", "plan", "--requests", "1,2", "--file", str(tmp_path / "c.json")]
    )
    assert both.exit_code == 2


def test_cli_plan_never_writes(tmp_path: Path) -> None:
    code = [_cand(1, ["a.py"], "code"), _cand(2, ["b.py"], "code")]
    root = tmp_path / "proj"
    root.mkdir()
    _runner.invoke(
        app,
        ["merge-receipt", "plan", "--file", _write(tmp_path, "c.json", code), "--root", str(root)],
    )
    assert list(root.iterdir()) == []
