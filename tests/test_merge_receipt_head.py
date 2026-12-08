"""The head check: a merge receipt must name the commit the pull request has now.

``hyodo.merge-receipt/v1`` records one exact ``head_sha``. If a commit is added
to the pull request afterwards, the receipt describes a commit that is no
longer the one that would merge. :func:`verify_receipt_head` compares the
receipt with the pull request's latest commit, which the *caller* observes
(HyoDo does not call the network). A match is not approval; it only says the
record is about the commit in front of you.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
import typer.testing

from hyodo.cli.main import app
from hyodo.merge_receipt import (
    HEAD_CHECK_SCHEMA_VERSION,
    HEAD_MATCH,
    HEAD_STALE,
    HEAD_UNOBSERVED,
    MERGE_RECEIPT_SCHEMA_VERSION,
    append_merge_receipt,
    verify_receipt_head,
)

_runner = typer.testing.CliRunner()

MAIN = "a" * 40
HEAD = "1" * 40
NEWER = "2" * 40
OTHER = "3" * 40


def _check(name: str = "ci", run_id: int = 100, conclusion: str = "success") -> dict[str, Any]:
    return {"name": name, "run_id": run_id, "conclusion": conclusion}


def _single(**over: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "schema": MERGE_RECEIPT_SCHEMA_VERSION,
        "receipt_kind": "single",
        "repo": "lofibrainwav/HyoDo",
        "request": 7,
        "head_sha": HEAD,
        "base_sha": MAIN,
        "lane": "code",
        "paths": ["hyodo/safety.py"],
        "checks": [_check()],
        "ts": "2026-12-08T10:00:00Z",
        "actor": "agent",
        "actor_id": "checker",
    }
    row.update(over)
    return row


def _batch(**over: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "schema": MERGE_RECEIPT_SCHEMA_VERSION,
        "receipt_kind": "batch",
        "repo": "lofibrainwav/HyoDo",
        "members": [
            {"request": 7, "head_sha": HEAD, "paths": ["a.py"]},
            {"request": 8, "head_sha": NEWER, "paths": ["b.py"]},
        ],
        "combined_sha": OTHER,
        "base_sha": MAIN,
        "lane": "code",
        "checks": [_check()],
        "ts": "2026-12-08T10:00:00Z",
        "actor": "agent",
        "actor_id": "checker",
    }
    row.update(over)
    return row


# --------------------------------------------------------------------------- #
# Single receipt
# --------------------------------------------------------------------------- #


def test_receipt_head_equal_to_the_pull_request_head_matches() -> None:
    result = verify_receipt_head(_single(), HEAD)
    assert result["schema"] == HEAD_CHECK_SCHEMA_VERSION
    assert result["verdict"] == HEAD_MATCH
    assert result["reasons"] == []
    assert result["members"] == [
        {"request": 7, "receipt_head": HEAD, "pr_head": HEAD, "verdict": HEAD_MATCH}
    ]


def test_a_commit_added_after_the_receipt_makes_it_stale() -> None:
    result = verify_receipt_head(_single(), NEWER)
    assert result["verdict"] == HEAD_STALE
    assert result["reasons"] == ["head_mismatch:7"]
    assert result["members"][0]["receipt_head"] == HEAD
    assert result["members"][0]["pr_head"] == NEWER


@pytest.mark.parametrize(
    "observed",
    [None, "", "   ", "abc1234", HEAD[:7], HEAD + "0", "g" * 40, 12345, ["x"]],
)
def test_an_unobserved_or_malformed_pull_request_head_is_unobserved_not_a_match(
    observed: Any,
) -> None:
    result = verify_receipt_head(_single(), observed)
    assert result["verdict"] == HEAD_UNOBSERVED
    assert result["reasons"] == ["pr_head_unobserved:7"]


def test_an_abbreviated_receipt_head_is_never_a_match_for_the_full_head() -> None:
    """The receipt schema refuses short ids, so the check must refuse them too."""
    result = verify_receipt_head(_single(head_sha=HEAD[:7]), HEAD)
    assert result["verdict"] == "invalid"
    assert any(reason.startswith("invalid_field:head_sha") for reason in result["reasons"])


def test_observed_head_in_capitals_is_read_as_the_same_commit() -> None:
    assert verify_receipt_head(_single(head_sha="ab" * 20), ("AB" * 20))["verdict"] == HEAD_MATCH


def test_surrounding_whitespace_on_the_observed_head_is_ignored() -> None:
    assert verify_receipt_head(_single(), f"  {HEAD}\n")["verdict"] == HEAD_MATCH


def test_an_invalid_receipt_is_invalid_and_never_a_match() -> None:
    bad = _single()
    del bad["checks"]
    result = verify_receipt_head(bad, HEAD)
    assert result["verdict"] == "invalid"
    assert "missing_field:checks" in result["reasons"]
    assert result["members"] == []


def test_not_an_object_is_invalid() -> None:
    assert verify_receipt_head("nope", HEAD)["verdict"] == "invalid"
    assert verify_receipt_head(None, HEAD)["verdict"] == "invalid"


def test_failed_checks_do_not_change_the_head_verdict_but_are_reported() -> None:
    """Head equality and check success are two separate facts."""
    result = verify_receipt_head(_single(checks=[_check(conclusion="failure")]), HEAD)
    assert result["verdict"] == HEAD_MATCH
    assert result["all_checks_passed"] is False
    assert verify_receipt_head(_single(), HEAD)["all_checks_passed"] is True


def test_a_mapping_for_a_single_receipt_is_read_by_request_number() -> None:
    assert verify_receipt_head(_single(), {7: HEAD})["verdict"] == HEAD_MATCH
    assert verify_receipt_head(_single(), {"7": HEAD})["verdict"] == HEAD_MATCH
    other = verify_receipt_head(_single(), {8: HEAD})
    assert other["verdict"] == HEAD_UNOBSERVED


# --------------------------------------------------------------------------- #
# Batch receipt
# --------------------------------------------------------------------------- #


def test_batch_matches_only_when_every_member_matches() -> None:
    result = verify_receipt_head(_batch(), {7: HEAD, 8: NEWER})
    assert result["verdict"] == HEAD_MATCH
    assert [m["verdict"] for m in result["members"]] == [HEAD_MATCH, HEAD_MATCH]


def test_batch_with_one_moved_member_is_stale() -> None:
    result = verify_receipt_head(_batch(), {7: HEAD, 8: OTHER})
    assert result["verdict"] == HEAD_STALE
    assert result["reasons"] == ["head_mismatch:8"]


def test_batch_with_a_missing_member_head_is_unobserved() -> None:
    result = verify_receipt_head(_batch(), {7: HEAD})
    assert result["verdict"] == HEAD_UNOBSERVED
    assert result["reasons"] == ["pr_head_unobserved:8"]


def test_stale_beats_unobserved_in_a_batch() -> None:
    result = verify_receipt_head(_batch(), {7: OTHER})
    assert result["verdict"] == HEAD_STALE
    assert "pr_head_unobserved:8" in result["reasons"]


def test_a_batch_cannot_be_checked_with_one_bare_head() -> None:
    result = verify_receipt_head(_batch(), HEAD)
    assert result["verdict"] == HEAD_UNOBSERVED
    assert result["reasons"] == ["pr_head_unobserved:7", "pr_head_unobserved:8"]


# --------------------------------------------------------------------------- #
# CLI: hyodo merge-receipt verify
# --------------------------------------------------------------------------- #


def _write(tmp_path, row: dict[str, Any], name: str = "receipt.json"):
    path = tmp_path / name
    path.write_text(json.dumps(row), encoding="utf-8")
    return path


def test_cli_verify_match_exits_0(tmp_path) -> None:
    path = _write(tmp_path, _single())
    result = _runner.invoke(app, ["merge-receipt", "verify", "--file", str(path), "--head", HEAD])
    assert result.exit_code == 0, result.output
    assert result.output.startswith("MATCH")


def test_cli_verify_stale_exits_1_and_says_both_commits(tmp_path) -> None:
    path = _write(tmp_path, _single())
    result = _runner.invoke(app, ["merge-receipt", "verify", "--file", str(path), "--head", NEWER])
    assert result.exit_code == 1, result.output
    assert result.output.startswith("STALE")
    assert HEAD in result.output
    assert NEWER in result.output


def test_cli_verify_without_a_head_exits_2(tmp_path) -> None:
    path = _write(tmp_path, _single())
    result = _runner.invoke(app, ["merge-receipt", "verify", "--file", str(path)])
    assert result.exit_code == 2, result.output


def test_cli_verify_malformed_head_exits_2(tmp_path) -> None:
    path = _write(tmp_path, _single())
    result = _runner.invoke(app, ["merge-receipt", "verify", "--file", str(path), "--head", "abc"])
    assert result.exit_code == 2, result.output


def test_cli_verify_invalid_receipt_exits_1(tmp_path) -> None:
    bad = _single()
    del bad["actor"]
    path = _write(tmp_path, bad)
    result = _runner.invoke(app, ["merge-receipt", "verify", "--file", str(path), "--head", HEAD])
    assert result.exit_code == 1, result.output
    assert result.output.startswith("INVALID")


def test_cli_verify_unreadable_input_exits_2(tmp_path) -> None:
    result = _runner.invoke(
        app,
        ["merge-receipt", "verify", "--file", str(tmp_path / "missing.json"), "--head", HEAD],
    )
    assert result.exit_code == 2, result.output


def test_cli_verify_json_is_machine_readable(tmp_path) -> None:
    path = _write(tmp_path, _single())
    result = _runner.invoke(
        app, ["merge-receipt", "verify", "--file", str(path), "--head", NEWER, "--json"]
    )
    assert result.exit_code == 1
    payload = json.loads(result.output)
    assert payload["verdict"] == HEAD_STALE
    assert payload["exit_code"] == 1
    assert payload["members"][0]["pr_head"] == NEWER


def test_cli_verify_batch_takes_request_equals_head_pairs(tmp_path) -> None:
    path = _write(tmp_path, _batch())
    ok = _runner.invoke(
        app,
        [
            "merge-receipt",
            "verify",
            "--file",
            str(path),
            "--head",
            f"7={HEAD}",
            "--head",
            f"8={NEWER}",
        ],
    )
    assert ok.exit_code == 0, ok.output
    stale = _runner.invoke(
        app,
        [
            "merge-receipt",
            "verify",
            "--file",
            str(path),
            "--head",
            f"7={HEAD}",
            "--head",
            f"8={OTHER}",
        ],
    )
    assert stale.exit_code == 1, stale.output
    partial = _runner.invoke(
        app, ["merge-receipt", "verify", "--file", str(path), "--head", f"7={HEAD}"]
    )
    assert partial.exit_code == 2, partial.output


def test_cli_verify_uses_the_latest_ledger_receipt_for_a_request(tmp_path) -> None:
    older = _single(ts="2026-12-08T09:00:00Z", head_sha=OTHER)
    newer = _single(ts="2026-12-08T10:00:00Z", head_sha=HEAD)
    assert append_merge_receipt(tmp_path, older)[0]
    assert append_merge_receipt(tmp_path, newer)[0]
    result = _runner.invoke(
        app,
        ["merge-receipt", "verify", "--request", "7", "--root", str(tmp_path), "--head", HEAD],
    )
    assert result.exit_code == 0, result.output


def test_cli_verify_request_without_a_receipt_exits_2(tmp_path) -> None:
    result = _runner.invoke(
        app,
        ["merge-receipt", "verify", "--request", "9", "--root", str(tmp_path), "--head", HEAD],
    )
    assert result.exit_code == 2, result.output
    assert "no valid" in result.output.lower() or "no receipt" in result.output.lower()


def test_cli_verify_writes_nothing(tmp_path) -> None:
    path = _write(tmp_path, _single())
    before = sorted(p.name for p in tmp_path.rglob("*"))
    _runner.invoke(app, ["merge-receipt", "verify", "--file", str(path), "--head", HEAD])
    assert sorted(p.name for p in tmp_path.rglob("*")) == before
