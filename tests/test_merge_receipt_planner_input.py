"""The planner must not read a receipt that it does not support as a clean candidate."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from hyodo.cli import main as cli
from hyodo.merge_receipt import append_merge_receipt, plan_merge


def _receipt(number: int, conclusion: str = "success", **changes: Any) -> dict[str, Any]:
    return {
        "schema": "hyodo.merge-receipt/v1",
        "receipt_kind": "single",
        "repo": "o/a",
        "request": number,
        "head_sha": f"{number:040x}",
        "base_sha": "b" * 40,
        "lane": "notes",
        "paths": [f"docs/{number}.md"],
        "checks": [{"name": "ci", "run_id": 1, "conclusion": conclusion}],
        "ts": "2026-01-01T00:00:00Z",
        "actor": "agent",
        **changes,
    }


def _candidate(number: int, **changes: Any) -> dict[str, Any]:
    keys = ("request", "head_sha", "lane", "paths")
    return {**{k: _receipt(number)[k] for k in keys}, **changes}


def test_supported_input_is_still_parallel() -> None:
    assert plan_merge([_receipt(1), _receipt(2)])["verdict"] == "parallel"
    assert plan_merge([_candidate(1), _candidate(2)])["verdict"] == "parallel"


@pytest.mark.parametrize("schema", ["hyodo.merge-receipt/v2", "", None, 1, []])
def test_an_unsupported_schema_is_serial(schema: Any) -> None:
    plan = plan_merge([_receipt(1), _receipt(2, "failure", schema=schema)])
    assert (plan["verdict"], plan["detail"]) == ("serial", "unsupported_schema")


def test_a_receipt_without_its_schema_is_serial() -> None:
    raw = _receipt(2, "failure")
    del raw["schema"]
    assert plan_merge([_receipt(1), raw])["verdict"] == "serial"


@pytest.mark.parametrize("field", ["checks", "receipt_kind", "conclusion", "paths_digest", "new"])
def test_an_unknown_candidate_field_is_serial(field: str) -> None:
    plan = plan_merge([_candidate(1), _candidate(2, **{field: "x"})])
    assert (plan["verdict"], plan["detail"]) == ("serial", f"unsupported_field:{field}")


@pytest.mark.parametrize("repo", ["o/b", None])
def test_different_or_partly_unknown_repositories_are_serial(repo: str | None) -> None:
    plan = plan_merge([_receipt(1), _receipt(2, repo=repo)])
    assert (plan["verdict"], plan["reason"]) == ("serial", "repo_differs")
    plan = plan_merge([_candidate(1, repo="o/a"), _candidate(2, repo=repo)])
    assert (plan["verdict"], plan["reason"]) == ("serial", "repo_differs")


def test_repository_names_ignore_case() -> None:
    assert plan_merge([_receipt(1), _receipt(2, repo="O/A")])["verdict"] == "parallel"


def test_one_number_from_two_repositories_is_not_resolved(tmp_path: Path) -> None:
    later = "2026-01-02T00:00:00Z"
    rows = [_receipt(1, "failure"), _receipt(1, repo="o/b", ts=later), _receipt(2, repo="o/b")]
    for row in rows:
        assert append_merge_receipt(tmp_path, row)[0]
    args = ["--root", str(tmp_path), "--json"]
    plan = CliRunner().invoke(cli.app, ["merge-receipt", "plan", "--requests", "1,2", *args])
    assert plan.exit_code == 1
    assert json.loads(plan.stdout)["reason"] == "repo_differs"
    head = ["--request", "1", "--head", f"{1:040x}"]
    verify = CliRunner().invoke(cli.app, ["merge-receipt", "verify", *head, *args])
    assert verify.exit_code == 2
    assert "more than one repository" in verify.stdout
