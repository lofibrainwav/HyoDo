import hashlib
import json
from pathlib import Path

from hyodo.independent_verifier import verify_exact_candidate
from hyodo.nameplate import build_nameplate

SHA = "a" * 40
WHEN = "2026-09-18T06:00:00+00:00"


def _plate(**overrides: object) -> dict[str, object]:
    values: dict[str, object] = {
        "actor_id": "verifier-seat-01",
        "role": "verifier",
        "repo": "example/HyoDo",
        "exact_artifact_sha": SHA,
        "observed_at": WHEN,
        "runtime": {
            "host": "isolated",
            "provider": "observed",
            "model": "observed",
            "mode": "read-only",
            "session_id": "fresh-01",
            "github_actor": "UNOBSERVED",
            "actor_id": "verifier-seat-01",
        },
    }
    values.update(overrides)
    runtime = dict(values["runtime"])
    runtime["actor_id"] = values["actor_id"]
    return build_nameplate(
        actor_id=values["actor_id"],
        role=values["role"],
        repo=values["repo"],
        exact_artifact_sha=values["exact_artifact_sha"],
        observed_at=values["observed_at"],
        runtime=runtime,
    )


def _repo(tmp_path: Path) -> None:
    import subprocess

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(
        ["git", "-C", str(tmp_path), "config", "user.email", "test@example.invalid"], check=True
    )
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.name", "test"], check=True)
    (tmp_path / "x").write_text("x", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "x"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-qm", "candidate"], check=True)


def test_exact_candidate_pass_is_read_only(tmp_path: Path) -> None:
    _repo(tmp_path)
    import subprocess

    actual = subprocess.check_output(
        ["git", "-C", str(tmp_path), "rev-parse", "HEAD"], text=True
    ).strip()
    result = verify_exact_candidate(
        root=tmp_path,
        expected_artifact_sha=actual,
        verifier_nameplate=_plate(exact_artifact_sha=actual),
        evidence={"diff": "observed"},
    )
    assert result["verdict"] == "PASS"
    assert result["isolation_scope"] == "CONTRACT_LEVEL"
    assert "process_credential_isolation_unproven" in result["residuals"]
    assert not (tmp_path / ".hyodo").exists()


def test_sha_mismatch_blocks(tmp_path: Path) -> None:
    _repo(tmp_path)
    result = verify_exact_candidate(
        root=tmp_path,
        expected_artifact_sha=SHA,
        verifier_nameplate=_plate(),
        evidence={"diff": "observed"},
    )
    assert result["verdict"] == "BLOCK"
    assert "exact_artifact_sha_mismatch" in result["residuals"]


def test_missing_identity_is_unobserved(tmp_path: Path) -> None:
    _repo(tmp_path)
    plate = _plate(actor_id="UNOBSERVED", session_id="UNOBSERVED")
    result = verify_exact_candidate(
        root=tmp_path,
        expected_artifact_sha=SHA,
        verifier_nameplate=plate,
        evidence={"diff": "observed"},
    )
    assert result["verdict"] == "UNOBSERVED"


def test_builder_or_authority_input_is_forbidden(tmp_path: Path) -> None:
    _repo(tmp_path)
    result = verify_exact_candidate(
        root=tmp_path,
        expected_artifact_sha=SHA,
        verifier_nameplate=_plate(),
        evidence={"builder_verdict": "PASS"},
    )
    assert result["verdict"] == "BLOCK"
    assert "authority_or_builder_input_forbidden" in result["residuals"]


def test_nested_authority_input_is_forbidden(tmp_path: Path) -> None:
    _repo(tmp_path)
    result = verify_exact_candidate(
        root=tmp_path,
        expected_artifact_sha=SHA,
        verifier_nameplate=_plate(),
        evidence={"raw": [{"approval": "yes"}]},
    )
    assert result["verdict"] == "BLOCK"
    assert "authority_or_builder_input_forbidden" in result["residuals"]


def test_public_schema_pin_matches_schema_bytes() -> None:
    root = Path(__file__).parents[1]
    schema = root / "schemas" / "independent-verifier-v1.schema.json"
    pin = json.loads((root / "schemas" / "independent-verifier-v1.pin.json").read_text())
    assert pin["algorithm"] == "sha256"
    assert pin["digest"] == hashlib.sha256(schema.read_bytes()).hexdigest()


def test_dirty_candidate_is_blocked_without_modifying_other_work(tmp_path: Path) -> None:
    import subprocess

    _repo(tmp_path)
    actual = subprocess.check_output(
        ["git", "-C", str(tmp_path), "rev-parse", "HEAD"], text=True
    ).strip()
    (tmp_path / "x").write_text("unfinished tracked work", encoding="utf-8")
    (tmp_path / "other-seat.txt").write_text("unfinished untracked work", encoding="utf-8")
    before = {path.name: path.read_bytes() for path in tmp_path.iterdir() if path.is_file()}
    git_before = subprocess.check_output(["git", "-C", str(tmp_path), "status", "--porcelain"])

    result = verify_exact_candidate(
        root=tmp_path,
        expected_artifact_sha=actual,
        verifier_nameplate=_plate(exact_artifact_sha=actual),
        evidence={"diff": "observed"},
    )

    assert result["verdict"] == "BLOCK"
    assert "candidate_worktree_dirty" in result["residuals"]
    assert before == {path.name: path.read_bytes() for path in tmp_path.iterdir() if path.is_file()}
    assert git_before == subprocess.check_output(
        ["git", "-C", str(tmp_path), "status", "--porcelain"]
    )


def test_candidate_observation_never_runs_repository_fsmonitor(tmp_path: Path) -> None:
    import subprocess

    from hyodo.independent_verifier import observe_candidate

    _repo(tmp_path)
    marker = tmp_path / "fsmonitor-executed"
    hook = tmp_path / ".git" / "observer-hook"
    hook.write_text('#!/bin/sh\nprintf invoked > "' + str(marker) + '"\n')
    hook.chmod(0o700)
    subprocess.run(["git", "-C", str(tmp_path), "config", "core.fsmonitor", str(hook)], check=True)
    index = tmp_path / ".git" / "index"
    before = index.read_bytes()
    observed = observe_candidate(tmp_path)
    assert observed["worktree"] == "CLEAN"
    assert not marker.exists()
    assert index.read_bytes() == before


def test_active_clean_filter_is_unobserved_without_running_it(tmp_path: Path) -> None:
    import subprocess

    from hyodo.independent_verifier import observe_candidate

    _repo(tmp_path)
    marker = tmp_path / "filter-executed"
    hook = tmp_path / ".git" / "clean-hook"
    hook.write_text('#!/bin/sh\nprintf invoked > "' + str(marker) + '"\ncat\n')
    hook.chmod(0o700)
    subprocess.run(
        ["git", "-C", str(tmp_path), "config", "filter.canary.clean", str(hook)], check=True
    )
    (tmp_path / ".git/info/attributes").write_text("x filter=canary\n")
    (tmp_path / "x").write_text("modified tracked bytes")
    observed = observe_candidate(tmp_path)
    assert observed["worktree"] == "UNOBSERVED"
    assert not marker.exists()


def test_unused_filter_does_not_block_an_unrelated_checkout(tmp_path: Path) -> None:
    import subprocess

    from hyodo.independent_verifier import observe_candidate

    _repo(tmp_path)
    subprocess.run(
        ["git", "-C", str(tmp_path), "config", "filter.unused.process", "never-run-this-command"],
        check=True,
    )
    assert observe_candidate(tmp_path)["worktree"] == "CLEAN"


def test_gitlink_is_unobserved_without_entering_submodule(tmp_path: Path) -> None:
    import subprocess

    from hyodo.independent_verifier import observe_candidate

    _repo(tmp_path)
    head = subprocess.check_output(
        ["git", "-C", str(tmp_path), "rev-parse", "HEAD"], text=True
    ).strip()
    subprocess.run(
        [
            "git",
            "-C",
            str(tmp_path),
            "update-index",
            "--add",
            "--cacheinfo",
            "160000," + head + ",nested",
        ],
        check=True,
    )
    assert observe_candidate(tmp_path)["worktree"] == "DIRTY"
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-qm", "add entry"], check=True)
    assert observe_candidate(tmp_path)["worktree"] == "UNOBSERVED"


def test_nonempty_unicode_whitespace_filter_is_not_treated_as_disabled(tmp_path: Path) -> None:
    import subprocess

    from hyodo.independent_verifier import observe_candidate

    _repo(tmp_path)
    subprocess.run(
        ["git", "-C", str(tmp_path), "config", "filter.canary.clean", chr(0xA0)], check=True
    )
    (tmp_path / ".git/info/attributes").write_text("x filter=canary\n")
    (tmp_path / "x").write_text("modified tracked bytes")
    assert observe_candidate(tmp_path)["worktree"] == "UNOBSERVED"


def test_a_staged_submodule_removal_is_dirty(tmp_path: Path) -> None:
    import subprocess

    from hyodo.independent_verifier import observe_candidate

    def git(*args: str) -> str:
        return subprocess.check_output(["git", "-C", str(tmp_path), *args], text=True).strip()

    _repo(tmp_path)
    git("update-index", "--add", "--cacheinfo", f"160000,{git('rev-parse', 'HEAD')},sub")
    git("commit", "-qm", "add a submodule entry")
    git("config", "diff.ignoreSubmodules", "all")
    git("rm", "-q", "--cached", "sub")
    assert observe_candidate(tmp_path)["worktree"] == "DIRTY"
    head = git("rev-parse", "HEAD")
    git("commit", "-qm", "remove it")
    assert observe_candidate(tmp_path)["worktree"] == "CLEAN"
    git("update-index", "--add", "--cacheinfo", f"160000,{head},one")
    git("update-index", "--add", "--cacheinfo", f"160000,{head},two")
    git("commit", "-qm", "two entries")
    git("rm", "-q", "--cached", "one")
    assert observe_candidate(tmp_path)["worktree"] == "DIRTY"


def test_active_filter_is_found_for_a_name_with_a_carriage_return(tmp_path: Path) -> None:
    import subprocess

    from hyodo.independent_verifier import observe_candidate

    _repo(tmp_path)
    git = ["git", "-C", str(tmp_path), "-c", "user.name=a", "-c", "user.email=a@example.invalid"]
    path = tmp_path / "a\rb.bin"
    path.write_text("tracked")
    subprocess.run([*git, "add", "--", path.name], check=True)
    subprocess.run([*git, "commit", "-qm", "add"], check=True)
    subprocess.run([*git, "config", "filter.canary.clean", "never-run-this"], check=True)
    (tmp_path / ".git/info/attributes").write_text("*.bin filter=canary\n")
    path.write_text("changed bytes")
    assert observe_candidate(tmp_path)["worktree"] == "UNOBSERVED"
