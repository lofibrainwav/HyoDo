"""How HyoDo writes files that were there before.

The rules are in one place, because each command that had its own way to write lost
something: the access rules of a file, an earlier backup, or its line ends.

- A file is written in place. Its owner, mode, access control list and extended
  attributes stay, because nothing takes its place.
- A backup is always a new file. An earlier backup is never replaced. Only the owner can
  read it: the access rules of the file can be stricter than its mode shows, and a copy
  does not carry them all. The rules that a folder gives to each new file are taken away
  before the first byte is written.
- Text goes to disk with the line ends that it has.
"""

from __future__ import annotations

import itertools
import os
import stat
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

_WRITE = os.O_WRONLY | getattr(os, "O_BINARY", 0)
#: Never follow a link, and never wait for the reader of a named pipe.
_NO_LINK = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)


def write_text(path: Path, text: str) -> None:
    """Write *text* to *path* in place, following a link as an editor does."""
    path.write_bytes(text.encode("utf-8"))


def back_up(path: Path) -> Path:
    """Copy *path* to ``<name>.bak``, or to the first free ``<name>.bak.<n>``.

    A backup that already holds the same bytes is used again.
    """
    data = path.read_bytes()
    for number in itertools.count():
        backup = path.with_name(f"{path.name}.bak" + (f".{number}" if number else ""))
        try:
            handle = os.open(backup, _WRITE | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            if _holds(backup, data):
                return backup
            continue
        try:
            with os.fdopen(handle, "wb") as opened:
                _remove_inherited_access(backup)
                opened.write(data)
        except OSError:
            backup.unlink(missing_ok=True)
            raise
        return backup
    raise AssertionError("itertools.count() does not end")


def _remove_inherited_access(path: Path) -> None:
    """Remove the access control list that macOS copies from the folder to a new file.

    Python cannot do this itself. On Linux the mode 0600 already limits such a list.
    """
    if sys.platform != "darwin":
        return
    done = subprocess.run(
        ["/bin/chmod", "-N", os.path.abspath(path)],
        capture_output=True,
        text=True,
        check=False,
        env={"LC_ALL": "C"},
    )
    # A disk without access control lists, such as exFAT, has nothing to remove.
    if done.returncode != 0 and "Operation not supported" not in done.stderr:
        raise OSError(f"cannot limit who reads {path}: {done.stderr.strip()}")


def _holds(path: Path, data: bytes) -> bool:
    try:
        return stat.S_ISREG(path.lstat().st_mode) and path.read_bytes() == data
    except OSError:
        return False


def write_own_files(contents: dict[Path, str]) -> None:
    """Write files that only HyoDo writes. Raises ``OSError``.

    Every file is opened before the first one is changed. A symbolic link, another kind
    of entry, and a file that also has another name (a hard link) are refused, because the
    write would change something else.
    """
    opened: list[tuple[int, str]] = []
    created: list[Path] = []
    try:
        for path, text in contents.items():
            if path.is_symlink():
                raise OSError(f"{path} is a symbolic link")
            try:
                handle = os.open(path, _WRITE | _NO_LINK | os.O_CREAT | os.O_EXCL, 0o666)
                created.append(path)
            except FileExistsError:
                if not stat.S_ISREG(path.lstat().st_mode):
                    raise OSError(f"{path} is not a regular file") from None
                handle = os.open(path, _WRITE | _NO_LINK)
            opened.append((handle, text))
            info = os.fstat(handle)
            if not stat.S_ISREG(info.st_mode):
                raise OSError(f"{path} is not a regular file")
            if info.st_nlink > 1:
                raise OSError(f"{path} has another name (a hard link); remove it and run again")
        created.clear()
        while opened:
            handle, text = opened.pop(0)
            with os.fdopen(handle, "wb") as file:
                file.truncate(0)
                file.write(text.encode("utf-8"))
    finally:
        for handle, _ in opened:
            os.close(handle)
        for path in created:
            path.unlink(missing_ok=True)


def with_line_ends(build: Callable[[str], str], text: str) -> str:
    """Return ``build(text)``, which only knows ``\\n``, with the line ends of *text*."""
    ends = text.count("\r\n")
    if ends and ends == text.count("\n") == text.count("\r"):
        return build(text.replace("\r\n", "\n")).replace("\n", "\r\n")
    return build(text)
