"""The hyodo.app Ignored Build Step builds unless it can prove nothing changed.

Vercel skips the build on exit 0 and builds on any other exit. The script
compares the pushed commit with the last successful deployment, so a release
commit that touches only VERSION or ROADMAP.md must still rebuild the site.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "site" / "scripts" / "vercel-ignore-build.sh"

pytestmark = pytest.mark.skipif(
    shutil.which("bash") is None or shutil.which("git") is None,
    reason="needs bash and git",
)


def _git(repo: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    return subprocess.run(
        ["git", *args], cwd=repo, env=env, check=True, capture_output=True, text=True
    ).stdout.strip()


def _commit(repo: Path, path: str, text: str) -> str:
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", f"change {path}")
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q")
    _commit(tmp_path, "VERSION", "1.0.0\n")
    _commit(tmp_path, "ROADMAP.md", "1.0.0 is the latest published release\n")
    _commit(tmp_path, "site/index.astro", "home\n")
    return tmp_path


def _run(repo: Path, previous: str | None) -> int:
    env = {k: v for k, v in os.environ.items() if k != "VERCEL_GIT_PREVIOUS_SHA"}
    if previous is not None:
        env["VERCEL_GIT_PREVIOUS_SHA"] = previous
    return subprocess.run(
        ["bash", str(SCRIPT)], cwd=repo / "site", env=env, capture_output=True, text=True
    ).returncode


def test_skips_only_when_no_site_input_changed_since_the_last_deploy(repo: Path) -> None:
    deployed = _git(repo, "rev-parse", "HEAD")
    _commit(repo, "hyodo/core.py", "x = 1\n")
    assert _run(repo, deployed) == 0


@pytest.mark.parametrize("path", ["VERSION", "ROADMAP.md", "site/index.astro"])
def test_builds_when_a_site_input_changed(repo: Path, path: str) -> None:
    deployed = _git(repo, "rev-parse", "HEAD")
    _commit(repo, path, "changed\n")
    assert _run(repo, deployed) == 1


def test_a_skipped_commit_in_between_does_not_hide_a_release_change(repo: Path) -> None:
    deployed = _git(repo, "rev-parse", "HEAD")
    _commit(repo, "VERSION", "1.0.1\n")  # its deployment was skipped or failed
    _commit(repo, "hyodo/core.py", "x = 2\n")  # HEAD^..HEAD alone shows no site input
    assert _run(repo, deployed) == 1


@pytest.mark.parametrize("previous", [None, "", "0" * 40, "not-a-sha"])
def test_builds_when_the_previous_deploy_is_unknown(repo: Path, previous: str | None) -> None:
    _commit(repo, "hyodo/core.py", "x = 3\n")
    assert _run(repo, previous) == 1
