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

import ctypes
import errno
import itertools
import os
import stat
import sys
from collections.abc import Callable
from pathlib import Path

_WRITE = os.O_WRONLY | getattr(os, "O_BINARY", 0)
#: From the macOS headers ``sys/fcntl.h`` and ``sys/acl.h``.
_FILESEC_MODE, _FILESEC_ACL, _ACL_FLAG_NO_INHERIT = 4, 5, 1 << 17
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
    """Create *path*, which only the owner can read, or raise ``FileExistsError``."""
    handle = _open_new_private(path)
    try:
        with os.fdopen(handle, "wb") as opened:
            # The umask can take away the owner's own rights.
            if os.name == "posix" and os.fstat(handle).st_mode & 0o600 != 0o600:
                os.fchmod(handle, 0o600)
            opened.write(data)
    except OSError:
        path.unlink(missing_ok=True)
        raise


def _open_new_private(path: Path) -> int:
    """Open a new file for writing, with mode 0600 from the moment that it exists.

    On macOS a new file also takes access rules from its folder. ``openx_np`` can create it
    without them, so nobody else can open it, not even while it is empty. That needs no other
    right than to create a file. On Linux the mode also limits the rules from the folder.
    """
    flags = _WRITE | os.O_CREAT | os.O_EXCL
    if sys.platform == "darwin":
        libc = ctypes.CDLL(None, use_errno=True)
        pointer, number = ctypes.c_void_p, ctypes.c_int
        for name, result, arguments in (
            ("acl_init", pointer, [number]),
            ("acl_get_flagset_np", number, [pointer, pointer]),
            ("acl_add_flag_np", number, [pointer, number]),
            ("acl_free", number, [pointer]),
            ("filesec_init", pointer, []),
            ("filesec_set_property", number, [pointer, number, pointer]),
            ("filesec_free", None, [pointer]),
            ("openx_np", number, [ctypes.c_char_p, number, pointer]),
        ):
            function = getattr(libc, name)
            function.restype, function.argtypes = result, arguments
        rules, rule_flags = pointer(libc.acl_init(1)), pointer()
        security, mode = pointer(libc.filesec_init()), ctypes.c_uint16(0o600)
        try:
            if (
                libc.acl_get_flagset_np(rules, ctypes.byref(rule_flags))
                or libc.acl_add_flag_np(rule_flags, _ACL_FLAG_NO_INHERIT)
                or libc.filesec_set_property(security, _FILESEC_MODE, ctypes.byref(mode))
                or libc.filesec_set_property(security, _FILESEC_ACL, ctypes.byref(rules))
            ):
                raise OSError(ctypes.get_errno(), "cannot limit who reads", str(path))
            handle = libc.openx_np(os.fsencode(path), flags | os.O_CLOEXEC, security)
            problem = ctypes.get_errno()
        finally:
            libc.filesec_free(security)
            libc.acl_free(rules)
        if handle >= 0:
            return handle
        # A disk without access control lists, such as exFAT, has no rules to leave out.
        if problem not in (errno.EINVAL, errno.ENOTSUP):
            raise OSError(problem, os.strerror(problem), str(path))
    return os.open(path, flags, 0o600)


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
