from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

from scripts.release import check_roadmap_sync
from scripts.release.prepare_release import ReleasePrepError, prepare_release
from scripts.release.verify_release_chain import CHAIN_STEPS, ChainStep, render_receipt

HEADER = """# Changelog

All notable changes to HyoDo will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

"""

HISTORY = """## [4.11.0] - 2026-09-03

Previous release.

### Added

- Existing history must stay intact.
"""

PLUGIN_JSON = """{
  "name": "hyodo",
  "version": "{version}"
}
"""

SERVER_JSON = """{
  "name": "io.github.lofibrainwav/hyodo",
  "version": "{version}",
  "packages": [
    {"identifier": "hyodo", "version": "{version}"}
  ]
}
"""

MARKETPLACE_JSON = """{
  "name": "hyodo",
  "plugins": [
    {"name": "hyodo", "version": "{version}"}
  ]
}
"""

ROADMAP = """# HyoDo roadmap

## Current public baseline

HyoDo {version} is the latest published release after measured publication.

## Current release target

HyoDo {version} is the current release target.

### {version}

- Current release.

## Next candidates
"""


def sealed_release_note(version: str) -> str:
    """A release note whose chain receipt observed every step, as a sealed one does."""
    steps = [
        ChainStep(name=name, state="OBSERVED", evidence=f"run `{index + 1}`")
        for index, name in enumerate(CHAIN_STEPS)
    ]
    receipt = render_receipt(steps, measured_at="2026-09-03T00:00:00Z")
    return f"# HyoDo {version} Release Notes\n\n{receipt}"


def write_minimal_repo(root: Path, version: str = "4.11.0") -> None:
    (root / "hyodo").mkdir()
    (root / "docs" / "releases").mkdir(parents=True)
    (root / "VERSION").write_text(f"{version}\n")
    (root / "pyproject.toml").write_text(
        f"""[project]
name = "hyodo"
version = "{version}"
"""
    )
    (root / "hyodo" / "__init__.py").write_text(
        f"""from __future__ import annotations

__version__ = "{version}"
"""
    )
    (root / ".claude-plugin").mkdir()
    (root / ".claude-plugin" / "plugin.json").write_text(PLUGIN_JSON.replace("{version}", version))
    (root / "server.json").write_text(SERVER_JSON.replace("{version}", version))
    (root / ".claude-plugin" / "marketplace.json").write_text(
        MARKETPLACE_JSON.replace("{version}", version)
    )
    (root / "CHANGELOG.md").write_text(HEADER + HISTORY)
    (root / "ROADMAP.md").write_text(ROADMAP.format(version=version))
    # ROADMAP calls this version published, so it carries a sealed receipt.
    (root / "docs" / "releases" / f"{version}.md").write_text(sealed_release_note(version))


def test_prepare_release_updates_all_version_sources(tmp_path: Path) -> None:
    write_minimal_repo(tmp_path)

    prepare_release(tmp_path, "4.12.0", today="2026-09-05")

    assert (tmp_path / "VERSION").read_text() == "4.12.0\n"
    assert 'version = "4.12.0"' in (tmp_path / "pyproject.toml").read_text()
    assert '__version__ = "4.12.0"' in (tmp_path / "hyodo" / "__init__.py").read_text()
    assert (
        json.loads((tmp_path / ".claude-plugin" / "plugin.json").read_text())["version"] == "4.12.0"
    )
    server = json.loads((tmp_path / "server.json").read_text())
    assert server["version"] == "4.12.0"
    assert server["packages"][0]["version"] == "4.12.0"
    marketplace = json.loads((tmp_path / ".claude-plugin" / "marketplace.json").read_text())
    assert marketplace["plugins"][0]["version"] == "4.12.0"


def test_prepare_release_refuses_main_checkout(tmp_path: Path) -> None:
    write_minimal_repo(tmp_path)
    subprocess.run(
        ["git", "-C", str(tmp_path), "init", "-b", "main"],
        check=True,
        capture_output=True,
        text=True,
    )

    with pytest.raises(ReleasePrepError, match=r"release/\* branch"):
        prepare_release(tmp_path, "4.12.0", today="2026-09-05")


def test_prepare_release_updates_target_but_preserves_public_baseline(tmp_path: Path) -> None:
    write_minimal_repo(tmp_path)

    prepare_release(tmp_path, "4.12.0", today="2026-09-05")

    roadmap = (tmp_path / "ROADMAP.md").read_text()
    assert "HyoDo 4.11.0 is the latest published release" in roadmap
    assert (
        "HyoDo 4.12.0 is the current release target recorded by VERSION, not yet published."
        in " ".join(roadmap.split())
    )


def test_prepare_release_never_calls_the_new_target_published(tmp_path: Path) -> None:
    # After a release is sealed the target sentence says it "has been published".
    # Swapping only the version number used to claim that for the unpublished one.
    write_minimal_repo(tmp_path)
    roadmap_path = tmp_path / "ROADMAP.md"
    roadmap_path.write_text(
        roadmap_path.read_text().replace(
            "HyoDo 4.11.0 is the current release target.",
            "HyoDo 4.11.0 is the current release target recorded by VERSION and has\n"
            "been published. See the [release receipt](docs/releases/4.11.0.md).",
        )
    )

    prepare_release(tmp_path, "4.12.0", today="2026-09-05")

    roadmap = roadmap_path.read_text()
    assert "has\nbeen published" not in roadmap
    # The receipt link that followed the sealed sentence now points at the new
    # target's own (unmeasured) receipt, not at the previous release's.
    assert (
        "HyoDo 4.12.0 is the current release target recorded by VERSION, not yet published. "
        "See the [release receipt](docs/releases/4.12.0.md)." in " ".join(roadmap.split())
    )
    assert "docs/releases/4.11.0.md" not in roadmap
    assert "HyoDo 4.11.0 is the latest published release" in roadmap


def test_prepared_roadmap_passes_the_publication_evidence_check(tmp_path: Path) -> None:
    # End to end: preparing from a sealed roadmap must leave a roadmap that the
    # verifier accepts once the candidate entry is added, because it no longer
    # claims publication for a version whose receipt observed none.
    write_minimal_repo(tmp_path)
    roadmap_path = tmp_path / "ROADMAP.md"
    roadmap_path.write_text(
        roadmap_path.read_text().replace(
            "HyoDo 4.11.0 is the current release target.",
            "HyoDo 4.11.0 is the current release target recorded by VERSION and has\n"
            "been published. See the [release receipt](docs/releases/4.11.0.md).",
        )
    )
    assert check_roadmap_sync.main(argv=[], root=tmp_path) == 0

    prepare_release(tmp_path, "4.12.0", today="2026-09-05")
    roadmap_path.write_text(
        roadmap_path.read_text().replace(
            "## Next candidates", "### 4.12.0\n\n- Candidate.\n\n## Next candidates"
        )
    )

    assert check_roadmap_sync.main(argv=[], root=tmp_path) == 0


def test_prepare_release_inserts_changelog_section_after_header(tmp_path: Path) -> None:
    write_minimal_repo(tmp_path)

    prepare_release(tmp_path, "4.12.0", today="2026-09-05")

    changelog = (tmp_path / "CHANGELOG.md").read_text()
    assert changelog.startswith(HEADER + "## [4.12.0] - 2026-09-05\n")
    assert changelog.index("## [4.12.0]") < changelog.index("## [4.11.0]")


def test_prepare_release_preserves_existing_changelog_history(tmp_path: Path) -> None:
    write_minimal_repo(tmp_path)

    prepare_release(tmp_path, "4.12.0", today="2026-09-05")

    changelog = (tmp_path / "CHANGELOG.md").read_text()
    assert HISTORY in changelog
    assert "Existing history must stay intact." in changelog


def test_prepare_release_creates_release_notes_file(tmp_path: Path) -> None:
    write_minimal_repo(tmp_path)

    prepare_release(tmp_path, "4.12.0", today="2026-09-05")

    release_note = tmp_path / "docs" / "releases" / "4.12.0.md"
    assert release_note.exists()
    text = release_note.read_text()
    assert text.startswith("# HyoDo 4.12.0 Release Notes\n")
    assert "Signed verified tag" in text
    assert "PyPI provenance verified" in text
    assert "UNOBSERVED" in text
    assert "- [ ]" not in text


def test_prepare_release_refuses_duplicate_release_note(tmp_path: Path) -> None:
    write_minimal_repo(tmp_path)
    (tmp_path / "docs" / "releases" / "4.12.0.md").write_text("existing\n")

    with pytest.raises(ReleasePrepError, match="already exists"):
        prepare_release(tmp_path, "4.12.0", today="2026-09-05")


@pytest.mark.parametrize("bad_version", ["v4.12.0", "4.12", "4.12.0-dev", " 4.12.0"])
def test_prepare_release_requires_plain_semver_without_v_prefix(
    tmp_path: Path, bad_version: str
) -> None:
    write_minimal_repo(tmp_path)

    with pytest.raises(ReleasePrepError, match="plain semver"):
        prepare_release(tmp_path, bad_version, today="2026-09-05")


def test_prepare_release_refuses_duplicate_changelog_section(tmp_path: Path) -> None:
    write_minimal_repo(tmp_path)
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(HEADER + "## [4.12.0] - 2026-09-05\n\nExisting.\n\n" + HISTORY)

    with pytest.raises(ReleasePrepError, match="already contains"):
        prepare_release(tmp_path, "4.12.0", today="2026-09-05")


def test_prepare_release_fails_when_version_sources_are_already_divergent(tmp_path: Path) -> None:
    write_minimal_repo(tmp_path)
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "hyodo"\nversion = "4.10.0"\n')

    with pytest.raises(ReleasePrepError, match="version sources are not synchronized"):
        prepare_release(tmp_path, "4.12.0", today="2026-09-05")


def test_prepare_release_rejects_divergent_extended_version_source(tmp_path: Path) -> None:
    write_minimal_repo(tmp_path)
    (tmp_path / "server.json").write_text(SERVER_JSON.replace("{version}", "4.10.0"))

    with pytest.raises(ReleasePrepError, match="version sources are not synchronized"):
        prepare_release(tmp_path, "4.12.0", today="2026-09-05")


def test_prepare_release_refuses_missing_roadmap_target(tmp_path: Path) -> None:
    write_minimal_repo(tmp_path)
    (tmp_path / "ROADMAP.md").write_text("# HyoDo roadmap\n")

    with pytest.raises(ReleasePrepError, match="release target sentence not found"):
        prepare_release(tmp_path, "4.12.0", today="2026-09-05")


def test_prepare_release_refuses_stale_roadmap_target(tmp_path: Path) -> None:
    write_minimal_repo(tmp_path)
    roadmap = (
        (tmp_path / "ROADMAP.md")
        .read_text()
        .replace(
            "HyoDo 4.11.0 is the current release target.",
            "HyoDo 4.10.0 is the current release target.",
        )
    )
    (tmp_path / "ROADMAP.md").write_text(roadmap)

    with pytest.raises(ReleasePrepError, match=r"release target is 4\.10\.0"):
        prepare_release(tmp_path, "4.12.0", today="2026-09-05")


REPO_ROOT = Path(__file__).resolve().parents[1]
_MARKDOWNLINT_CONFIGS = (".markdownlint.json", ".markdownlint.jsonc")


def markdown_line_limit() -> int:
    """MD013's line length: the repo's markdownlint config if it sets one, else 80.

    80 is markdownlint's default, and CI lints ROADMAP.md with it.
    """
    for name in _MARKDOWNLINT_CONFIGS:
        path = REPO_ROOT / name
        if path.is_file():
            config = json.loads(path.read_text(encoding="utf-8"))
            rule = config.get("MD013", config.get("line-length"))
            if isinstance(rule, dict) and isinstance(rule.get("line_length"), int):
                return rule["line_length"]
            if rule is False:
                return 10**6
    return 80


def test_prepared_real_roadmap_keeps_markdown_line_length(tmp_path: Path) -> None:
    from scripts.release.check_roadmap_sync import target_version
    from scripts.release.prepare_release import _update_roadmap_target

    real = (REPO_ROOT / "ROADMAP.md").read_text()
    roadmap = tmp_path / "ROADMAP.md"
    roadmap.write_text(real)
    current = target_version(real)
    major, minor, patch = current.split(".")
    _update_roadmap_target(
        tmp_path, old_version=current, new_version=f"{major}.{minor}.{int(patch) + 1}"
    )

    limit = markdown_line_limit()
    too_long = [line for line in roadmap.read_text().splitlines() if len(line) > limit]
    already_long = [line for line in real.splitlines() if len(line) > limit]
    assert too_long == already_long


def test_prepare_refuses_a_target_sentence_without_an_end(tmp_path: Path) -> None:
    # The sentence end used to be searched for anywhere after the target, so a
    # missing period deleted text up to the next ". " in another section.
    write_minimal_repo(tmp_path)
    roadmap_path = tmp_path / "ROADMAP.md"
    original = roadmap_path.read_text().replace(
        "HyoDo 4.11.0 is the current release target.",
        "HyoDo 4.11.0 is the current release target\n\n## Note\n\nFoo bar. Baz.",
    )
    roadmap_path.write_text(original)

    with pytest.raises(ReleasePrepError, match="no sentence end"):
        prepare_release(tmp_path, "4.12.0", today="2026-09-05")
    assert roadmap_path.read_text() == original
    assert (tmp_path / "VERSION").read_text() == "4.11.0\n"


def test_prepare_rewrites_the_whole_sentence_past_an_abbreviation(tmp_path: Path) -> None:
    write_minimal_repo(tmp_path)
    roadmap_path = tmp_path / "ROADMAP.md"
    roadmap_path.write_text(
        roadmap_path.read_text().replace(
            "HyoDo 4.11.0 is the current release target.",
            "HyoDo 4.11.0 is the current release target (e.g. the sealed one) and has been "
            "published.",
        )
    )

    prepare_release(tmp_path, "4.12.0", today="2026-09-05")

    roadmap = " ".join(roadmap_path.read_text().split())
    assert "has been published" not in roadmap
    assert re.search(
        r"4\.12\.0 is the current release target recorded by VERSION, not yet", roadmap
    )


def test_prepare_release_inserts_roadmap_focus_entry(tmp_path: Path) -> None:
    write_minimal_repo(tmp_path)
    roadmap_path = tmp_path / "ROADMAP.md"
    roadmap_text = roadmap_path.read_text(encoding="utf-8")
    if "## Current focus" not in roadmap_text:
        roadmap_path.write_text(
            roadmap_text + "\n## Current focus\n\n### 4.11.0 (released 2026-09-03 UTC)\n",
            encoding="utf-8",
        )

    prepare_release(tmp_path, "4.12.0", today="2026-09-05")

    updated = roadmap_path.read_text(encoding="utf-8")
    assert check_roadmap_sync.has_release_entry(updated, "4.12.0")
    assert "### 4.12.0 (release target)" in updated


def test_prepare_release_syncs_uv_lock_hyodo_version(tmp_path: Path) -> None:
    write_minimal_repo(tmp_path)
    uv_lock = tmp_path / "uv.lock"
    uv_lock.write_text(
        '[[package]]\nname = "hyodo"\nversion = "4.11.0"\n\n'
        '[[package]]\nname = "other"\nversion = "4.11.0"\n',
        encoding="utf-8",
    )

    prepare_release(tmp_path, "4.12.0", today="2026-09-05")

    updated = uv_lock.read_text(encoding="utf-8")
    assert 'name = "hyodo"\nversion = "4.12.0"' in updated
    assert 'name = "other"\nversion = "4.11.0"' in updated
