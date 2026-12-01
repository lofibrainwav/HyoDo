from __future__ import annotations

import re
from pathlib import Path

import pytest

from scripts.release.check_roadmap_sync import (
    RoadmapSyncError,
    baseline_version,
    has_release_entry,
    main,
    publication_evidence_gap,
    target_claims_published,
    target_version,
    versions_claimed_published,
)
from scripts.release.prepare_release import _release_notes, _update_roadmap_target
from scripts.release.verify_release_chain import CHAIN_STEPS, ChainStep, render_receipt

REPO_ROOT = Path(__file__).resolve().parents[1]

ROADMAP = """# HyoDo roadmap

## Current public baseline

HyoDo {baseline} is the latest published release after the public measured run.

## Current release target

HyoDo {target} is the current release target.

### 4.18.0 (released 2026-09-10)

- something.

### {entry}

- something else.
"""


def sealed_receipt(version: str) -> str:
    """A release note whose chain receipt observed every step, as a sealed one does."""
    steps = [
        ChainStep(name=name, state="OBSERVED", evidence=f"run `{index + 1}`")
        for index, name in enumerate(CHAIN_STEPS)
    ]
    receipt = render_receipt(steps, measured_at="2026-09-10T00:00:00Z")
    return f"# HyoDo {version} Release Notes\n\n{receipt}"


def write_receipt(root: Path, version: str, text: str) -> None:
    releases = root / "docs" / "releases"
    releases.mkdir(parents=True, exist_ok=True)
    (releases / f"{version}.md").write_text(text)


def write_repo(root: Path, *, version: str, baseline: str, target: str, entry: str) -> None:
    (root / "VERSION").write_text(f"{version}\n")
    (root / "ROADMAP.md").write_text(ROADMAP.format(baseline=baseline, target=target, entry=entry))
    # The public baseline is a publication claim, so it carries its sealed receipt.
    write_receipt(root, baseline, sealed_receipt(baseline))


def test_the_real_roadmap_names_the_version_this_repo_targets() -> None:
    assert main(argv=[], root=REPO_ROOT) == 0


def test_published_baseline_may_lag_release_target(tmp_path: Path, capsys) -> None:
    write_repo(
        tmp_path,
        version="4.20.0",
        baseline="4.19.2",
        target="4.20.0",
        entry="4.20.0",
    )

    code = main(argv=[], root=tmp_path)

    assert code == 0
    out = capsys.readouterr().out
    assert "4.19.2" in out
    assert "4.20.0" in out


def test_stale_release_target_exits_one_and_names_both_versions(tmp_path: Path, capsys) -> None:
    write_repo(
        tmp_path,
        version="4.20.0",
        baseline="4.19.2",
        target="4.19.2",
        entry="4.20.0",
    )

    code = main(argv=[], root=tmp_path)

    err = capsys.readouterr().err
    assert code == 1
    assert "4.19.2" in err
    assert "4.20.0" in err


def test_public_baseline_cannot_be_newer_than_release_target(tmp_path: Path, capsys) -> None:
    write_repo(
        tmp_path,
        version="4.20.0",
        baseline="4.21.0",
        target="4.20.0",
        entry="4.20.0",
    )

    code = main(argv=[], root=tmp_path)

    assert code == 1
    assert "newer than release target" in capsys.readouterr().err


def test_missing_release_entry_exits_one(tmp_path: Path, capsys) -> None:
    write_repo(
        tmp_path,
        version="4.20.0",
        baseline="4.19.2",
        target="4.20.0",
        entry="4.19.2",
    )

    code = main(argv=[], root=tmp_path)

    err = capsys.readouterr().err
    assert code == 1
    assert "### 4.20.0" in err


def test_a_rewritten_baseline_sentence_fails_rather_than_passing_silently() -> None:
    with pytest.raises(RoadmapSyncError):
        baseline_version("# HyoDo roadmap\n\nWe ship good software.\n")


def test_a_rewritten_target_sentence_fails_rather_than_passing_silently() -> None:
    with pytest.raises(RoadmapSyncError):
        target_version("# HyoDo roadmap\n\nWe target good software.\n")


def test_missing_roadmap_exits_one(tmp_path: Path, capsys) -> None:
    (tmp_path / "VERSION").write_text("4.20.0\n")

    code = main(argv=[], root=tmp_path)

    assert code == 1
    assert "ROADMAP.md" in capsys.readouterr().err


def test_release_entry_match_is_anchored_not_a_prefix() -> None:
    assert has_release_entry("### 4.19.2 (released)", "4.19.2")
    assert has_release_entry("### 4.19.2", "4.19.2")
    assert not has_release_entry("### 4.19.20 (released)", "4.19.2")
    assert not has_release_entry("### 4.19.2-oops (released)", "4.19.2")
    assert not has_release_entry("### 4.19.2-rc.1 (released)", "4.19.2")


# --- a "published" claim needs a receipt that observed publication -------------


def test_baseline_without_a_receipt_exits_one(tmp_path: Path, capsys) -> None:
    write_repo(tmp_path, version="4.20.0", baseline="4.19.2", target="4.20.0", entry="4.20.0")
    (tmp_path / "docs" / "releases" / "4.19.2.md").unlink()

    code = main(argv=[], root=tmp_path)

    err = capsys.readouterr().err
    assert code == 1
    assert "4.19.2" in err
    assert "docs/releases/4.19.2.md" in err


def test_baseline_with_an_unmeasured_receipt_exits_one(tmp_path: Path, capsys) -> None:
    write_repo(tmp_path, version="4.20.0", baseline="4.19.2", target="4.20.0", entry="4.20.0")
    write_receipt(tmp_path, "4.19.2", _release_notes("4.19.2"))

    code = main(argv=[], root=tmp_path)

    err = capsys.readouterr().err
    assert code == 1
    assert "Release published" in err
    assert "PyPI publish" in err


def test_every_baseline_sentence_is_a_claim_not_only_the_first(tmp_path: Path, capsys) -> None:
    write_repo(tmp_path, version="4.20.0", baseline="4.19.2", target="4.20.0", entry="4.20.0")
    roadmap = tmp_path / "ROADMAP.md"
    roadmap.write_text(
        roadmap.read_text().replace(
            "## Current release target\n",
            "## Current release target\n\nHyoDo 4.20.0 is the latest published release.\n",
        )
    )
    write_receipt(tmp_path, "4.20.0", _release_notes("4.20.0"))

    code = main(argv=[], root=tmp_path)

    err = capsys.readouterr().err
    assert code == 1
    assert "4.20.0" in err


def test_target_worded_as_published_without_observed_receipt_exits_one(
    tmp_path: Path, capsys
) -> None:
    write_repo(tmp_path, version="4.20.0", baseline="4.19.2", target="4.20.0", entry="4.20.0")
    roadmap = tmp_path / "ROADMAP.md"
    roadmap.write_text(
        roadmap.read_text().replace(
            "HyoDo 4.20.0 is the current release target.",
            "HyoDo 4.20.0 is the current release target recorded by VERSION and has\n"
            "been published.",
        )
    )
    write_receipt(tmp_path, "4.20.0", _release_notes("4.20.0"))

    code = main(argv=[], root=tmp_path)

    err = capsys.readouterr().err
    assert code == 1
    assert "4.20.0" in err
    assert "Release published" in err


def test_target_worded_as_not_yet_published_passes_with_unmeasured_receipt(
    tmp_path: Path,
) -> None:
    write_repo(tmp_path, version="4.20.0", baseline="4.19.2", target="4.20.0", entry="4.20.0")
    roadmap = tmp_path / "ROADMAP.md"
    roadmap.write_text(
        roadmap.read_text().replace(
            "HyoDo 4.20.0 is the current release target.",
            "HyoDo 4.20.0 is the current release target recorded by VERSION, not yet published.",
        )
    )
    write_receipt(tmp_path, "4.20.0", _release_notes("4.20.0"))

    assert main(argv=[], root=tmp_path) == 0


def test_an_observed_line_without_evidence_is_not_publication_evidence(tmp_path: Path) -> None:
    sealed = sealed_receipt("4.19.2")
    bare = "\n".join(
        "- OBSERVED — Release published."
        if line.startswith("- OBSERVED — Release published")
        else line
        for line in sealed.splitlines()
    )
    write_receipt(tmp_path, "4.19.2", bare)

    gap = publication_evidence_gap(tmp_path, "4.19.2")

    assert gap is not None
    assert "Release published" in gap
    write_receipt(tmp_path, "4.19.2", sealed)
    assert publication_evidence_gap(tmp_path, "4.19.2") is None


@pytest.mark.parametrize(
    ("sentence", "claims"),
    [
        ("HyoDo 1.2.3 is the current release target.", False),
        (
            "HyoDo 1.2.3 is the current release target recorded by VERSION, not yet published.",
            False,
        ),
        ("HyoDo 1.2.3 is the current release target and is unpublished.", False),
        (
            "HyoDo 1.2.3 is the current release target recorded by VERSION and has\nbeen published.",
            True,
        ),
        ("HyoDo 1.2.3 is the current release target and was published today.", True),
        ("HyoDo 1.2.3 is the current release target and has not been published.", False),
        ("HyoDo 1.2.3 is the current release target and has not yet been published.", False),
        ("HyoDo 1.2.3 is the current release target and was never published.", False),
        ("HyoDo 1.2.3 is the current release target and isn't published.", False),
        ("HyoDo 1.2.3 is the current release target and Has Been Published.", True),
        (
            "HyoDo 1.2.3 is the current release target (e.g. a patch) and has been published.",
            True,
        ),
        (
            "HyoDo 1.2.3 is the current release target (i.e. VERSION) and was published.",
            True,
        ),
    ],
)
def test_target_claims_published_reads_the_whole_sentence(sentence: str, claims: bool) -> None:
    assert target_claims_published(f"# Roadmap\n\n{sentence} Next sentence published.\n") is claims


def test_claimed_versions_are_every_baseline_and_a_published_target() -> None:
    text = (
        "HyoDo 1.0.0 is the latest published release.\n"
        "HyoDo 1.0.1 is the latest published release.\n"
        "HyoDo 1.1.0 is the current release target and has been published.\n"
    )
    assert versions_claimed_published(text) == ["1.0.0", "1.0.1", "1.1.0"]


def test_claimed_versions_are_listed_once_and_matched_case_insensitively() -> None:
    text = (
        "HyoDo 1.0.0 is the latest published release.\n"
        "HyoDo 1.0.0 is the Latest Published Release.\n"
        "HyoDo 1.0.0 is the current release target and has been published.\n"
    )
    assert versions_claimed_published(text) == ["1.0.0"]
    mixed_case = (
        "HyoDo 2.0.0 is the Latest Published Release.\nHyoDo 2.0.1 is the current release target.\n"
    )
    assert versions_claimed_published(mixed_case) == ["2.0.0"]


def test_a_repeated_claim_is_reported_once(tmp_path: Path, capsys) -> None:
    write_repo(tmp_path, version="4.20.0", baseline="4.19.2", target="4.20.0", entry="4.20.0")
    roadmap = tmp_path / "ROADMAP.md"
    roadmap.write_text(
        roadmap.read_text().replace(
            "## Current release target\n",
            "## Current release target\n\nHyoDo 4.19.2 is the latest published release.\n",
        )
    )
    (tmp_path / "docs" / "releases" / "4.19.2.md").unlink()

    assert main(argv=[], root=tmp_path) == 1
    assert capsys.readouterr().err.count("calls 4.19.2 published") == 1


def test_a_target_sentence_without_an_end_fails_closed(tmp_path: Path, capsys) -> None:
    # Searching past the paragraph would borrow the end of an unrelated
    # sentence; a missing period is a malformed roadmap, not a pass.
    text = "HyoDo 1.2.3 is the current release target\n\n## Next\n\nFoo was published. Bar.\n"
    with pytest.raises(RoadmapSyncError, match="no sentence end"):
        target_claims_published(text)

    write_repo(tmp_path, version="4.20.0", baseline="4.19.2", target="4.20.0", entry="4.20.0")
    roadmap = tmp_path / "ROADMAP.md"
    roadmap.write_text(
        roadmap.read_text().replace(
            "HyoDo 4.20.0 is the current release target.",
            "HyoDo 4.20.0 is the current release target",
        )
    )
    assert main(argv=[], root=tmp_path) == 1
    assert "no sentence end" in capsys.readouterr().err


def _next_patch(version: str) -> str:
    major, minor, patch = version.split(".")
    return f"{major}.{minor}.{int(patch) + 1}"


def _flat(text: str) -> str:
    return " ".join(text.split())


def _simulate_prepared_next_release(tmp_path: Path) -> tuple[str, Path]:
    """Prepare the next patch on a copy of the real ROADMAP with the real helper.

    Nothing here assumes VERSION is already published: between preparation
    and the receipt seal, the target is ahead of the public baseline. The
    receipts copied are those of every version the real roadmap calls
    published, which is exactly what the check needs. The candidate entry is
    added by hand, as the release checklist asks.
    """
    current = target_version((REPO_ROOT / "ROADMAP.md").read_text())
    nxt = _next_patch(current)
    roadmap = tmp_path / "ROADMAP.md"
    roadmap.write_text((REPO_ROOT / "ROADMAP.md").read_text())
    _update_roadmap_target(tmp_path, old_version=current, new_version=nxt)
    text = roadmap.read_text()
    first_entry = text.index("\n### ")
    roadmap.write_text(
        text[:first_entry]
        + f"\n### {nxt} (prepared)\n\n- Release preparation.\n"
        + text[first_entry:]
    )
    (tmp_path / "VERSION").write_text(f"{nxt}\n")
    for published in versions_claimed_published(roadmap.read_text()):
        write_receipt(
            tmp_path,
            published,
            (REPO_ROOT / "docs" / "releases" / f"{published}.md").read_text(),
        )
    write_receipt(tmp_path, nxt, _release_notes(nxt))
    return nxt, roadmap


def test_a_prepared_next_release_passes_the_real_roadmap_check(tmp_path: Path) -> None:
    nxt, roadmap = _simulate_prepared_next_release(tmp_path)

    assert (
        f"HyoDo {nxt} is the current release target recorded by VERSION, not yet published."
        in _flat(roadmap.read_text())
    )
    assert main(argv=[], root=tmp_path) == 0


def test_a_prepared_next_release_worded_as_published_is_rejected(tmp_path: Path, capsys) -> None:
    nxt, roadmap = _simulate_prepared_next_release(tmp_path)
    reworded = re.sub(
        r"recorded by VERSION,\s+not\s+yet\s+published\.",
        "recorded by VERSION and has\nbeen published.",
        roadmap.read_text(),
        count=1,
    )
    assert "has\nbeen published" in reworded
    roadmap.write_text(reworded)

    code = main(argv=[], root=tmp_path)

    err = capsys.readouterr().err
    assert code == 1
    assert f"calls {nxt} published" in err


def test_a_prepared_next_release_claimed_as_the_baseline_is_rejected(
    tmp_path: Path, capsys
) -> None:
    nxt, roadmap = _simulate_prepared_next_release(tmp_path)
    # Only the last baseline sentence changes; the first one still names the
    # sealed release, so a check that reads only the first match passes this.
    text = roadmap.read_text()
    last = list(re.finditer(r"(\d+\.\d+\.\d+)\s+is the latest published release", text))[-1]
    roadmap.write_text(text[: last.start(1)] + nxt + text[last.end(1) :])

    code = main(argv=[], root=tmp_path)

    err = capsys.readouterr().err
    assert code == 1
    assert f"calls {nxt} published" in err
