"""The shared write rules: in place, a backup is never replaced, line ends stay."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from hyodo import file_write
from hyodo.file_write import back_up, with_line_ends, write_own_files, write_text
from hyodo.mcp_config import write_host


def test_a_backup_never_replaces_another_file(tmp_path: Path) -> None:
    path = tmp_path / "a.json"
    kept = tmp_path / "kept"
    kept.write_text("one")
    (tmp_path / "a.json.bak").symlink_to(kept)
    (tmp_path / "a.json.bak.1").mkdir()
    path.write_text("one")
    path.chmod(0o644)
    made = back_up(path)
    assert (made.name, made.read_text(), kept.read_text()) == ("a.json.bak.2", "one", "one")
    assert made.stat().st_mode & 0o777 == 0o600
    made.chmod(0o644)  # a backup with the same bytes can have other access rules
    again = back_up(path)
    assert (again.name, again.stat().st_mode & 0o777) == ("a.json.bak.3", 0o600)
    assert made.read_text() == "one"


def test_a_write_keeps_the_same_file(tmp_path: Path) -> None:
    path = tmp_path / "a"
    path.write_text("a longer text than the next one")
    path.chmod(0o600)
    link = tmp_path / "link"
    link.symlink_to(path)
    number = path.stat().st_ino
    write_text(link, "b\r\n")
    assert path.read_bytes() == b"b\r\n"
    write_own_files({path: "c\n"})
    assert (path.read_bytes(), path.stat().st_ino) == (b"c\n", number)
    assert (path.stat().st_mode & 0o777, link.is_symlink()) == (0o600, True)


@pytest.mark.parametrize("kind", ["link", "hard link", "folder", "pipe"])
def test_own_files_are_all_checked_before_one_changes(tmp_path: Path, kind: str) -> None:
    new, first, last, other = (tmp_path / name for name in ("new", "first", "last", "other"))
    first.write_text("first")
    other.write_text("other")
    if kind == "link":
        last.symlink_to(other)
    elif kind == "hard link":
        last.hardlink_to(other)
    elif kind == "folder":
        last.mkdir()
    elif hasattr(os, "mkfifo"):
        os.mkfifo(last)
    else:
        pytest.skip("needs named pipes")
    with pytest.raises(OSError, match=r"last (is|has)"):
        write_own_files({new: "x", first: "x", last: "x"})
    assert (first.read_text(), other.read_text(), new.exists()) == ("first", "other", False)


def test_line_ends_stay_unless_they_are_mixed() -> None:
    assert with_line_ends(lambda text: text + "b\n", "a\r\n") == "a\r\nb\r\n"
    assert with_line_ends(lambda text: text + "b\n", "a\n") == "a\nb\n"
    assert with_line_ends(lambda text: text + "b\n", "a\r\nc\n") == "a\r\nc\nb\n"


def test_a_codex_file_keeps_its_windows_line_ends(tmp_path: Path) -> None:
    path = tmp_path / ".codex" / "config.toml"
    path.parent.mkdir()
    path.write_bytes(b'[other]\r\nfoo = "bar"\r\n')
    assert write_host("codex", tmp_path, home=tmp_path).status == "would_write"
    data = path.read_bytes()
    assert data.startswith(b'[other]\r\nfoo = "bar"\r\n')
    assert b"[mcp_servers.hyodo]\r\n" in data
    assert data.count(b"\n") == data.count(b"\r\n")
    assert write_host("codex", tmp_path, home=tmp_path).status == "up_to_date"


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS access control lists")
def test_a_backup_takes_no_access_from_its_folder(tmp_path: Path) -> None:
    rule = "everyone allow read,file_inherit,directory_inherit"
    subprocess.run(["/bin/chmod", "+a", rule, str(tmp_path)], check=True)
    path = tmp_path / "a.json"
    path.write_text("a")

    def rules(file: Path) -> str:
        return subprocess.run(["/bin/ls", "-le", str(file)], capture_output=True, text=True).stdout

    assert "inherited allow read" in rules(path)
    made = back_up(path)
    assert "allow" not in rules(made)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.json", "a.json.bak"]
    assert made.stat().st_mode & 0o777 == 0o600


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS access control lists")
def test_no_backup_stays_if_its_access_cannot_be_limited(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(path: Path) -> None:
        raise OSError("no")

    monkeypatch.setattr(file_write, "_remove_access_list", fail)
    path = tmp_path / "a.json"
    path.write_text("a")
    with pytest.raises(OSError, match="no"):
        back_up(path)
    assert [p.name for p in tmp_path.iterdir()] == ["a.json"]


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS access control lists")
@pytest.mark.parametrize("links", [True, False])
def test_a_backup_needs_no_right_to_make_a_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, links: bool
) -> None:
    for rule in ("everyone deny add_subdirectory", "everyone allow read,file_inherit"):
        subprocess.run(["/bin/chmod", "+a", rule, str(tmp_path)], check=True)
    if not links:  # as on another disk than the one of the temporary folder

        def no_link(*names: object) -> None:
            raise OSError(18, "Cross-device link")

        monkeypatch.setattr(file_write.os, "link", no_link)
    path = tmp_path / "a.json"
    path.write_text("a")
    made = back_up(path)
    listed = subprocess.run(["/bin/ls", "-le", str(made)], capture_output=True, text=True).stdout
    assert (made.read_text(), "allow" in listed) == ("a", False)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.json", "a.json.bak"]


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS access control lists")
def test_a_disk_without_access_rules_still_gets_a_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "a.json"
    path.write_text("a")
    for error, works in (("Operation not supported", True), ("Operation not permitted", False)):
        done = subprocess.CompletedProcess([], 1, "", f"chmod: Failed to clear ACL: {error}")
        monkeypatch.setattr(file_write.subprocess, "run", lambda *a, _done=done, **k: _done)
        if works:
            back_up(path).unlink()
        else:
            with pytest.raises(OSError, match="cannot limit who reads"):
                back_up(path)
