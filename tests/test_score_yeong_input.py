"""``hyodo score`` takes Eternity/Yeong (永) as an optional sixth input.

Two promises are pinned here:

* without the new flags, output and exit codes are byte-for-byte what the
  five-input command printed before (``fixtures/score_five_input_golden.json``
  was captured from the command before this input existed);
* with them, the 永 state is the canonical ``hyodo.lens-evidence/v1`` eternity
  receipt, reported beside the score. Evidence that is missing or about another
  commit is ``UNOBSERVED``, never ``OBSERVED``, and the five-input result never changes.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from hyodo.cli.main import app, collect_dashboard_evidence
from hyodo.lens_evidence import emit_lens_evidence

runner = CliRunner()
GOLDEN = json.loads(
    (Path(__file__).parent / "fixtures" / "score_five_input_golden.json").read_text(
        encoding="utf-8"
    )
)
FIVE = ["-t", "0.9", "-g", "0.8", "-b", "0.7", "-i", "0.6", "-c", "0.5"]


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()


def _evidence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[dict[str, Any], str]:
    """A real clean checkout whose gate ran: the same path 永 evidence comes from."""
    root = tmp_path / "project"
    (root / ".hyodo").mkdir(parents=True)
    (root / ".gitignore").write_text(".hyodo/history.jsonl\n", encoding="utf-8")
    (root / "test_app.py").write_text(
        "import unittest\n\nclass T(unittest.TestCase):\n    def test_ok(self):\n"
        "        self.assertTrue(True)\n",
        encoding="utf-8",
    )
    command = json.dumps(f"{shlex.quote(sys.executable)} -m unittest discover")
    (root / ".hyodo/gates.toml").write_text(
        f'schema = "hyodo.gates/v1"\n\n[gates.tests]\npillar = "truth"\ncommand = {command}\n',
        encoding="utf-8",
    )
    _git(root, "init", "-q")
    _git(root, "add", ".")
    _git(
        root,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "-qm",
        "fixture",
    )
    monkeypatch.setenv("HYODO_GATES_TRUST_ALL", "1")  # only the fixture command above
    return json.loads(json.dumps(collect_dashboard_evidence(root))), _git(root, "rev-parse", "HEAD")


def _write(tmp_path: Path, evidence: Any) -> Path:
    path = tmp_path / "evidence.json"
    path.write_text(json.dumps(evidence), encoding="utf-8")
    return path


def _yeong(path: Path | str, sha: str, *extra: str) -> list[str]:
    return ["score", *FIVE, "--yeong-evidence", str(path), "--subject-sha", sha, *extra]


@pytest.fixture(autouse=True)
def _narrow_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COLUMNS", "80")


# --------------------------------------------------------------------------- #
# Without the sixth input nothing changes
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("name", sorted(GOLDEN))
def test_existing_score_examples_are_unchanged(name: str, tmp_path: Path) -> None:
    case = GOLDEN[name]
    args = [str(tmp_path) if arg == "<ROOT>" else arg for arg in case["args"]]
    result = runner.invoke(app, args)
    assert result.exit_code == case["exit_code"]
    assert result.output.replace(str(tmp_path.resolve()), "<ROOT>") == case["output"]
    assert "Yeong" not in result.output
    assert "yeong_evidence" not in result.output


def test_golden_covers_every_exit_path() -> None:
    assert {case["exit_code"] for case in GOLDEN.values()} == {0, 2}
    assert len(GOLDEN) >= 10


# --------------------------------------------------------------------------- #
# With it, the canonical eternity receipt is reported beside the score
# --------------------------------------------------------------------------- #


def test_observed_evidence_is_reported_and_leaves_the_score_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    evidence, sha = _evidence(tmp_path, monkeypatch)
    plain = runner.invoke(app, ["score", *FIVE])
    with_yeong = runner.invoke(app, _yeong(_write(tmp_path, evidence), sha))
    assert emit_lens_evidence(evidence, "eternity", sha)["state"] == "OBSERVED"
    assert with_yeong.exit_code == plain.exit_code == 0
    assert with_yeong.output.startswith(plain.output)
    extra = with_yeong.output[len(plain.output) :]
    assert "Yeong (永)" in extra
    assert "State: OBSERVED" in extra
    assert "Proxies observed: 1/1" in extra
    assert "not in F or TOTAL" in extra


def test_from_check_json_carries_exactly_the_lens_evidence_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    evidence, sha = _evidence(tmp_path, monkeypatch)
    path = _write(tmp_path, evidence)
    empty = tmp_path / "empty"
    empty.mkdir()
    base = ["score", "--from-check", "--json", "--root", str(empty), *FIVE]
    plain = json.loads(runner.invoke(app, base).output)
    result = runner.invoke(app, [*base, "--yeong-evidence", str(path), "--subject-sha", sha])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload.pop("yeong_evidence") == emit_lens_evidence(evidence, "eternity", sha)
    assert payload == plain


def test_from_check_text_reports_the_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    evidence, sha = _evidence(tmp_path, monkeypatch)
    empty = tmp_path / "empty"
    empty.mkdir()
    result = runner.invoke(
        app,
        [
            "score",
            "--from-check",
            "--root",
            str(empty),
            *FIVE,
            "--yeong-evidence",
            str(_write(tmp_path, evidence)),
            "--subject-sha",
            sha,
        ],
    )
    assert result.exit_code == 0, result.output
    assert "TOTAL:" in result.output
    assert "State: OBSERVED" in result.output


# --------------------------------------------------------------------------- #
# Missing 永 evidence, or evidence for another commit, is UNOBSERVED, never a pass
# --------------------------------------------------------------------------- #


def _assert_unobserved(result: Any, *residuals: str) -> None:
    assert result.exit_code == 0, result.output
    assert "State: UNOBSERVED" in result.output
    assert "State: OBSERVED" not in result.output
    assert "State: PARTIAL" not in result.output
    for residual in residuals:
        assert residual in result.output


def test_evidence_for_another_commit_is_unobserved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    evidence, _ = _evidence(tmp_path, monkeypatch)
    result = runner.invoke(app, _yeong(_write(tmp_path, evidence), "1" * 40))
    _assert_unobserved(result, "stale_provenance")


def test_evidence_from_a_dirty_tree_is_unobserved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    evidence, sha = _evidence(tmp_path, monkeypatch)
    evidence["provenance"]["target_dirty"] = True
    result = runner.invoke(app, _yeong(_write(tmp_path, evidence), sha))
    _assert_unobserved(result, "target_tree_not_clean")


def test_evidence_that_never_ran_the_gate_is_unobserved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    evidence, sha = _evidence(tmp_path, monkeypatch)
    evidence["history_receipt"].pop("entry_digest")
    result = runner.invoke(app, _yeong(_write(tmp_path, evidence), sha))
    _assert_unobserved(result)


def test_missing_evidence_file_is_unobserved_not_a_crash(tmp_path: Path) -> None:
    result = runner.invoke(app, _yeong(tmp_path / "nope.json", "a" * 40))
    _assert_unobserved(result, "yeong_evidence_unreadable")


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs named pipes")
def test_a_named_pipe_as_evidence_is_unobserved_and_does_not_block(tmp_path: Path) -> None:
    pipe = tmp_path / "evidence"
    os.mkfifo(pipe)
    result = subprocess.run(
        [sys.executable, "-m", "hyodo.cli.main", *_yeong(pipe, "a" * 40, "--json")],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "yeong_evidence_unreadable" in result.stdout


@pytest.mark.parametrize("body", ["{not json", "[]", '{"schema_version": "other"}'])
def test_unreadable_or_foreign_evidence_is_unobserved(tmp_path: Path, body: str) -> None:
    path = tmp_path / "evidence.json"
    path.write_text(body, encoding="utf-8")
    result = runner.invoke(app, _yeong(path, "a" * 40))
    assert result.exit_code == 0, result.output
    assert "State: UNOBSERVED" in result.output
    assert "State: OBSERVED" not in result.output
    assert "yeong_evidence_" in result.output


def test_unobserved_yeong_does_not_change_the_five_input_result(tmp_path: Path) -> None:
    for args in (["score", *FIVE], ["score", "-t", "0.9", "-g", "0.9", "--partial"]):
        plain = runner.invoke(app, args)
        extra = runner.invoke(
            app,
            [*args, "--yeong-evidence", str(tmp_path / "nope.json"), "--subject-sha", "a" * 40],
        )
        assert extra.exit_code == plain.exit_code == 0
        assert extra.output.startswith(plain.output)


# --------------------------------------------------------------------------- #
# Caller errors are refused, as for the other inputs
# --------------------------------------------------------------------------- #


def test_the_two_flags_travel_together(tmp_path: Path) -> None:
    only_file = runner.invoke(app, ["score", *FIVE, "--yeong-evidence", str(tmp_path / "e.json")])
    only_sha = runner.invoke(app, ["score", *FIVE, "--subject-sha", "a" * 40])
    assert only_file.exit_code == only_sha.exit_code == 2
    assert "Yeong (永)" not in only_file.output + only_sha.output


@pytest.mark.parametrize("sha", ["", "abc", "g" * 40, "A" * 40])
def test_invalid_subject_sha_is_refused(tmp_path: Path, sha: str) -> None:
    result = runner.invoke(app, _yeong(tmp_path / "e.json", sha))
    assert result.exit_code == 2
    assert "subject_sha" in result.output


def test_yeong_never_stands_in_for_the_five_required_pillars(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        [
            "score",
            "-t",
            "0.9",
            "--yeong-evidence",
            str(tmp_path / "e.json"),
            "--subject-sha",
            "a" * 40,
        ],
    )
    assert result.exit_code == 2
    assert "All five pillars are required" in result.output


def test_legacy_eternity_flag_still_means_hyo_not_yeong() -> None:
    result = runner.invoke(app, ["score", "-t", "0.9", "-g", "0.9", "-b", "0.9", "-i", "0.9"])
    assert result.exit_code == 2
    legacy = runner.invoke(
        app, ["score", "-t", "0.9", "-g", "0.9", "-b", "0.9", "-i", "0.9", "-e", "0.9"]
    )
    assert legacy.exit_code == 0
    assert "Yeong (永)" not in legacy.output
