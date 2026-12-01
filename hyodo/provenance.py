"""Measurement provenance: which HyoDo code measured which target, from where.

A PASS proves nothing until you know what produced it. HyoDo's own local CLI
made that concrete on 2026-09-10: a virtualenv in one checkout resolved its
editable install to a *different* HyoDo checkout, so `hyodo check` measured
this repository's files with another repository's gate code. Both reported
`v4.19.0`. Nothing in the output distinguished them.

That failure has a shape worth naming. It is not a policy question — no rule
was violated and no authority was exceeded — so it does not belong on the
ALLOW/DENY/ASK/UNOBSERVED axis, which describes what an actor was permitted
to do. It is a question about whether a measurement is *valid at all*, and it
gets its own axis:

    policy      ALLOW / DENY / ASK / UNOBSERVED
    provenance  OBSERVED / MISMATCH / UNOBSERVED

The two are independent. A run can be fully permitted and still be measured by
the wrong code.

Relations
---------
The naive rule "package root != target root, therefore complain" is wrong, and
wrong in the direction that would make HyoDo useless: the normal, intended
shape of this tool is an installed HyoDo measuring somebody else's project.
The relation is classified first, and only self-measurement can mismatch:

``EXTERNAL_TARGET``
    The target is not a HyoDo checkout. This is ordinary use. Provenance is
    recorded and has no effect on any gate.
``SELF_SAME_CHECKOUT``
    HyoDo measuring itself with its own code.
``SELF_OTHER_CHECKOUT``
    HyoDo measuring itself with code from somewhere else. Never green.
``SOURCE_UNOBSERVED``
    Self-measurement where the sources cannot be compared. Recorded as
    unobserved, never silently green.

Version is deliberately absent from that decision. Two builds can carry the
same version string and different code — that is exactly how the original
accident stayed invisible. Equal versions never prove equal sources here.

Green needs the files themselves. Apart from the target directory measuring
itself, ``SELF_SAME_CHECKOUT`` is given only when the measuring package's
``hyodo/`` files equal the target's (the ``__pycache__/`` cache and OS or
editor litter aside). Location proves
nothing — a virtualenv inside the target, or a copy nested in it, is still
another tree — and git's answers can be wrong about content: index bits hide
edits from ``git status``, inherited variables relocate the repository, and a
different ``git`` on PATH can print anything. Commits are still recorded, and a
checkout's own commit (never an enclosing repository's) can prove two trees
*differ*; it never proves them equal.

Privacy
-------
An absolute path carries a username. `to_local_dict()` keeps paths, because a
developer reading their own terminal needs them. `to_portable_dict()` is what
travels: commit ids, install mode, relation, and salted-free digests of the
paths, so two receipts can still be compared for "same place or not" without
publishing anyone's home directory.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Literal

try:
    import tomllib  # pyright: ignore[reportMissingImports]
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib  # type: ignore[no-redef]  # pyright: ignore[reportMissingImports]

PROVENANCE_SCHEMA_VERSION = "hyodo.measurement-provenance/v1"

Relation = Literal[
    "EXTERNAL_TARGET",
    "SELF_SAME_CHECKOUT",
    "SELF_OTHER_CHECKOUT",
    "SOURCE_UNOBSERVED",
]
Validity = Literal["OBSERVED", "MISMATCH", "UNOBSERVED"]
InstallMode = Literal["editable", "wheel", "source", "unknown"]

#: Relation -> measurement validity. Kept as data so the mapping can be read
#: at a glance and asserted in one test rather than traced through branches.
_VALIDITY_BY_RELATION: dict[str, Validity] = {
    "EXTERNAL_TARGET": "OBSERVED",
    "SELF_SAME_CHECKOUT": "OBSERVED",
    "SELF_OTHER_CHECKOUT": "MISMATCH",
    "SOURCE_UNOBSERVED": "UNOBSERVED",
}

_GIT_TIMEOUT_SECONDS = 5

#: Variables that relocate the repository git reads (`git rev-parse
#: --local-env-vars`). Inherited from a caller, they override `git -C <root>`,
#: so the answer would describe some other repository than `root`.
_GIT_LOCATION_ENV = frozenset(
    {
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_CONFIG",
        "GIT_CONFIG_PARAMETERS",
        "GIT_CONFIG_COUNT",
        "GIT_OBJECT_DIRECTORY",
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_IMPLICIT_WORK_TREE",
        "GIT_GRAFT_FILE",
        "GIT_INDEX_FILE",
        "GIT_NO_REPLACE_OBJECTS",
        "GIT_REPLACE_REF_BASE",
        "GIT_PREFIX",
        "GIT_INTERNAL_SUPER_PREFIX",
        "GIT_SHALLOW_FILE",
        "GIT_COMMON_DIR",
    }
)


def clean_git_env() -> dict[str, str]:
    """Return a copy of ``os.environ`` stripped of git repository-relocation variables."""
    return {k: v for k, v in os.environ.items() if k not in _GIT_LOCATION_ENV}


def _run_git(root: Path, *args: str) -> str | None:
    """`git -C root <args>`, or None if git is absent or the call fails.

    An empty stdout is a real, successful result — `git status --porcelain`
    prints nothing for a clean tree — so it is returned as an empty string,
    distinct from None (git missing, non-zero exit, timeout, or OSError).
    Provenance must never be the reason a measurement crashes: every failure
    here degrades to "not observed", which the caller reports honestly.
    """
    if shutil.which("git") is None:
        return None
    try:
        completed = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT_SECONDS,
            check=False,
            env=clean_git_env(),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout.strip()


def git_commit(root: Path) -> str | None:
    """Full commit id of the checkout containing `root`, if it is one.

    Walks up to an enclosing repository. That is right for a measured target
    (a subdirectory is versioned by its repository) and wrong for measuring
    code, which uses `_own_checkout_commit` instead.
    """
    return _run_git(root, "rev-parse", "HEAD")


def _own_checkout_commit(root: Path) -> str | None:
    """Commit of `root` only when `root` is itself the top of a git checkout.

    `git rev-parse HEAD` walks upward until it finds any repository, so run
    inside a virtualenv or a vendored copy it answers with the HEAD of
    whatever project happens to contain that directory. That commit says
    nothing about the code at `root`, so it is not reported.
    """
    toplevel = _run_git(root, "rev-parse", "--show-toplevel")
    if not toplevel or not _same_directory(Path(toplevel), root):
        return None
    return git_commit(root)


#: Upper bound on files hashed per side; a larger tree is reported as
#: unobserved rather than making every check slow.
_MAX_SOURCE_FILES = 5000


#: Tool, cache, and OS paths that are never code. Named explicitly: any other
#: path, dotted or not, may be read by code and is compared.
_TOOLING_NAMES = frozenset(
    {
        "__pycache__",
        ".DS_Store",
        ".idea",
        ".vscode",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".hypothesis",
        ".tox",
        ".nox",
        ".coverage",
    }
)
#: Editor swap and backup files and merge rejects.
_LITTER_SUFFIXES = (".swp", ".swo", "~", ".orig", ".rej")
#: `.~lock.<name>#` is the lock file LibreOffice leaves beside an open document.
_LOCK_PREFIX = ".~lock."

#: Suffixes whose files are text, so CRLF and LF are the same content. Python
#: reads CRLF source as the same code; a `core.autocrlf` checkout must not look
#: different from an LF wheel. Anything else is compared byte for byte.
_TEXT_SUFFIXES = frozenset(
    {
        ".py",
        ".pyi",
        ".typed",
        ".txt",
        ".md",
        ".rst",
        ".json",
        ".toml",
        ".yaml",
        ".yml",
        ".cfg",
        ".ini",
        ".html",
        ".css",
        ".js",
        ".svg",
    }
)


def _is_not_source(relative: PurePosixPath) -> bool:
    """Bytecode cache, named tool and cache paths, and editor leftovers.

    A `.pyc` outside `__pycache__/` imports as a module on its own, so it is
    code and is compared.
    """
    return (
        any(part in _TOOLING_NAMES for part in relative.parts)
        or relative.name.endswith(_LITTER_SUFFIXES)
        or (relative.name.startswith(_LOCK_PREFIX) and relative.name.endswith("#"))
    )


def _normalized(relative: PurePosixPath, data: bytes) -> bytes:
    """CRLF → LF for text files only: a known text suffix whose bytes decode as UTF-8."""
    if relative.suffix not in _TEXT_SUFFIXES:
        return data
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return data
    return data.replace(b"\r\n", b"\n")


def _source_digests(package_dir: Path) -> dict[str, str] | None:
    """sha256 of every source file under `package_dir`, keyed by relative path.

    Paths are judged relative to the package, so a checkout that happens to
    live under a directory with a skipped name is still read. Skipped files:
    `_is_not_source`; line endings: `_normalized`. None when the tree cannot
    be read.
    """
    if not package_dir.is_dir():
        return None
    digests: dict[str, str] = {}

    def _raise_walk_error(error: OSError) -> None:
        raise error

    try:
        # Path.rglob() suppresses directory-scanning OSErrors on modern
        # Python, which can turn an unreadable source subtree into an
        # apparent set of missing files and therefore a false MISMATCH.
        # os.walk(onerror=...) lets us preserve the contract: if any source
        # subtree cannot be observed, equality/difference is UNOBSERVED.
        for directory, dirnames, filenames in os.walk(
            package_dir, topdown=True, onerror=_raise_walk_error
        ):
            current = Path(directory)
            # Named tooling/cache directories are deliberately outside the
            # source contract, so unreadability there is irrelevant.
            dirnames[:] = [
                name
                for name in dirnames
                if not _is_not_source(
                    PurePosixPath((current / name).relative_to(package_dir).as_posix())
                )
            ]
            for name in filenames:
                path = current / name
                relative = PurePosixPath(path.relative_to(package_dir).as_posix())
                if not path.is_file() or _is_not_source(relative):
                    continue
                if len(digests) >= _MAX_SOURCE_FILES:
                    return None
                digests[str(relative)] = hashlib.sha256(
                    _normalized(relative, path.read_bytes())
                ).hexdigest()
    except OSError:
        return None
    return digests


def _compare_sources(package_root: Path, target_root: Path) -> tuple[bool | None, str | None]:
    """Whether the measuring package's `hyodo/` files equal the target's, and the first difference.

    `package_root` is the directory that contains the `hyodo` package, as
    `_default_package_root()` returns it. Both trees are hashed once. Returns
    `(None, None)` when either side cannot be read, `(True, None)` when they
    match, and `(False, "<path> ...")` naming the first differing path.
    """
    installed = _source_digests(package_root / "hyodo")
    source = _source_digests(target_root / "hyodo")
    if not installed or source is None:
        return None, None
    for relative in sorted(installed.keys() | source.keys()):
        if relative not in installed:
            return False, f"hyodo/{relative} only in this checkout"
        if relative not in source:
            return False, f"hyodo/{relative} only in the measuring package"
        if installed[relative] != source[relative]:
            return False, f"hyodo/{relative} differs"
    return True, None


def _same_directory(first: Path, second: Path) -> bool:
    """One directory however it is spelled: symlinks, and case on macOS or Windows."""
    try:
        return first.samefile(second)
    except OSError:
        return first.resolve() == second.resolve()


def git_is_dirty(root: Path) -> bool | None:
    """True if the checkout has uncommitted changes; None if unobservable."""
    return _dirty_at(root, git_commit(root))


def _dirty_at(root: Path, commit: str | None) -> bool | None:
    """`git_is_dirty` for a root whose `git_commit` the caller already observed.

    The commit only answers "is this a checkout at all"; passing it in saves
    the second `git rev-parse HEAD` a caller that just ran it would pay.
    """
    if commit is None:
        return None
    status = _run_git(root, "status", "--porcelain")
    if status is None:
        return None
    return bool(status.strip())


#: CPython's bytecode cache: `<dir>/__pycache__/<module>.<tag>.pyc` (PEP 3147).
#: Running a Python gate (pytest, an import) writes it into a checkout that has
#: no `.gitignore`, so the first run of a passing gate used to read as "target
#: tree changed during the run". It is excluded from the pre/post comparison,
#: deliberately narrowly: only *untracked* `.pyc` files directly inside a
#: directory named `__pycache__`. CPython reads a file there only for a module
#: whose source sits next to that directory, so the cache is derived from
#: source the comparison still covers. A sourceless `.pyc` anywhere else is
#: importable on its own and stays measured input, as does any other file
#: inside `__pycache__` and any tracked file. Known limit: a gate that rewrites
#: an untracked cache file mid-run is not detected by this comparison.
BYTECODE_CACHE_GIT_EXCLUDE = "**/__pycache__/*.pyc"


def is_bytecode_cache(name: str) -> bool:
    """True when the repository-relative *name* is a `__pycache__/*.pyc` file."""
    parts = PurePosixPath(name).parts
    return len(parts) >= 2 and parts[-2] == "__pycache__" and parts[-1].endswith(".pyc")


def _porcelain_without_bytecode_cache(porcelain: str) -> str:
    """`git status --porcelain` minus untracked bytecode-cache entries.

    Untracked entries are `?? <path>`; git collapses a wholly untracked
    directory to `?? <dir>/`, so a collapsed `__pycache__/` line is dropped
    too. That cannot hide a non-cache file inside it: the untracked content
    digest still lists and hashes every such file individually.
    """
    kept = []
    for line in porcelain.splitlines():
        path = line[3:] if line.startswith("?? ") else None
        if path is not None and (
            is_bytecode_cache(path) or PurePosixPath(path).name == "__pycache__"
        ):
            continue
        kept.append(line)
    return "\n".join(kept)


def _untracked_content_digest(root: Path) -> str | None:
    """sha256 over the names and bytes of untracked, non-ignored files.

    None when git cannot answer or a file cannot be read. A tree that changes
    under the hash (a file vanishing mid-read) degrades to None rather than
    to a digest of half the tree.
    """
    toplevel = _run_git(root, "rev-parse", "--show-toplevel")
    if toplevel is None:
        return None
    listing = _run_git(
        root,
        "ls-files",
        "--others",
        "--exclude-standard",
        f"--exclude={BYTECODE_CACHE_GIT_EXCLUDE}",
        "-z",
    )
    if listing is None:
        return None
    names = sorted(name for name in listing.split("\0") if name)
    digest = hashlib.sha256()
    try:
        for name in names:
            digest.update(name.encode("utf-8"))
            digest.update(b"\0")
            with open(os.path.join(toplevel, name), "rb") as handle:
                for chunk in iter(lambda: handle.read(65536), b""):
                    digest.update(chunk)
            digest.update(b"\0")
    except OSError:
        return None
    return digest.hexdigest()


def target_content_fingerprint(root: Path) -> dict[str, str | None]:
    """Content identity of a measured tree, for pre/post-run comparison.

    A commit id plus a dirty boolean cannot see a file that was already dirty
    being edited again mid-run (True stays True, the commit never moves), so
    the fingerprint also hashes the full tracked diff and untracked bytes.
    mtime-only touches hash equal -- content, not timestamps, is compared.
    Untracked CPython bytecode caches are left out (`is_bytecode_cache`).
    Every field degrades to None (never raises) when git cannot answer; two
    fully-None fingerprints compare equal, preserving the old behavior for
    targets outside any repository.
    """
    diff = _run_git(root, "diff", "HEAD")
    porcelain = _run_git(root, "status", "--porcelain")
    return {
        "commit": git_commit(root),
        "porcelain": _porcelain_without_bytecode_cache(porcelain)
        if porcelain is not None
        else None,
        "diff_sha256": hashlib.sha256(diff.encode("utf-8")).hexdigest()
        if diff is not None
        else None,
        "untracked_sha256": _untracked_content_digest(root),
    }


def path_digest(value: Path | str | None) -> str | None:
    """Stable, non-reversing id for a filesystem path.

    Portable receipts need to answer "was this the same place?" without
    carrying `/Users/<name>/...` off the machine that produced them.
    """
    if value is None:
        return None
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:16]


def is_hyodo_checkout(root: Path) -> bool:
    """True when `root` is a source checkout of HyoDo itself.

    Deliberately narrow: a directory that merely contains a folder called
    `hyodo` is not a checkout, so an unrelated project cannot be misread as
    self-measurement and dragged onto the mismatch path.
    """
    if not (root / "hyodo" / "__init__.py").is_file():
        return False
    pyproject = root / "pyproject.toml"
    if not pyproject.is_file():
        return False
    # Read the name as TOML: `name="hyodo"` and `name = "HyoDo"` are the same
    # project, and a spelling this check did not expect used to move a HyoDo
    # target onto EXTERNAL_TARGET, the one relation green without comparison.
    # A project file that cannot be read or parsed next to a `hyodo` package
    # errs toward self-measurement, where green still needs evidence.
    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return True
    project = data.get("project")
    name = project.get("name") if isinstance(project, dict) else None
    if not isinstance(name, str):
        return True
    return re.sub(r"[-_.]+", "-", name).lower() == "hyodo"


def _detect_install_mode(package_root: Path | None) -> InstallMode:
    """editable / wheel / source, from where the imported package actually is."""
    if package_root is None:
        return "unknown"
    parts = {part.lower() for part in package_root.parts}
    if "site-packages" in parts or "dist-packages" in parts:
        return "wheel"
    if is_hyodo_checkout(package_root):
        # imported straight out of a checkout: either an editable install
        # pointing at it, or a plain `python -m hyodo` from the source tree
        return "editable" if _has_editable_marker() else "source"
    return "unknown"


def _has_editable_marker() -> bool:
    """True when this interpreter resolves `hyodo` through an editable install."""
    try:
        from importlib.metadata import Distribution, PackageNotFoundError
    except ImportError:  # pragma: no cover - importlib.metadata is stdlib
        return False
    try:
        direct_url = Distribution.from_name("hyodo").read_text("direct_url.json")
    except (PackageNotFoundError, OSError, ValueError):
        return False
    if not direct_url:
        return False
    return '"editable":true' in direct_url.replace(" ", "")


def _default_package_root() -> Path | None:
    """Directory that contains the imported `hyodo` package, if resolvable."""
    module = sys.modules.get(__name__)
    file = getattr(module, "__file__", None)
    if not file:
        return None
    return Path(file).resolve().parent.parent


@dataclass(frozen=True)
class MeasurementProvenance:
    """Who measured what, with which code, and whether that is even valid."""

    schema_version: str
    tool_name: str
    tool_version: str | None
    package_root: Path | None
    python_executable: str | None
    target_root: Path
    tool_commit: str | None
    target_commit: str | None
    tool_dirty: bool | None
    target_dirty: bool | None
    install_mode: InstallMode
    relation: Relation
    #: First differing `hyodo/` path when the files decided a mismatch. Shown
    #: in `summary()` only; receipts keep their pinned schema.
    content_difference: str | None = None

    @property
    def validity(self) -> Validity:
        """Whether this measurement is valid at all, on its own axis.

        Never ALLOW/DENY/ASK: those answer what an actor was permitted to do,
        which is a different question from whether the measuring code was the
        right code.
        """
        return _VALIDITY_BY_RELATION[self.relation]

    @property
    def is_green_allowed(self) -> bool:
        """False when a green verdict would be unsupported by its own origin."""
        return self.validity == "OBSERVED"

    def summary(self) -> str:
        """One line a person can act on, in the terminal they are already reading."""
        if self.relation == "EXTERNAL_TARGET":
            return f"measured by {self.tool_name} {self.tool_version or '?'} ({self.install_mode})"
        if self.relation == "SELF_SAME_CHECKOUT":
            return f"self-measured from this checkout ({self.install_mode})"
        if self.relation == "SELF_OTHER_CHECKOUT":
            if self.tool_commit is None:
                message = (
                    f"MEASUREMENT MISMATCH: target {_short(self.target_commit)} was measured by "
                    f"{self.tool_name} from {self.package_root} — installed package content "
                    "differs from this checkout's hyodo/ source"
                )
            elif self.tool_commit == self.target_commit:
                message = (
                    f"MEASUREMENT MISMATCH: commits match ({_short(self.target_commit)}) but "
                    f"the hyodo/ files of {self.package_root} differ from this checkout's — "
                    "edits git status does not show, or a git that does not describe these files"
                )
            else:
                message = (
                    f"MEASUREMENT MISMATCH: target {_short(self.target_commit)} was measured by "
                    f"{self.tool_name} from {self.package_root} at {_short(self.tool_commit)} — "
                    "same version string, different code"
                )
            if self.content_difference:
                message += f" (first difference: {self.content_difference})"
            return message
        return (
            "measurement source UNOBSERVED: cannot prove the measuring code matches this "
            f"checkout ({self.install_mode})"
        )

    def to_local_dict(self) -> dict[str, Any]:
        """Full detail, absolute paths included. For this machine only."""
        return {
            "schema_version": self.schema_version,
            "tool_name": self.tool_name,
            "tool_version": self.tool_version,
            "package_root": str(self.package_root) if self.package_root else None,
            "python_executable": self.python_executable,
            "target_root": str(self.target_root),
            "tool_commit": self.tool_commit,
            "target_commit": self.target_commit,
            "tool_dirty": self.tool_dirty,
            "target_dirty": self.target_dirty,
            "install_mode": self.install_mode,
            "relation": self.relation,
            "validity": self.validity,
        }

    def to_portable_dict(self) -> dict[str, Any]:
        """What may leave the machine: no absolute paths, no usernames."""
        return {
            "schema_version": self.schema_version,
            "tool_name": self.tool_name,
            "tool_version": self.tool_version,
            "package_root_digest": path_digest(self.package_root),
            "target_root_digest": path_digest(self.target_root),
            "python_version": ".".join(str(p) for p in sys.version_info[:3]),
            "tool_commit": self.tool_commit,
            "target_commit": self.target_commit,
            "tool_dirty": self.tool_dirty,
            "target_dirty": self.target_dirty,
            "install_mode": self.install_mode,
            "relation": self.relation,
            "validity": self.validity,
        }


def _short(commit: str | None) -> str:
    return commit[:8] if commit else "unknown"


def _relation_from_content(package_root: Path, target_root: Path) -> tuple[Relation, str | None]:
    """Same, other, or unobserved from the `hyodo/` files alone, with the first difference."""
    matches, difference = _compare_sources(package_root, target_root)
    if matches is None:
        return "SOURCE_UNOBSERVED", None
    return ("SELF_SAME_CHECKOUT", None) if matches else ("SELF_OTHER_CHECKOUT", difference)


def _is_hyodo_target(root: Path) -> bool:
    """Whether a measured target must be treated as HyoDo measuring itself.

    Wider than `is_hyodo_checkout` on purpose. EXTERNAL_TARGET is the one
    relation that is green without comparison, so a target holding the
    `hyodo` package whose project file is missing or not a file (a partial
    copy, an export that dropped metadata) stays on the evidence path. The
    measuring side keeps the narrow test: an installed copy in site-packages
    has no project file and must still be compared as an installed copy.
    """
    if is_hyodo_checkout(root):
        return True
    return (root / "hyodo" / "__init__.py").is_file() and not (root / "pyproject.toml").is_file()


def _classify(
    *,
    target_root: Path,
    package_root: Path | None,
    tool_commit: str | None,
    target_commit: str | None,
    tool_dirty: bool | None,
    target_dirty: bool | None,
) -> tuple[Relation, str | None]:
    """Relation between the measuring code and the measured target, and the first
    differing `hyodo/` path when the files decided a mismatch.

    Version is not an input. Two builds can share a version string and differ
    in every line of code, which is precisely how the original mismatch stayed
    invisible for hours.
    """
    if not _is_hyodo_target(target_root):
        return "EXTERNAL_TARGET", None
    if package_root is None:
        return "SOURCE_UNOBSERVED", None
    # Only the very same directory is the same code without comparison.
    if _same_directory(package_root, target_root):
        return "SELF_SAME_CHECKOUT", None
    if not is_hyodo_checkout(package_root):
        # An installed copy has no commit of its own and its location proves
        # nothing, so the files decide.
        return _relation_from_content(package_root, target_root)
    # Another checkout. Its own commit can prove the trees differ, and a
    # missing commit or a dirty tree means the commit cannot describe the code
    # that ran, so no claim is made. Equal commits and a clean status are
    # necessary but never sufficient: index bits (`--skip-worktree`) hide
    # edits from `git status` and a different `git` on PATH can print
    # anything, so the files decide here too.
    if tool_commit is None or target_commit is None:
        return "SOURCE_UNOBSERVED", None
    if tool_commit != target_commit:
        return "SELF_OTHER_CHECKOUT", None
    if tool_dirty or target_dirty:
        return "SOURCE_UNOBSERVED", None
    return _relation_from_content(package_root, target_root)


def resolve_provenance(
    target_root: Path,
    *,
    package_root: Path | None = None,
    tool_version: str | None = None,
    tool_name: str = "hyodo",
    python_executable: str | None = None,
) -> MeasurementProvenance:
    """Describe the current measurement's origin.

    Every argument can be supplied explicitly so the classification can be
    exercised against real directory layouts in tests instead of only against
    whatever this interpreter happens to be running.
    """
    target = Path(target_root).resolve()
    package = Path(package_root).resolve() if package_root is not None else _default_package_root()

    if tool_version is None:
        try:
            from hyodo import __version__ as _version

            tool_version = _version
        except (ImportError, AttributeError):  # pragma: no cover - defensive
            tool_version = None

    tool_commit = _own_checkout_commit(package) if package is not None else None
    # `_own_checkout_commit` returns `git_commit(package)` whenever it returns
    # a commit, so the dirty check reuses it instead of asking git again.
    tool_dirty = _dirty_at(package, tool_commit) if package is not None and tool_commit else None
    if package is not None and tool_commit and _same_directory(package, target):
        # The same directory gives the same answers to the same git commands;
        # ask once. Only facts from this call are reused, nothing is cached.
        target_commit, target_dirty = tool_commit, tool_dirty
    else:
        # Unlike the measuring package, a target inside a larger repository is
        # versioned by that repository, so its enclosing commit is its history.
        # Green never rests on it: equality is decided by `_compare_sources`.
        target_commit = git_commit(target)
        target_dirty = _dirty_at(target, target_commit)

    relation, content_difference = _classify(
        target_root=target,
        package_root=package,
        tool_commit=tool_commit,
        target_commit=target_commit,
        tool_dirty=tool_dirty,
        target_dirty=target_dirty,
    )

    return MeasurementProvenance(
        schema_version=PROVENANCE_SCHEMA_VERSION,
        tool_name=tool_name,
        tool_version=tool_version,
        package_root=package,
        python_executable=python_executable if python_executable is not None else sys.executable,
        target_root=target,
        tool_commit=tool_commit,
        target_commit=target_commit,
        tool_dirty=tool_dirty,
        target_dirty=target_dirty,
        install_mode=_detect_install_mode(package),
        relation=relation,
        content_difference=content_difference,
    )
