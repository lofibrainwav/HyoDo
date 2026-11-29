"""Exercise the source-only queue loop through its public shell entry point."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parents[1]
LOOP = SOURCE / "examples" / "factory-loop" / "factory-loop.sh"
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX Factory shell and lock")


class Queue:
    def __init__(
        self,
        path: Path,
        *,
        ignore_evidence: bool = True,
        configure_gate: bool = True,
        required_gate: str = "queue_fixture",
    ):
        path.mkdir()
        self.path = path
        self.repo = path / "repo"
        self.repo.mkdir()
        self.remote = path / "remote.git"
        home, bin_dir = path / "home", path / "bin"
        home.mkdir()
        bin_dir.mkdir()
        self.env = {
            "PATH": f"{bin_dir}{os.pathsep}{os.defpath}",
            "HOME": str(home),
            "TMPDIR": str(path),
            "PYTHONPATH": str(SOURCE),
            "FACTORY_PYTHON": sys.executable,
            "PYTHONDONTWRITEBYTECODE": "1",
            "NO_COLOR": "1",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_AUTHOR_NAME": "Queue Fixture",
            "GIT_AUTHOR_EMAIL": "queue@example.invalid",
            "GIT_COMMITTER_NAME": "Queue Fixture",
            "GIT_COMMITTER_EMAIL": "queue@example.invalid",
        }
        cli = bin_dir / "hyodo"
        cli.write_text(f"#!{sys.executable}\nfrom hyodo.cli.main import app\napp()\n")
        cli.chmod(0o700)
        (self.repo / ".gitignore").write_text(
            ".factory/\n" + (".hyodo/*\n!.hyodo/gates.toml\n" if ignore_evidence else "")
        )
        (self.repo / ".hyodo").mkdir()
        gates = json.dumps([sys.executable, "-B", "gate.py"])
        if configure_gate:
            (self.repo / ".hyodo/gates.toml").write_text(
                f'schema = "hyodo.gates/v1"\n[gates.queue_fixture]\npillar = "truth"\ncommand = {gates}\n'
            )
        (self.repo / "queue.md").write_text(f"- [ ] `one-item` gates: `{required_gate}`\n")
        (self.repo / "README.md").write_text("# Fixture\n")
        (self.repo / "gate.py").write_text(
            'from pathlib import Path\nassert Path("result.txt").read_text() == "verified\\n"\n'
        )
        shutil.copyfile(LOOP.with_name("policy.toml"), self.repo / "policy.toml")
        self.work = self.repo / ".factory/one-item"
        self.git("init", "-q", "-b", "main")
        self.git("add", ".")
        self.git("commit", "-qm", "Freeze fixture")
        self.git("init", "-q", "--bare", str(self.remote))
        self.git("push", str(self.remote), "HEAD:refs/heads/main")
        self.calls = path / "calls.txt"
        self.pr = path / "pr.json"
        script = path / "hooks.py"
        script.write_text(
            """import json, os, subprocess, sys
from pathlib import Path
stage, fixture = sys.argv[1:]
root = Path(fixture)
if stage != 'pr_read':
    with (root / 'calls.txt').open('a') as log:
        log.write(stage + '\\n')

def git(*args):
    return subprocess.check_output(['git', *args], text=True).strip()

if stage == 'build':
    Path('result.txt').write_text('verified\\n')
    if os.environ.get('QUEUE_TEST_BAD_GATE') == '1':
        Path('result.txt').write_text('incorrect\\n')
    git('add', 'result.txt')
    git('commit', '-qm', 'Build verified output')
elif stage == 'review':
    assert Path('result.txt').is_file()
    if os.environ.get('QUEUE_TEST_BLOCK_REVIEW') == '1':
        sys.exit(75)
elif stage == 'pr_read':
    target = Path(os.environ.get('QUEUE_TEST_DESTINATION', root / 'remote.git'))
    refs = {ref: sha for sha, ref in (line.split() for line in git('ls-remote', str(target)).splitlines())}
    receipt_path = root / 'pr.json' if target.name == 'remote.git' else root / 'alternate-pr.json'
    receipt = json.loads(receipt_path.read_text()) if receipt_path.exists() else None
    row = {'target': str(target), 'base_ref': 'refs/heads/main',
                      'base_sha': refs.get('refs/heads/main'), 'head_ref': 'refs/heads/candidate',
                      'head_sha': refs.get('refs/heads/candidate'),
                      'state': 'OPEN_DRAFT' if receipt else 'NO_DRAFT',
                      'draft_id': 'fixture:1' if receipt else None,
                      'draft_head_sha': receipt['head'] if receipt else None,
                      'draft_base_sha': receipt['base'] if receipt else None}
    if os.environ.get('QUEUE_TEST_INCOMPLETE_READ') == '1':
        del row['head_sha']
    print(json.dumps(row))
else:
    head = git('rev-parse', 'HEAD')
    git('diff', '--quiet')
    git('diff', '--cached', '--quiet')
    target = os.environ.get('QUEUE_TEST_DESTINATION', str(root / 'remote.git'))
    pr = root / ('pr.json' if Path(target).name == 'remote.git' else 'alternate-pr.json')
    assert target == os.environ['FACTORY_PR_TARGET']
    assert git('ls-remote', target, os.environ['FACTORY_PR_BASE_REF']).split()[0] == os.environ['FACTORY_PR_BASE_SHA']
    if not git('ls-remote', target, 'refs/heads/candidate'):
        git('push', target, head + ':refs/heads/candidate')
        if os.environ.get('QUEUE_TEST_INTERRUPT') == 'after-push':
            sys.exit(73)
    assert git('ls-remote', target, 'refs/heads/candidate').split()[0] == head
    event = json.loads(Path('.hyodo/agent-events.jsonl').read_text())
    base = git('ls-remote', target, 'refs/heads/main').split()[0]
    data = {'head': head, 'base': base, 'event_id': event['event_id'], 'run_id': event['run_id']}
    if not pr.exists():
        with pr.open('x') as stream:
            json.dump(data, stream)
        if os.environ.get('QUEUE_TEST_INTERRUPT') == 'after-pr':
            sys.exit(74)
        if os.environ.get('QUEUE_TEST_INTERRUPT') == 'hold-after-pr':
            import time
            (root / 'hook-running').touch()
            for _ in range(300):
                if (root / 'release-hook').exists():
                    break
                time.sleep(0.05)
            else:
                sys.exit(76)
    assert json.loads(pr.read_text()) == data
"""
        )
        for stage in ("build", "review", "pr", "pr_read"):
            self.env[f"FACTORY_{stage.upper()}_CMD"] = shlex.join(
                [sys.executable, str(script), stage, str(path)]
            )
        self.env.update(
            FACTORY_PR_TARGET=str(self.remote),
            FACTORY_PR_BASE_REF="refs/heads/main",
            FACTORY_PR_HEAD_REF="refs/heads/candidate",
        )
        if not configure_gate:
            return
        scope = ["--root", str(self.work), "--config-root", str(self.repo), "--json"]
        shown = self.run(["hyodo", "gates", "trust", "show", *scope])
        assert shown.returncode == 1, shown.stdout + shown.stderr
        fingerprint = json.loads(shown.stdout)["fingerprint"]
        approval = self.run(
            [
                "hyodo",
                "gates",
                "trust",
                "approve",
                *scope,
                "--fingerprint",
                fingerprint,
                "--via",
                "test-fixture",
            ]
        )
        assert approval.returncode == 0, approval.stdout + approval.stderr

    def run(self, argv: list[str], **extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            argv,
            cwd=self.repo,
            env={**self.env, **extra},
            text=True,
            capture_output=True,
            timeout=45,
            check=False,
        )

    def git(self, *args: str) -> str:
        proc = self.run(["git", *args])
        assert proc.returncode == 0, proc.stdout + proc.stderr
        return proc.stdout.strip()

    def loop(self, **extra: str) -> subprocess.CompletedProcess[str]:
        return self.run(["bash", str(LOOP), "--policy", str(self.repo / "policy.toml")], **extra)


@pytest.mark.parametrize("stop", ["after-push", "after-pr"])
def test_relaunch_reuses_same_candidate_and_publication(tmp_path: Path, stop: str) -> None:
    q = Queue(tmp_path / "fixture")
    failed = q.loop(QUEUE_TEST_INTERRUPT=stop)
    assert failed.returncode != 0
    assert q.git("ls-remote", str(q.remote), "refs/heads/candidate"), failed.stdout + failed.stderr
    initial = q.pr.read_bytes() if stop == "after-pr" else None
    retry = q.loop()
    assert retry.returncode == 0, retry.stdout + retry.stderr
    expected = ["build", "review", "pr"] + (["pr"] if stop == "after-push" else [])
    assert q.calls.read_text().splitlines() == expected
    if initial is not None:
        assert initial == q.pr.read_bytes()
    assert q.pr.is_file()
    assert q.repo.joinpath("queue.md").read_text().startswith("- [ ]")
    attempts = [
        json.loads(path.read_bytes())
        for path in (q.repo / ".git/hyodo-factory-queue").glob("attempt-*.json")
    ]
    assert {row["status"] for row in attempts} == {"STOPPED", "PR_STAGE_COMPLETE"}
    assert len({row["run_id"] for row in attempts}) == 2
    assert {row["evidence_run_id"] for row in attempts} == {json.loads(q.pr.read_bytes())["run_id"]}
    assert {row["draft_id"] for row in attempts} == {None, "fixture:1"}


def test_independent_executions_have_distinct_ledger_run_ids(tmp_path: Path) -> None:
    runs = []
    for index in range(2):
        q = Queue(tmp_path / str(index))
        result = q.loop()
        assert result.returncode == 0, result.stdout + result.stderr
        runs.append(json.loads(q.pr.read_bytes())["run_id"])
    assert len(set(runs)) == 2


@pytest.mark.parametrize("control", ["QUEUE_TEST_BLOCK_REVIEW", "QUEUE_TEST_BAD_GATE"])
def test_failing_candidate_never_reaches_remote(tmp_path: Path, control: str) -> None:
    q = Queue(tmp_path / "fixture")
    blocked = q.loop(**{control: "1"})
    assert blocked.returncode == 1, blocked.stdout + blocked.stderr
    assert q.calls.read_text().splitlines() == ["build", "review"]
    assert q.git("ls-remote", str(q.remote), "refs/heads/candidate") == ""
    assert not q.pr.exists()


@pytest.mark.parametrize("changed", ["commit", "sarif"])
def test_replay_refuses_changed_candidate_or_evidence(tmp_path: Path, changed: str) -> None:
    q = Queue(tmp_path / "fixture")
    first = q.loop(QUEUE_TEST_INTERRUPT="after-pr")
    assert first.returncode == 1, first.stdout + first.stderr
    assert q.pr.is_file()
    before = q.pr.read_bytes()
    remote = q.git("ls-remote", str(q.remote))
    if changed == "commit":
        q.git("-C", str(q.work), "commit", "--allow-empty", "-qm", "Change candidate identity")
    else:
        (q.work / ".hyodo/reports/hyodo-report.sarif").write_text("{}\n")
    replay = q.loop()
    assert replay.returncode == 2, replay.stdout + replay.stderr
    assert q.calls.read_text().splitlines() == ["build", "review", "pr"]
    assert q.pr.read_bytes() == before
    assert q.git("ls-remote", str(q.remote)) == remote


def test_preexisting_branch_without_checkpoint_is_preserved(tmp_path: Path) -> None:
    q = Queue(tmp_path / "fixture")
    q.git("branch", "factory/one-item")
    saved = q.git("rev-parse", "factory/one-item")
    rejected = q.loop()
    assert rejected.returncode == 2
    assert "no Factory checkpoint" in rejected.stdout
    assert q.git("rev-parse", "factory/one-item") == saved
    assert not q.calls.exists()


def test_killed_parent_does_not_release_live_pr_hook_lock(tmp_path: Path) -> None:
    q = Queue(tmp_path / "fixture")
    argv = ["bash", str(LOOP), "--policy", str(q.repo / "policy.toml")]
    run = subprocess.Popen(
        argv,
        cwd=q.repo,
        env={**q.env, "QUEUE_TEST_INTERRUPT": "hold-after-pr"},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 35
        while (
            not (q.path / "hook-running").exists()
            and time.monotonic() < deadline
            and run.poll() is None
        ):
            time.sleep(0.05)
        assert (q.path / "hook-running").exists()
        assert q.pr.is_file()
        run.kill()
        run.wait(timeout=5)
        parallel = q.loop()
        assert parallel.returncode == 2
        assert "already has a running attempt" in parallel.stdout
    finally:
        (q.path / "release-hook").touch()
        if run.poll() is None:
            run.kill()
            run.wait(timeout=5)
    deadline = time.monotonic() + 8
    retried = None
    while time.monotonic() < deadline:
        retried = q.loop()
        if "already has a running attempt" not in retried.stdout:
            break
        time.sleep(0.05)
    assert retried is not None
    assert retried.returncode == 0, retried.stdout + retried.stderr
    assert q.calls.read_text().splitlines() == ["build", "review", "pr"]


def inject_core_fault(q: Queue) -> None:
    """Keep real Core behavior, injecting I/O only at the named process boundary."""
    cli = q.path / "bin/hyodo"
    original = cli.with_name("hyodo-original")
    cli.rename(original)
    cli.write_text(
        f"#!{sys.executable}\n"
        """import json, os, subprocess, sys, uuid
from pathlib import Path
args = sys.argv[1:]
mode = os.environ.get('QUEUE_TEST_CORE_FAULT')
ledger = Path('.hyodo/agent-events.jsonl')
if mode == 'bad-replay' and args[:2] == ['event', 'record']:
    event = json.loads(Path(args[args.index('--file') + 1]).read_bytes())
    event.update(actor='human', policy={'decision': 'ALLOW'})
    ledger.write_text(json.dumps(event) + '\\n')
    sys.exit(2)
rc = subprocess.run([str(Path(__file__).with_name('hyodo-original')), *args], check=False).returncode
if mode == 'record-then-stop' and args[:2] == ['event', 'record'] and rc == 0:
    sys.exit(2)
if mode == 'report-race' and args[:1] == ['report'] and rc == 0:
    unrelated = json.loads(ledger.read_bytes())
    unrelated.update(event_id=str(uuid.uuid4()), run_id=str(uuid.uuid4()))
    with ledger.open('a') as sink:
        sink.write(json.dumps(unrelated) + '\\n')
sys.exit(rc)
"""
    )
    cli.chmod(0o700)


def test_worktree_created_after_allocation_failure_is_not_adopted(tmp_path: Path) -> None:
    q = Queue(tmp_path / "fixture")
    git_wrapper = q.path / "bin/git"
    git_wrapper.write_text(
        f"#!{sys.executable}\nimport os, sys\n"
        "if sys.argv[1:3] == ['worktree', 'add']:\n    sys.exit(73)\n"
        f"os.execv({shutil.which('git', path=os.defpath)!r}, sys.argv)\n"
    )
    git_wrapper.chmod(0o700)
    first = q.loop()
    assert first.returncode != 0
    assert not q.work.exists()
    git_wrapper.unlink()
    q.git("worktree", "add", "-b", "factory/one-item", str(q.work))
    replay = q.loop()
    assert replay.returncode == 2, replay.stdout + replay.stderr
    assert not q.calls.exists()
    assert q.work.is_dir()


def test_sampled_fallback_does_not_satisfy_named_gate(tmp_path: Path) -> None:
    q = Queue(tmp_path / "fixture", configure_gate=False)
    run = q.loop()
    assert run.returncode == 2, run.stdout + run.stderr
    assert not q.pr.exists()
    assert q.git("ls-remote", str(q.remote), "refs/heads/candidate") == ""


def test_passing_different_gate_does_not_satisfy_queue(tmp_path: Path) -> None:
    q = Queue(tmp_path / "fixture", required_gate="not_the_executed_gate")
    run = q.loop()
    assert run.returncode == 2, run.stdout + run.stderr
    assert not q.pr.exists()
    assert q.git("ls-remote", str(q.remote), "refs/heads/candidate") == ""


def test_generated_evidence_can_be_untracked(tmp_path: Path) -> None:
    q = Queue(tmp_path / "fixture", ignore_evidence=False)
    run = q.loop()
    assert run.returncode == 0, run.stdout + run.stderr
    assert q.pr.is_file()


def test_recording_replay_refuses_unstamped_lookalike(tmp_path: Path) -> None:
    q = Queue(tmp_path / "fixture")
    inject_core_fault(q)
    first = q.loop(QUEUE_TEST_CORE_FAULT="bad-replay")
    assert first.returncode == 2, first.stdout + first.stderr
    replay = q.loop()
    assert replay.returncode == 2, replay.stdout + replay.stderr
    assert q.calls.read_text().splitlines() == ["build", "review"]
    assert not q.pr.exists()


def test_report_is_not_sealed_with_a_newer_ledger(tmp_path: Path) -> None:
    q = Queue(tmp_path / "fixture")
    inject_core_fault(q)
    run = q.loop(QUEUE_TEST_CORE_FAULT="report-race")
    assert run.returncode == 2, run.stdout + run.stderr
    assert q.calls.read_text().splitlines() == ["build", "review"]
    assert not q.pr.exists()


def test_recording_reuses_event_already_stamped_by_core(tmp_path: Path) -> None:
    q = Queue(tmp_path / "fixture")
    inject_core_fault(q)
    first = q.loop(QUEUE_TEST_CORE_FAULT="record-then-stop")
    assert first.returncode == 2, first.stdout + first.stderr
    ledger = q.work / ".hyodo/agent-events.jsonl"
    before = ledger.read_bytes()
    assert len(before.splitlines()) == 1
    replay = q.loop()
    assert replay.returncode == 0, replay.stdout + replay.stderr
    assert ledger.read_bytes() == before
    assert q.pr.is_file()


def test_retry_refuses_readback_from_another_remote(tmp_path: Path) -> None:
    q = Queue(tmp_path / "fixture")
    first = q.loop(QUEUE_TEST_INTERRUPT="after-pr")
    assert first.returncode == 1, first.stdout + first.stderr
    original = q.pr.read_bytes()
    alternate = q.path / "alternate.git"
    q.git("init", "-q", "--bare", str(alternate))
    q.git("push", str(alternate), "HEAD:refs/heads/main")
    retry = q.loop(QUEUE_TEST_DESTINATION=str(alternate))
    assert retry.returncode == 2, retry.stdout + retry.stderr
    assert q.git("ls-remote", str(alternate), "refs/heads/candidate") == ""
    assert not (q.path / "alternate-pr.json").exists()
    assert q.pr.read_bytes() == original


def test_retry_refuses_moved_remote_base(tmp_path: Path) -> None:
    q = Queue(tmp_path / "fixture")
    first = q.loop(QUEUE_TEST_INTERRUPT="after-pr")
    assert first.returncode == 1, first.stdout + first.stderr
    original = q.pr.read_bytes()
    q.git("commit", "--allow-empty", "-qm", "Advance the remote base")
    q.git("push", str(q.remote), "HEAD:refs/heads/main")
    retry = q.loop()
    assert retry.returncode == 2, retry.stdout + retry.stderr
    assert q.calls.read_text().splitlines() == ["build", "review", "pr"]
    assert q.pr.read_bytes() == original


def test_incomplete_remote_observation_is_not_absence(tmp_path: Path) -> None:
    q = Queue(tmp_path / "fixture")
    run = q.loop(QUEUE_TEST_INCOMPLETE_READ="1")
    assert run.returncode == 2, run.stdout + run.stderr
    assert q.calls.read_text().splitlines() == ["build", "review"]
    assert q.git("ls-remote", str(q.remote), "refs/heads/candidate") == ""
