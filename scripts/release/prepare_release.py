from __future__ import annotations

import argparse
import re
import subprocess
import textwrap
from datetime import date
from pathlib import Path

try:
    from scripts.release.check_roadmap_sync import RoadmapSyncError, sentence_end
    from scripts.release.verify_release_chain import CHAIN_STEPS, ChainStep, render_receipt
    from scripts.release.version_sources import (
        VersionSourceUpdateError,
        synchronized_version,
        update_version_sources,
    )
except ModuleNotFoundError:  # pragma: no cover - direct script execution path
    from check_roadmap_sync import RoadmapSyncError, sentence_end
    from verify_release_chain import CHAIN_STEPS, ChainStep, render_receipt
    from version_sources import (
        VersionSourceUpdateError,
        synchronized_version,
        update_version_sources,
    )

VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
ROADMAP_TARGET_RE = re.compile(
    r"(?m)^HyoDo (?P<version>\d+\.\d+\.\d+) is the current release target\b"
)
#: A "See the [release receipt](...)." sentence right after the target sentence,
#: on the same line or the next one (never across a blank line).
LINK_SENTENCE_RE = re.compile(r"(?:[ \t]+|[ \t]*\n[ \t]*)See the \[release receipt\]\([^)\n]*\)\.")
#: markdownlint's default MD013 line length; the repository has no override and
#: CI lints ROADMAP.md with it.
MARKDOWN_LINE_LIMIT = 80
CHANGELOG_HEADER_END = (
    "and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).\n\n"
)


class ReleasePrepError(RuntimeError):
    """Raised when release preparation would be unsafe or ambiguous."""


def _require_release_branch(root: Path) -> None:
    """Refuse release preparation on canonical or detached checkouts."""
    if not (root / ".git").exists():
        return

    result = subprocess.run(
        ["git", "-C", str(root), "symbolic-ref", "--quiet", "--short", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    branch = result.stdout.strip()
    if result.returncode != 0 or not branch:
        raise ReleasePrepError(
            "release preparation requires a named release/* branch, not detached HEAD"
        )
    if not branch.startswith("release/"):
        raise ReleasePrepError(
            f"release preparation must run from a release/* branch, not {branch!r}"
        )


def _release_section(version: str, today: str) -> str:
    return f"""## [{version}] - {today}

Release preparation.

### Added

- TODO: summarize added behavior.

### Changed

- TODO: summarize changed behavior.

### Fixed

- TODO: summarize fixed behavior.

### Evidence

- TODO: attach release receipt evidence.

"""


def _unmeasured_receipt() -> str:
    """A receipt written before the chain runs says UNOBSERVED, never "not done".

    An unchecked box asserts the step did not happen, so it is false from the
    moment the release succeeds and nothing brings a writer back to it --
    which is exactly how 4.19.1 shipped claiming a chain it had completed.
    """
    steps = [ChainStep(name=name, state="UNOBSERVED", evidence=None) for name in CHAIN_STEPS]
    return render_receipt(steps, measured_at=None)


def _release_notes(version: str) -> str:
    return f"""# HyoDo {version} Release Notes

## Intent

TODO: describe release intent.

{_unmeasured_receipt()}"""


def _update_roadmap_target(root: Path, *, old_version: str, new_version: str) -> None:
    roadmap = root / "ROADMAP.md"
    try:
        text = roadmap.read_text(encoding="utf-8")
    except OSError as exc:
        raise ReleasePrepError(f"ROADMAP.md unreadable at {roadmap}") from exc

    match = ROADMAP_TARGET_RE.search(text)
    if not match:
        raise ReleasePrepError("ROADMAP.md: current release target sentence not found")
    current = match.group("version")
    if current != old_version:
        raise ReleasePrepError(
            f"ROADMAP.md release target is {current}, but synchronized VERSION is {old_version}"
        )

    # Rewrite the whole target sentence, not only its version number: after a
    # release is sealed the sentence says the target "has been published", and
    # swapping in the new version would claim the same for an unpublished one.
    # The sentence end is searched for only within its paragraph; without one
    # the roadmap is refused rather than cut at another section's period.
    try:
        end = sentence_end(text, match.end())
    except RoadmapSyncError as exc:
        raise ReleasePrepError(str(exc)) from exc
    sentence = (
        f"HyoDo {new_version} is the current release target recorded by VERSION, not yet published."
    )
    # A receipt link that followed the sealed sentence named the previous
    # release's receipt; beside the new target it would read as the target's own.
    # Point it at the release note this preparation creates, whose chain is
    # UNOBSERVED until verify_release_chain measures it.
    rest = text[end:]
    old_link = f"(docs/releases/{old_version}.md)"
    link_sentence = LINK_SENTENCE_RE.match(rest)
    if link_sentence and old_link in link_sentence.group():
        linked = (
            link_sentence.group().strip().replace(old_link, f"(docs/releases/{new_version}.md)")
        )
        rest = " " + linked + rest[link_sentence.end() :]
    # Re-wrap the rewritten line(s) so ROADMAP.md stays within markdownlint's
    # MD013 limit, which CI enforces on it.
    line_rest, newline, after = rest.partition("\n")
    chunk = f"{sentence} {line_rest.strip()}" if line_rest.strip() else sentence
    wrapped = textwrap.fill(
        chunk, width=MARKDOWN_LINE_LIMIT, break_long_words=False, break_on_hyphens=False
    )
    updated = text[: match.start()] + wrapped + newline + after
    focus_marker = "## Current focus\n\n"
    focus_heading = f"### {new_version} ("
    if focus_marker in updated and focus_heading not in updated:
        stub = (
            f"### {new_version} (release target)\n\n"
            "TODO: summarize release focus.\n\n"
        )
        updated = updated.replace(focus_marker, focus_marker + stub, 1)
    roadmap.write_text(updated, encoding="utf-8")


def prepare_release(root: Path, version: str, *, today: str | None = None) -> None:
    if not VERSION_RE.fullmatch(version):
        raise ReleasePrepError("version must be plain semver like 4.12.1, without a v prefix")

    root = root.resolve()
    _require_release_branch(root)
    changelog = root / "CHANGELOG.md"
    release_note = root / "docs" / "releases" / f"{version}.md"
    release_date = today or date.today().isoformat()

    if release_note.exists():
        raise ReleasePrepError(f"{release_note} already exists")

    try:
        old_version = synchronized_version(root)
    except VersionSourceUpdateError as exc:
        raise ReleasePrepError(str(exc)) from exc
    if old_version == version:
        raise ReleasePrepError(f"VERSION is already {version}")

    changelog_text = changelog.read_text()
    marker = f"## [{version}]"
    if marker in changelog_text:
        raise ReleasePrepError(f"CHANGELOG.md already contains {marker}")
    if CHANGELOG_HEADER_END not in changelog_text:
        raise ReleasePrepError("CHANGELOG.md: expected changelog header marker not found")

    # Validate and update the source release target before changing VERSION.
    # The latest published baseline is intentionally untouched until the
    # publication chain is measured.
    _update_roadmap_target(root, old_version=old_version, new_version=version)

    try:
        update_version_sources(root, version)
    except VersionSourceUpdateError as exc:
        raise ReleasePrepError(str(exc)) from exc
    uv_lock = root / "uv.lock"
    if uv_lock.is_file():
        lock_text = uv_lock.read_text(encoding="utf-8")
        old_pkg = f'name = "hyodo"\nversion = "{old_version}"'
        new_pkg = f'name = "hyodo"\nversion = "{version}"'
        if old_pkg in lock_text:
            uv_lock.write_text(lock_text.replace(old_pkg, new_pkg, 1), encoding="utf-8")

    changelog.write_text(
        changelog_text.replace(
            CHANGELOG_HEADER_END, CHANGELOG_HEADER_END + _release_section(version, release_date), 1
        )
    )
    release_note.parent.mkdir(parents=True, exist_ok=True)
    release_note.write_text(_release_notes(version))


def main() -> None:
    parser = argparse.ArgumentParser(description="Prepare a HyoDo release candidate.")
    parser.add_argument("version", help="Plain semver version, for example 4.12.1")
    parser.add_argument("--root", default=".", help="Repository root to update")
    args = parser.parse_args()
    try:
        prepare_release(Path(args.root), args.version)
    except ReleasePrepError as exc:
        raise SystemExit(str(exc)) from exc


if __name__ == "__main__":
    main()
