"""`hyodo inspect` writes only its own two files and reports every place it could not read."""

from __future__ import annotations

import json
import os
import subprocess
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
@pytest.mark.parametrize("name", OUTPUTS)
def test_an_output_with_another_name_is_refused(tree: Path, name: str) -> None:
    (tree / ".hyodo").mkdir()
    other = tree.parent / "other.json"
    other.write_text("keep\n", encoding="utf-8")
    (tree / ".hyodo" / name).hardlink_to(other)
    result = _inspect(tree)
    assert result.exit_code == 2
    assert "hard link" in result.output
    assert other.read_text(encoding="utf-8") == "keep\n"
    assert os.listdir(tree / ".hyodo") == [name]


@posix_only
@pytest.mark.parametrize("mode", [0o600, 0o640, 0o444])
def test_an_old_output_is_written_in_place(tree: Path, mode: int) -> None:
    assert _inspect(tree).exit_code == 0
    path = tree / ".hyodo" / OUTPUTS[0]
    before = path.read_bytes()
    path.chmod(mode)
    info = path.stat()
    (tree / "new.txt").write_text("new\n", encoding="utf-8")
    writable = os.access(path, os.W_OK)
    assert _inspect(tree).exit_code == (0 if writable else 2)
    now = path.stat()
    assert (now.st_ino, now.st_mode) == (info.st_ino, info.st_mode)
    assert (path.read_bytes() == before) is not writable
    assert sorted(os.listdir(tree / ".hyodo")) == sorted(OUTPUTS)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS access control lists")
def test_an_access_control_list_stays_on_an_output(tree: Path) -> None:
    assert _inspect(tree).exit_code == 0
    path = tree / ".hyodo" / OUTPUTS[0]
    subprocess.run(["/bin/chmod", "+a", "everyone deny read", path], check=True)
    assert _inspect(tree).exit_code == 0
    with pytest.raises(PermissionError):
        path.read_bytes()
    subprocess.run(["/bin/chmod", "-N", path], check=True)
    assert json.loads(path.read_bytes())["files"]


@posix_only
def test_an_earlier_result_is_not_input(tree: Path) -> None:
    (tree / "link.json").symlink_to(Path(".hyodo") / OUTPUTS[1])
    seen = []
    for _ in range(3):
        assert _inspect(tree).exit_code == 0
        manifest = _manifest(tree)
        manifest.pop("generated_at")
        seen.append((manifest, (tree / ".hyodo" / OUTPUTS[1]).read_bytes()))
    assert seen[0] == seen[1] == seen[2]
    assert seen[0][0]["unreadable"] == [{"path": "link.json", "reason": "symlink_to_manifest"}]
    # The manifests of another root are ordinary files.
    other = tree.parent / "other"
    other.mkdir()
    assert _inspect(tree, "--root", str(other)).exit_code == 0
    assert f".hyodo/{OUTPUTS[0]}" in json.dumps(_manifest(other)["files"])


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


def test_an_output_under_a_name_in_other_case_is_not_input(tmp_path: Path) -> None:
    root = tmp_path / "root"
    (root / ".hyodo").mkdir(parents=True)
    (root / "a.txt").write_text("a\n")
    (root / ".hyodo" / "FOLDER-MANIFEST.JSON").write_text("{}")
    same_file = (root / ".hyodo" / "folder-manifest.json").exists()  # the disk ignores case
    (root / "link").symlink_to(".HYODO/chunks-manifest.json")
    seen = []
    for _ in range(3):
        result = _inspect(root)
        assert result.exit_code == 0, result.output
        made = json.loads((root / ".hyodo" / "folder-manifest.json").read_text())
        made.pop("generated_at")
        seen.append(made)
    assert seen[0] == seen[1] == seen[2]
    assert seen[0]["unreadable"] == [{"path": "link", "reason": "symlink_to_manifest"}]
    names = [row["path"] for row in seen[0]["files"]]
    assert names == (["a.txt"] if same_file else [".hyodo/FOLDER-MANIFEST.JSON", "a.txt"])


def test_a_link_is_judged_by_the_folder_and_not_by_its_spelling(tmp_path: Path) -> None:
    root = tmp_path / "caf\u00e9"
    (root / "docs").mkdir(parents=True)
    (root / "a.txt").write_text("a\n")
    other = tmp_path / "cafe\u0301"
    one_folder = other.exists()  # the disk ignores the Unicode form
    for number, name in enumerate(OUTPUTS):
        (root / f"out{number}").symlink_to(other / ".hyodo" / name)
    (root / "file").symlink_to(other / "a.txt")
    (root / "folder").symlink_to(other / "docs")
    seen = []
    for _ in range(3):
        assert _inspect(root).exit_code == 0
        made = _manifest(root)
        made.pop("generated_at")
        seen.append(made)
    assert seen[0] == seen[1] == seen[2]
    reasons = {row["path"]: row["reason"] for row in seen[0]["unreadable"]}
    if one_folder:
        own = dict.fromkeys(("out0", "out1"), "symlink_to_manifest")
        assert reasons == {**own, "folder": "symlink_dir_skipped"}
        (link,) = [row for row in seen[0]["files"] if row["path"] == "file"]
        assert link["symlink_target"] == "a.txt"
    else:
        names = ("out0", "out1", "file", "folder")
        assert reasons == dict.fromkeys(names, "symlink_outside_root")


def test_another_spelling_of_the_root_keeps_paths_and_ignore_rules(tmp_path: Path) -> None:
    root = tmp_path / "Root"
    (root / "sub").mkdir(parents=True)
    (root / "sub/b.txt").write_text("b\n")
    (root / "a.txt").write_text("a\n")
    (root / "link").symlink_to("A.TXT")
    spellings = [root, tmp_path / "Root" / "sub" / ".."]
    if (tmp_path / "ROOT").exists():  # the disk ignores case
        spellings.append(tmp_path / "ROOT")
    seen = []
    for spelling in spellings:
        args = ["inspect", str(spelling), "--root", str(root), "--ignore", "sub/*"]
        assert runner.invoke(app, args).exit_code == 0
        made = _manifest(root)
        made.pop("generated_at")
        seen.append(made)
    assert all(made == seen[0] for made in seen)
    rows = {row["path"]: row for row in seen[0]["files"]}
    assert rows["sub/b.txt"]["ignored"] is True
    if len(spellings) == 3:
        args = ["inspect", str(root / "SUB"), "--root", str(root), "--ignore", "sub/*"]
        assert runner.invoke(app, args).exit_code == 0
        assert (_manifest(root)["root"], _manifest(root)["coverage"]) == ("sub", [0, 0])
        assert (seen[0]["coverage"], rows["link"]["symlink_target"]) == ([2, 2], "a.txt")
