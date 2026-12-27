"""`hyodo inspect` writes only its own two files and reports every place it could not read."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest
import typer.testing

from hyodo.cli.main import app

runner = typer.testing.CliRunner()
OUTPUTS = ("folder-manifest.json", "chunks-manifest.json")
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX links and modes")


def _inspect(root: Path, *extra: str) -> typer.testing.Result:
    return runner.invoke(app, ["inspect", str(root), "--root", str(root), *extra])


def _manifest(root: Path) -> dict:
    return json.loads((root / ".hyodo" / OUTPUTS[0]).read_text(encoding="utf-8"))


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    root = tmp_path / "tree"
    root.mkdir()
    (root / "a.txt").write_text("a\n", encoding="utf-8")
    return root


@posix_only
@pytest.mark.parametrize("name", OUTPUTS)
@pytest.mark.parametrize("exists", [True, False])
def test_an_output_that_is_a_link_is_refused(tree: Path, name: str, exists: bool) -> None:
    outside = tree.parent / "outside.txt"
    if exists:
        outside.write_text("keep\n", encoding="utf-8")
    (tree / ".hyodo").mkdir()
    (tree / ".hyodo" / name).symlink_to(outside)
    result = _inspect(tree)
    assert result.exit_code == 2, result.output
    assert outside.exists() is exists
    assert not exists or outside.read_text(encoding="utf-8") == "keep\n"
    assert os.listdir(tree / ".hyodo") == [name]


@posix_only
def test_an_output_folder_that_is_a_link_is_refused(tree: Path) -> None:
    outside = tree.parent / "outside"
    outside.mkdir()
    (tree / ".hyodo").symlink_to(outside)
    assert _inspect(tree).exit_code == 2
    assert os.listdir(outside) == []


@posix_only
def test_an_output_that_is_a_pipe_is_refused(tree: Path) -> None:
    (tree / ".hyodo").mkdir()
    os.mkfifo(tree / ".hyodo" / OUTPUTS[1])
    assert _inspect(tree).exit_code == 2
    assert os.listdir(tree / ".hyodo") == [OUTPUTS[1]]


@posix_only
def test_another_name_of_an_old_output_keeps_its_content(tree: Path) -> None:
    (tree / ".hyodo").mkdir()
    other = tree.parent / "other.json"
    other.write_text("keep\n", encoding="utf-8")
    other.chmod(0o640)
    (tree / ".hyodo" / OUTPUTS[0]).hardlink_to(other)
    assert _inspect(tree).exit_code == 0
    assert other.read_text(encoding="utf-8") == "keep\n"
    assert (tree / ".hyodo" / OUTPUTS[0]).stat().st_mode & 0o777 == 0o640
    assert sorted(os.listdir(tree / ".hyodo")) == sorted(OUTPUTS)


@posix_only
@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root reads everything")
@pytest.mark.parametrize("mode", [0o000, 0o111, 0o444])
def test_a_folder_that_cannot_be_read_is_reported(tree: Path, mode: int) -> None:
    folder = tree / "closed"
    folder.mkdir()
    (folder / "b.txt").write_text("b\n", encoding="utf-8")
    folder.chmod(mode)
    try:
        result = _inspect(tree)
        ignored = _inspect(tree, "--ignore", "closed", "--ignore", "b.txt")
        after = _manifest(tree)
    finally:
        folder.chmod(0o755)
    assert result.exit_code == 0, result.output
    assert "1/2 files digested" in result.output
    assert "unreadable: 1 (UNOBSERVED)" in result.output
    # A folder that allows only listing still gives the name of its file.
    assert ("closed/b.txt (read_error:" if mode == 0o444 else "closed (directory_read_error:") in (
        result.output
    )
    assert ignored.exit_code == 0
    assert after["unreadable"] == []


@posix_only
def test_a_pipe_and_a_loop_of_links_are_reported_and_do_not_wait(tree: Path) -> None:
    os.mkfifo(tree / "pipe")
    (tree / "loop").symlink_to("loop")
    assert _inspect(tree).exit_code == 0
    manifest = _manifest(tree)
    assert manifest["coverage"] == [1, 3]
    assert {row["path"]: row["reason"] for row in manifest["unreadable"]} == {
        "loop": "symlink_outside_root",
        "pipe": "not_a_regular_file",
    }


def test_the_files_are_listed_in_the_order_of_a_walk_by_name(tree: Path) -> None:
    for name in ("b/z.txt", "b/a/x.txt", "b.txt", "B/y.txt" if os.name == "nt" else "c/y.txt"):
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        (tree / name).write_text(name, encoding="utf-8")
    assert _inspect(tree).exit_code == 0
    paths = [row["path"] for row in _manifest(tree)["files"]]
    assert paths == sorted(paths, key=lambda path: path.split("/"))
