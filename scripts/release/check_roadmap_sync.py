#!/usr/bin/env python3
"""Check ROADMAP release-target truth without rewriting published history.

``check_version_sync`` covers the six sources that carry a version as a
field. ROADMAP.md carries two different prose facts and they must stay separate:

1. the latest version actually published to users; and
2. the version this source tree is currently preparing to release.

A release candidate may legitimately have ``VERSION=4.20.0`` while the latest
published package is still ``4.19.2``. Treating those as one value makes release
preparation publish a false claim before any tag, GitHub Release, or PyPI
receipt exists.

This check therefore asks four questions:

1. does the roadmap state a parseable public baseline?
2. does the roadmap's current release target match ``VERSION``?
3. is there a release entry for that target?
4. does every version the roadmap calls published have a release receipt
   that observed publication?

The public baseline may lag the release target, but it may not be newer than the
target. Every missing or rewritten sentence fails closed.

Question 4 exists because prose can say "published" before anything was. After
4.23.0 was sealed its target sentence read "... and has been published", and
preparing the next version swapped only the number, so the unpublished version
inherited the claim. The evidence is the one ``verify_release_chain`` already
writes: ``docs/releases/<version>.md`` must record ``Release published`` and
``PyPI publish`` as ``OBSERVED`` with the identifier that was read back.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

try:
    from scripts.release.verify_release_chain import parse_receipt
except ModuleNotFoundError:  # pragma: no cover - direct script execution path
    from verify_release_chain import parse_receipt

ROOT = Path(__file__).resolve().parent.parent.parent

BASELINE_RE = re.compile(r"(\d+\.\d+\.\d+)\s+is the latest published release", re.IGNORECASE)
TARGET_RE = re.compile(r"(\d+\.\d+\.\d+)\s+is the current release target")
# A period followed by whitespace or the end of the text ends a sentence,
# except after the abbreviations "e.g." and "i.e.".
SENTENCE_END_RE = re.compile(r"(?<!\be\.g)(?<!\bi\.e)\.(?=\s|$)", re.IGNORECASE)
PARAGRAPH_END_RE = re.compile(r"\n[ \t]*\n")
# Honest negatives are statements that the version is *not* published:
# "not published", "not yet published", "has not been published",
# "has not yet been published", "never published", "isn't published".
NEGATED_PUBLISHED_RE = re.compile(
    r"(?:\bnot|\bnever|n't)(?:\s+yet)?(?:\s+been)?\s+published\b", re.IGNORECASE
)
PUBLISHED_WORD_RE = re.compile(r"\bpublished\b", re.IGNORECASE)

#: Receipt steps that must be OBSERVED before prose may call a version
#: published: the GitHub Release left draft, and PyPI accepted the upload.
PUBLICATION_STEPS: tuple[str, ...] = ("Release published", "PyPI publish")


class RoadmapSyncError(Exception):
    """Raised when ROADMAP.md cannot be read or required state is missing."""


def read_roadmap(root: Path = ROOT) -> str:
    path = root / "ROADMAP.md"
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise RoadmapSyncError(f"ROADMAP.md unreadable at {path}") from exc


def read_version(root: Path = ROOT) -> str:
    path = root / "VERSION"
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise RoadmapSyncError(f"VERSION unreadable at {path}") from exc


def _matched_version(text: str, pattern: re.Pattern[str], label: str) -> str:
    match = pattern.search(text)
    if not match:
        raise RoadmapSyncError(
            f"ROADMAP.md states no {label}: expected a sentence matching {pattern.pattern!r}"
        )
    return match.group(1)


def baseline_version(text: str) -> str:
    """The version ROADMAP.md calls the latest actually published release."""
    return _matched_version(text, BASELINE_RE, "public baseline")


def target_version(text: str) -> str:
    """The version ROADMAP.md says the source tree is preparing to release."""
    return _matched_version(text, TARGET_RE, "release target")


def sentence_end(text: str, start: int) -> int:
    """Index just past the sentence that runs from *start*, within its paragraph.

    The search stops at the first blank line: a sentence that has no period
    before its paragraph ends is malformed, and borrowing the next period from
    another section would misread (or, for a writer, delete) unrelated text.
    """
    paragraph = PARAGRAPH_END_RE.search(text, start)
    limit = paragraph.start() if paragraph else len(text)
    end = SENTENCE_END_RE.search(text, start, limit)
    if not end:
        raise RoadmapSyncError(
            "ROADMAP.md: the current release target sentence has no sentence end "
            "(a period) before its paragraph ends"
        )
    return end.end()


def target_sentence(text: str) -> str:
    """The whole current-release-target sentence, which may wrap across lines."""
    match = TARGET_RE.search(text)
    if not match:
        raise RoadmapSyncError(
            f"ROADMAP.md states no release target: expected a sentence matching "
            f"{TARGET_RE.pattern!r}"
        )
    return text[match.start() : sentence_end(text, match.end())]


def target_claims_published(text: str) -> bool:
    """True when the target sentence uses the word "published" (any case).

    Only honest negatives are exempt: "not published", "not yet published",
    "has not (yet) been published", "never published", "isn't published".
    Every other use of the word counts as a claim, so the check stays strict.
    """
    sentence = NEGATED_PUBLISHED_RE.sub("", " ".join(target_sentence(text).split()))
    return PUBLISHED_WORD_RE.search(sentence) is not None


def versions_claimed_published(text: str) -> list[str]:
    """Every version ROADMAP.md calls published, once each, in order of appearance.

    Each baseline sentence is a claim, not only the first one: a second copy
    further down the page is read by people just the same.
    """
    claimed = [match.group(1) for match in BASELINE_RE.finditer(text)]
    if target_claims_published(text):
        claimed.append(target_version(text))
    return list(dict.fromkeys(claimed))


def publication_evidence_gap(root: Path, version: str) -> str | None:
    """Why *version* may not be called published yet, or None when it may.

    An OBSERVED line without the identifier that was read back is a tick, not
    evidence, so it does not count.
    """
    relative = f"docs/releases/{version}.md"
    note = root / relative
    try:
        document = note.read_text(encoding="utf-8")
    except OSError:
        return f"no release receipt at {relative}"
    steps = parse_receipt(document)
    missing = [
        name
        for name in PUBLICATION_STEPS
        if not (
            (step := steps.get(name)) and step.state == "OBSERVED" and (step.evidence or "").strip()
        )
    ]
    if missing:
        return f"{relative} does not record {' and '.join(missing)} as OBSERVED with evidence"
    return None


def _semver_tuple(version: str) -> tuple[int, int, int]:
    try:
        major, minor, patch = version.split(".")
        return int(major), int(minor), int(patch)
    except (ValueError, TypeError) as exc:
        raise RoadmapSyncError(f"invalid roadmap semver: {version!r}") from exc


def has_release_entry(text: str, version: str) -> bool:
    """True when ROADMAP.md carries a ``### <version>`` release section."""
    return re.search(rf"^### {re.escape(version)}(?=\s|$)", text, re.MULTILINE) is not None


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    argv = sys.argv[1:] if argv is None else argv

    try:
        text = read_roadmap(root)
        source_version = read_version(root)
        published = baseline_version(text)
        target = target_version(text)
    except RoadmapSyncError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    ok = True
    if target != source_version:
        print(
            f"ERROR: ROADMAP.md calls {target} the current release target, "
            f"but VERSION is {source_version}",
            file=sys.stderr,
        )
        ok = False

    try:
        if _semver_tuple(published) > _semver_tuple(target):
            print(
                f"ERROR: public baseline {published} is newer than release target {target}",
                file=sys.stderr,
            )
            ok = False
    except RoadmapSyncError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        ok = False

    if not has_release_entry(text, source_version):
        print(
            f"ERROR: ROADMAP.md has no '### {source_version}' release entry",
            file=sys.stderr,
        )
        ok = False

    try:
        claimed = versions_claimed_published(text)
    except RoadmapSyncError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        claimed = []
        ok = False
    for version in claimed:
        gap = publication_evidence_gap(root, version)
        if gap:
            print(f"ERROR: ROADMAP.md calls {version} published, but {gap}", file=sys.stderr)
            ok = False

    if ok:
        print(
            f"OK: ROADMAP.md public baseline {published}; "
            f"release target and entry both name {source_version}"
        )

    return 0 if ok else 1


if __name__ == "__main__":  # pragma: no cover - script entry point
    raise SystemExit(main())
