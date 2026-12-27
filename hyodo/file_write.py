"""How HyoDo writes files that were there before.

The rules are in one place, because each command that had its own way to write lost
something: the access rules of a file, an earlier backup, or its line ends.

- A file is written in place. Its owner, mode, access control list and extended
  attributes stay, because nothing takes its place.
- Every change of an existing file makes a new backup first. No record says who wrote the
  file, because such a record can be old or wrong. An earlier backup is never replaced or
  used again: its content or its access rules can be different. Only the owner can
  read it: the access rules of the file can be stricter than its mode shows, and a copy
  does not carry them all.
- Text goes to disk with the line ends that it has.
"""

from __future__ import annotations

import contextlib
import itertools
import os
import stat
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

_WRITE = os.O_WRONLY | getattr(os, "O_BINARY", 0)
#: Never follow a link, and never wait for the reader of a named pipe.
_NO_LINK = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)


def write_text(path: Path, text: str) -> None:
    """Write *text* to *path* in place, following a link as an editor does."""
    path.write_bytes(text.encode("utf-8"))


def back_up(path: Path) -> Path:
    """Copy *path* to ``<name>.bak``, or to the first free ``<name>.bak.<n>``."""
    data = path.read_bytes()
    for number in itertools.count():
        backup = path.with_name(f"{path.name}.bak" + (f".{number}" if number else ""))
        try:
            _create_private(backup, data)
        except FileExistsError:
            continue
        return backup
    raise AssertionError("itertools.count() does not end")


def _create_private(path: Path, data: bytes) -> None:
    """Create *path*, which only the owner can read, or raise ``FileExistsError``.

    On macOS a new file takes access rules from its folder, and who opens it before they are
    removed can still read it afterwards. So the file is made in a private folder that has no
    such rules, and gets its name when it is complete. On Linux the mode is enough.
    """
    if sys.platform == "darwin":
        for parent in (tempfile.gettempdir(), path.parent):
            try:
                _link_from_private_folder(parent, path, data)
                return
            except FileExistsError:
                raise
            except OSError:
                continue  # another disk, no links on this one, or no right to make a folder
    # This needs no other right than to make a file.
    _create(path, data)


def _link_from_private_folder(parent: str | Path, path: Path, data: bytes) -> None:
    folder = Path(tempfile.mkdtemp(prefix=".hyodo.", dir=parent))
    complete = folder / "copy"
    try:
        _remove_access_list(folder)
        _create(complete, data)
        os.link(complete, path)
    finally:
        with contextlib.suppress(OSError):
            complete.unlink(missing_ok=True)
            folder.rmdir()


def _create(path: Path, data: bytes) -> None:
    handle = os.open(path, _WRITE | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(handle, "wb") as opened:
            if sys.platform == "darwin":
                _remove_access_list(path)
            opened.write(data)
    except OSError:
        path.unlink(missing_ok=True)
        raise


def _remove_access_list(path: Path) -> None:
    """Remove the access control list of *path*. Python cannot do this itself."""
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
