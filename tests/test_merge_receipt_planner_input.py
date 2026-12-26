"""The planner must not read a receipt that it does not support as a clean candidate."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import unicodedata
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from hyodo.cli import main as cli
from hyodo.merge_receipt import append_merge_receipt, plan_merge, validate_merge_receipt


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
    assert "repo_differs" in verify.stdout


@pytest.mark.parametrize("order", [("failure", "success"), ("success", "failure")])
def test_two_receipts_with_one_time_are_not_resolved_by_row_order(
    tmp_path: Path, order: tuple[str, str]
) -> None:
    same_moment = ("2026-01-01T09:00:00+09:00", "2026-01-01T00:00:00Z")
    for conclusion, ts in zip(order, same_moment, strict=True):
        assert append_merge_receipt(tmp_path, _receipt(1, conclusion, ts=ts))[0]
    assert append_merge_receipt(tmp_path, _receipt(2))[0]
    args = ["--root", str(tmp_path), "--json"]
    plan = CliRunner().invoke(cli.app, ["merge-receipt", "plan", "--requests", "1,2", *args])
    assert (plan.exit_code, json.loads(plan.stdout)["reason"]) == (1, "latest_receipt_tied")
    head = ["--request", "1", "--head", f"{1:040x}"]
    assert CliRunner().invoke(cli.app, ["merge-receipt", "verify", *head, *args]).exit_code == 2
    newest = _receipt(1, ts="2026-01-02T00:00:00Z")
    assert append_merge_receipt(tmp_path, newest)[0]
    plan = CliRunner().invoke(cli.app, ["merge-receipt", "plan", "--requests", "1,2", *args])
    assert plan.exit_code == 0


@pytest.mark.parametrize("linked", ["file", "directory", "dangling"])
def test_a_ledger_link_out_of_the_root_is_refused(tmp_path: Path, linked: str) -> None:
    root, outside = tmp_path / "root", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    target = outside / "merge-receipts.jsonl"
    if linked != "dangling":
        target.write_text("")
        target.chmod(0o644)
    if linked == "directory":
        (root / ".hyodo").symlink_to(outside)
    else:
        (root / ".hyodo").mkdir()
        (root / ".hyodo" / "merge-receipts.jsonl").symlink_to(target)
    assert append_merge_receipt(root, _receipt(1))[0] is False
    if linked == "dangling":
        assert not target.exists()
    else:
        assert target.read_text() == ""
        assert stat.S_IMODE(target.stat().st_mode) == 0o644


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs named pipes")
def test_a_ledger_pipe_is_unobserved_and_does_not_block(tmp_path: Path) -> None:
    (tmp_path / ".hyodo").mkdir()
    os.mkfifo(tmp_path / ".hyodo" / "merge-receipts.jsonl")
    assert append_merge_receipt(tmp_path, _receipt(1)) == (False, "ledger_unobserved")


@pytest.mark.parametrize(
    "heads", [[(1, 1), (1, 9)], [(1, 9), (1, 1)], [(1, 1), (1, 1)], [(1, 1), (7, 7)]]
)
def test_verify_refuses_repeated_or_unknown_heads(
    tmp_path: Path, heads: list[tuple[int, int]]
) -> None:
    path = tmp_path / "receipt.json"
    path.write_text(json.dumps(_receipt(1)))
    args = [part for number, sha in heads for part in ("--head", f"{number}={sha:040x}")]
    result = CliRunner().invoke(cli.app, ["merge-receipt", "verify", "--file", str(path), *args])
    assert result.exit_code == 2, result.output


def test_a_ledger_with_a_second_hard_link_is_refused(tmp_path: Path) -> None:
    (tmp_path / ".hyodo").mkdir()
    outside = tmp_path / "outside"
    outside.write_text("")
    outside.chmod(0o644)
    os.link(outside, tmp_path / ".hyodo" / "merge-receipts.jsonl")
    assert append_merge_receipt(tmp_path, _receipt(1))[0] is False
    assert (outside.read_text(), stat.S_IMODE(outside.stat().st_mode)) == ("", 0o644)


def test_the_documented_command_lists_paths_that_a_receipt_accepts(tmp_path: Path) -> None:
    doc = Path(__file__).resolve().parents[1] / "docs" / "MERGE_RECEIPT.md"
    command = doc.read_text(encoding="utf-8").split("### Listing the paths")[1]
    command = command.split("```bash\n")[1].split("```")[0]
    command = command.replace("<base>...<head>", "HEAD~1...HEAD")

    def git(*args: str) -> None:
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run(["git", *identity, *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q")
    git("commit", "-q", "--allow-empty", "-m", "base")
    names = ['a "quoted" name.md', "caf\u00e9.md", "plain.md"]
    for name in names:
        (tmp_path / name).write_text("x")
    git("add", "-A")
    git("commit", "-q", "-m", "change")
    out = subprocess.run(["bash", "-c", command], cwd=tmp_path, check=True, capture_output=True)
    paths = json.loads(out.stdout)
    assert {unicodedata.normalize("NFC", p) for p in paths} == set(names)
    ok, reasons, _ = validate_merge_receipt(_receipt(1, paths=paths))
    assert ok, reasons
