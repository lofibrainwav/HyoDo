"""Source-only Factory queue runner. The host, not evidence, owns publication."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

STATE_SCHEMA = "hyodo.factory-queue/v1"
GATES = Path(".hyodo/gates.toml")
LEDGER = Path(".hyodo/agent-events.jsonl")
SARIF = Path(".hyodo/reports/hyodo-report.sarif")
CHECK = ["hyodo", "check", "--json"]


class Stop(Exception):
    def __init__(self, message: str, code: int = 2):
        super().__init__(message)
        self.code = code


def say(message: str) -> None:
    print(message, flush=True)


def require(condition: bool, message: str) -> None:
    if not condition:
        raise Stop(message)


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def replace_json(path: Path, payload: dict[str, Any]) -> None:
    """Readers see either complete checkpoint, not a partially written update."""
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as f:
        temp = Path(f.name)
        try:
            json.dump(payload, f, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def load_json(path: Path) -> dict[str, Any]:
    require(path.is_file() and not path.is_symlink(), f"Not a regular checkpoint: {path.name}")
    data = json.loads(path.read_bytes())
    require(isinstance(data, dict), f"Malformed checkpoint: {path.name}")
    return data


def git(root: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=False)
    if result.returncode:
        raise Stop(f"git {' '.join(args)}: {result.stderr.strip()}")
    return result.stdout.strip()


def call(args: list[str], root: Path, lock: int, *, env: dict[str, str] | None = None) -> int:
    # If the coordinator dies while a hook still runs, its inherited lock keeps
    # another runner out until that hook returns. Hooks must remain synchronous.
    return subprocess.run(
        args, cwd=root, env=env, stdin=subprocess.DEVNULL, pass_fds=(lock,), check=False
    ).returncode


def event(run_id: str, slug: str, head: str | None = None) -> dict[str, Any]:
    probe = head is None
    return {
        "schema_version": "hyodo.agent-event/v1",
        "event_id": str(uuid4()),
        "run_id": run_id,
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "kind": "tool_call" if probe else "tool_result",
        "step_index": 0 if probe else 1,
        "actor": "agent",
        "tool": {
            "name": "Read" if probe else "Bash",
            "args_digest": "000000000000"
            if probe
            else hashlib.sha256(" ".join(CHECK).encode()).hexdigest()[:12],
            "paths": ["README.md"] if probe else [],
            "method": None,
            "urls": [],
        },
        "io": {"input_digest": None, "output_digest": None, "bytes_in": 0, "bytes_out": 0},
        "policy": {"decision": None, "rule_id": None, "reason": None},
        "meta": {
            "model": "factory-loop",
            "tags": ["factory-loop", "probe"]
            if probe
            else ["factory-loop", "gate-result", slug, f"head:{head}"],
        },
    }


def policy_result(code: int, step: str) -> None:
    if code != 0:
        label = {1: "DENY", 3: "ASK"}.get(code, "UNOBSERVED")
        raise Stop(f"{step}: {label}; item stays open", code if code in (1, 3) else 2)


def regular_digest(path: Path) -> str:
    require(
        path.is_file() and path.resolve() == path, f"Evidence file missing or unsafe: {path.name}"
    )
    return sha(path)


class QueueRun:
    def __init__(
        self, args: argparse.Namespace, root: Path, item: str, slug: str, state_dir: Path, lock: int
    ):
        self.root, self.slug, self.lock = root, slug, lock
        self.queue, self.policy = args.queue, args.policy
        self.work = root / ".factory" / slug
        self.branch = f"factory/{slug}"
        self.statefile = state_dir / f"{slug}.json"
        self.run_id = str(uuid4())
        self.attempt = state_dir / f"attempt-{self.run_id}.json"
        self.destination = {
            "target": os.environ.get("FACTORY_PR_TARGET", ""),
            "base_ref": os.environ.get("FACTORY_PR_BASE_REF", ""),
            "head_ref": os.environ.get("FACTORY_PR_HEAD_REF", ""),
        }
        require(
            all(
                value and value == value.strip() and "\n" not in value and "\r" not in value
                for value in self.destination.values()
            ),
            "UNOBSERVED: explicit PR target, base ref, and head ref required",
        )
        require(
            self.destination["base_ref"] != self.destination["head_ref"],
            "Publication refs must be distinct",
        )
        for key in ("base_ref", "head_ref"):
            ref = self.destination[key]
            require(ref.startswith("refs/heads/"), "Publication refs must be full branch refs")
            git(root, "check-ref-format", ref)
        self.scope = {
            "item": item,
            "queue": str(self.queue),
            "policy": str(self.policy),
            "policy_sha256": sha(self.policy),
            "worktree": str(self.work),
            "branch": self.branch,
            "destination": self.destination,
        }
        self.state: dict[str, Any] = {}
        self.env = {**os.environ, "FACTORY_RUN_ID": self.run_id, "FACTORY_ITEM_ID": slug}

    def record_attempt(self, status: str, exit_code: int | None = None) -> None:
        replace_json(
            self.attempt,
            {
                "item_id": self.slug,
                "run_id": self.run_id,
                "status": status,
                "exit_code": exit_code,
                "candidate_sha": self.state.get("head"),
                "evidence_run_id": self.state.get("event", {}).get("run_id"),
                "draft_id": self.state.get("draft_id"),
            },
        )

    def checkpoint(self, **updates: Any) -> None:
        self.state.update(updates)
        replace_json(self.statefile, self.state)

    def assert_scope(self) -> None:
        require(
            first_item(self.queue) == self.scope["item"]
            and sha(self.policy) == self.scope["policy_sha256"],
            "Queue item or policy changed; no publication attempted",
        )

    def hook_command(self, name: str) -> list[str]:
        key = f"FACTORY_{name}_CMD"
        command = os.environ.get(key)
        if not command:
            raise Stop(f"UNOBSERVED: {key} not set; item stays open")
        return ["bash", "-c", command]

    def hook(self, name: str) -> int:
        return call(self.hook_command(name), self.work, self.lock, env=self.env)

    def snapshot(self) -> tuple[str, str | None]:
        require(
            self.work.is_dir() and self.work.resolve() == self.work,
            "Expected owned worktree is missing or moved",
        )
        require(
            git(self.work, "rev-parse", "--show-toplevel") == str(self.work),
            "Worktree root mismatch",
        )
        require(
            git(self.work, "rev-parse", "--path-format=absolute", "--git-common-dir")
            == git(self.root, "rev-parse", "--path-format=absolute", "--git-common-dir"),
            "Worktree repository mismatch",
        )
        require(
            git(self.work, "branch", "--show-current") == self.branch, "Worktree branch changed"
        )
        rows = set(
            git(self.work, "status", "--porcelain=v1", "-z", "--untracked-files=all").split("\0")
        ) - {""}
        generated = {f"?? {path.as_posix()}" for path in (LEDGER, SARIF)}
        allowed = generated if self.state.get("phase") in {"recording", "ready"} else set()
        require(rows <= allowed, "Worktree has uncommitted changes; preserved")
        gate_path = self.work / GATES
        return git(self.work, "rev-parse", "HEAD"), regular_digest(
            gate_path
        ) if gate_path.exists() or gate_path.is_symlink() else None

    def assert_candidate(self) -> None:
        self.assert_scope()
        require(
            self.snapshot() == (self.state.get("head"), self.state.get("gates_sha256")),
            "Candidate commit or gate configuration changed; no publication attempted",
        )

    def prepare_worktree(self) -> None:
        require(self.work.resolve() == self.work, "Unsafe worktree location")
        if self.statefile.exists() or self.statefile.is_symlink():
            self.state = load_json(self.statefile)
            require(
                self.state.get("schema") == STATE_SCHEMA and self.state.get("scope") == self.scope,
                "Existing checkpoint does not match the queue item, policy, or worktree",
            )
        else:
            require(
                not self.work.exists() and not git(self.root, "branch", "--list", self.branch),
                "Existing branch/worktree has no Factory checkpoint; preserved",
            )
            require(
                bool(os.environ.get("FACTORY_BUILD_CMD")), "UNOBSERVED: FACTORY_BUILD_CMD not set"
            )
            self.checkpoint(
                schema=STATE_SCHEMA,
                scope=self.scope,
                phase="allocated",
                base=git(self.root, "rev-parse", "HEAD"),
            )
        if self.state["phase"] != "allocated":
            return
        # An allocation intent is not a receipt for a successful Git write.
        # Do not adopt a matching branch from a different writer after a crash.
        require(
            not self.work.exists() and not git(self.root, "branch", "--list", self.branch),
            "Unconfirmed worktree allocation; branch and files preserved",
        )
        code = call(
            ["git", "worktree", "add", "-b", self.branch, str(self.work), self.state["base"]],
            self.root,
            self.lock,
        )
        require(code == 0, "Worktree allocation did not complete; state preserved")
        require(
            self.snapshot()[0] == self.state["base"],
            "Allocated worktree no longer matches its base",
        )
        require(bool(os.environ.get("FACTORY_BUILD_CMD")), "UNOBSERVED: FACTORY_BUILD_CMD not set")
        self.checkpoint(phase="building")
        if self.hook("BUILD"):
            raise Stop("Builder failed; partial worktree preserved for operator review", 1)
        head, gate_hash = self.snapshot()
        require(
            head != self.state["base"]
            and git(self.work, "merge-base", self.state["base"], head) == self.state["base"],
            "Builder must commit its work on the allocated base",
        )
        self.checkpoint(phase="candidate", head=head, gates_sha256=gate_hash)

    def verify(self) -> None:
        # A changed, still-unsealed candidate may be reviewed from scratch. Once
        # a publication checkpoint exists, silently replacing it is unsafe.
        head, gate_hash = self.snapshot()
        require(
            head != self.state["base"]
            and git(self.work, "merge-base", self.state["base"], head) == self.state["base"],
            "Candidate no longer descends from its allocated base",
        )
        self.checkpoint(head=head, gates_sha256=gate_hash)
        self.assert_candidate()
        if self.hook("REVIEW"):
            raise Stop(f"Reviewer found a blocking defect; item stays open on {self.branch}", 1)
        self.assert_candidate()
        self.verify_required_gates(head, gate_hash)
        say("gates     : PASS")
        self.assert_candidate()
        self.checkpoint(phase="recording", event=event(self.run_id, self.slug, head))

    def verify_required_gates(self, head: str, config_hash: str | None) -> None:
        raw = self.scope["item"].rpartition("gates: ")[2].replace("`", "").strip()
        needed = set(re.split(r"[,\s]+", raw)) if raw else set()
        require(
            bool(needed)
            and all(re.fullmatch(r"[a-zA-Z0-9_.-]+", name) for name in needed)
            and config_hash is not None,
            "gates     : UNOBSERVED; named configured gates required",
        )
        result = subprocess.run(
            CHECK,
            cwd=self.work,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            text=True,
            pass_fds=(self.lock,),
            check=False,
        )
        code = result.returncode
        if code != 0:
            label = "FAIL" if code == 1 else "UNOBSERVED"
            raise Stop(f"gates     : {label}; item stays open", 1 if code == 1 else 2)
        evidence = json.loads(result.stdout)
        gates = evidence.get("gates", {})
        require(
            evidence.get("status") == "PASS"
            and evidence.get("gate_coverage") == "FULL"
            and evidence.get("project_coverage") == "FULL"
            and evidence.get("exit_code") == 0
            and evidence.get("gates_ran", 0) >= len(needed)
            and all(gates.get(name, {}).get("status") == "PASS" for name in needed),
            "gates     : UNOBSERVED; not all named gates passed on the full candidate",
        )
        for point in ("provenance", "provenance_post"):
            observed = evidence.get(point, {})
            require(
                observed.get("validity") == "OBSERVED"
                and observed.get("target_commit") == head
                and observed.get("target_dirty") is False,
                "gates     : UNOBSERVED; Core did not bind both observations to the candidate",
            )
        say(str(evidence.get("verdict") or "Required gates passed"))

    def matching_event(self) -> bool:
        ledger = self.work / LEDGER
        if not ledger.exists() and not ledger.is_symlink():
            return False
        regular_digest(ledger)
        expected = self.state["event"]
        found = [
            row
            for line in ledger.read_bytes().splitlines()
            if (row := json.loads(line)).get("event_id") == expected["event_id"]
        ]
        if not found:
            return False
        require(
            len(found) == 1
            and all(
                found[0].get(key) == expected[key]
                for key in ("schema_version", "actor", "run_id", "kind", "step_index", "tool")
            )
            and found[0].get("meta", {}).get("tags") == expected["meta"]["tags"]
            and found[0].get("policy", {}).get("decision") == "ALLOW"
            and found[0].get("policy", {}).get("evaluated_by") == "hyodo.policy/v1",
            "Recorded event does not match the checkpoint",
        )
        return True

    def seal(self, temp: Path) -> None:
        self.assert_candidate()
        require(
            not git(self.work, "ls-files", "--", str(LEDGER), str(SARIF)),
            "Tracked ledger or SARIF would be modified; item stays open",
        )
        # Core compares the canonical policy-stamped event before treating an
        # existing event ID as a no-op. Never infer that from selected fields.
        replace_json(temp, self.state["event"])
        code = call(
            [
                "hyodo",
                "event",
                "record",
                "--file",
                str(temp),
                "--policy",
                str(self.policy),
                "--root",
                str(self.work),
            ],
            self.work,
            self.lock,
        )
        policy_result(code, "record")
        require(self.matching_event(), "Gate event append not observed")
        ledger_before = regular_digest(self.work / LEDGER)
        code = call(
            ["hyodo", "report", "--format", "sarif", "--root", str(self.work)], self.work, self.lock
        )
        require(code == 0, "SARIF generation failed")
        self.assert_candidate()
        require(
            regular_digest(self.work / LEDGER) == ledger_before,
            "Ledger changed during SARIF generation; rerun to produce a matching report",
        )
        self.checkpoint(
            phase="ready",
            ledger_sha256=ledger_before,
            sarif_sha256=regular_digest(self.work / SARIF),
        )

    def assert_publication_evidence(self) -> None:
        self.assert_candidate()
        require(
            self.matching_event()
            and regular_digest(self.work / LEDGER) == self.state["ledger_sha256"]
            and regular_digest(self.work / SARIF) == self.state["sarif_sha256"],
            "Sealed evidence changed; publication paused",
        )

    def read_draft(self) -> str | None:
        observed = subprocess.run(
            self.hook_command("PR_READ"),
            cwd=self.work,
            env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            text=True,
            pass_fds=(self.lock,),
            check=False,
        )
        require(
            observed.returncode == 0, "Remote draft readback failed; no new publication attempted"
        )
        row = json.loads(observed.stdout)
        required = {
            *self.destination,
            "base_sha",
            "head_sha",
            "state",
            "draft_id",
            "draft_head_sha",
            "draft_base_sha",
        }
        require(
            isinstance(row, dict) and required <= row.keys(), "Incomplete remote draft readback"
        )
        require(
            all(row.get(key) == value for key, value in self.destination.items())
            and row.get("base_sha") == self.state["base"],
            "Remote publication target or base changed",
        )
        head = self.state["head"]
        require(
            row.get("head_sha") in (None, head), "Remote head does not match the verified candidate"
        )
        state, draft = row.get("state"), row.get("draft_id")
        if state == "NO_DRAFT":
            require(
                draft is None
                and row.get("draft_head_sha") is None
                and row.get("draft_base_sha") is None,
                "Remote draft absence conflicts with returned evidence",
            )
            return None
        require(
            state == "OPEN_DRAFT"
            and isinstance(draft, str)
            and bool(draft.strip())
            and row.get("head_sha") == row.get("draft_head_sha") == head
            and row.get("draft_base_sha") == self.state["base"],
            "Remote draft is not open at the expected base and head",
        )
        return draft

    def publish(self) -> None:
        self.env.update(
            FACTORY_CANDIDATE_SHA=self.state["head"],
            FACTORY_PR_BASE_SHA=self.state["base"],
            FACTORY_EVIDENCE_RUN_ID=self.state["event"]["run_id"],
        )
        draft = self.read_draft()
        self.assert_publication_evidence()
        if self.state.get("draft_id") is not None:
            require(
                draft == self.state["draft_id"], "Previously confirmed draft is missing or changed"
            )
        if draft is None:
            if self.hook("PR"):
                raise Stop(
                    "PR hook did not confirm publication; retry the same candidate via the idempotent hook",
                    1,
                )
            draft = self.read_draft()
            require(
                draft is not None, "PR hook exited successfully but no exact draft was observed"
            )
        else:
            say("PR        : existing exact draft observed; publication hook skipped")
        self.assert_publication_evidence()
        self.checkpoint(draft_id=draft)

    def finish(self, temp: Path) -> None:
        self.assert_scope()
        replace_json(temp, event(self.run_id, self.slug))
        policy_result(
            call(
                [
                    "hyodo",
                    "policy",
                    "check",
                    "--file",
                    str(temp),
                    "--config",
                    str(self.policy),
                    "--quiet",
                ],
                self.root,
                self.lock,
            ),
            "policy",
        )
        say("policy    : ALLOW (fence readable)")
        self.prepare_worktree()
        if self.state["phase"] == "candidate":
            self.verify()
        if self.state["phase"] == "recording":
            self.seal(temp)
        require(
            self.state["phase"] == "ready",
            "Interrupted build cannot be resumed automatically; worktree preserved",
        )
        self.assert_publication_evidence()
        self.publish()
        say(f"done      : {self.slug} reached PR stage; queue item stays [ ] until a person merges")


def first_item(path: Path) -> str | None:
    return next(
        (
            line
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.startswith("- [ ] `")
        ),
        None,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queue", type=Path, default=Path("queue.md"))
    parser.add_argument("--policy", type=Path, default=Path("policy.toml"))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    try:
        require(shutil.which("hyodo") is not None, "UNOBSERVED: hyodo CLI not on PATH")
        args.queue, args.policy = args.queue.resolve(), args.policy.resolve()
        item = first_item(args.queue)
        if item is None:
            say("queue empty: nothing to do")
            return 0
        match = re.match(r"^- \[ \] `([a-z0-9][a-z0-9_-]{0,62})`", item)
        if match is None:
            raise Stop("Invalid queue item identifier")
        slug = match[1]
        say(f"item      : {slug}")
        say(f"gates     : {item.partition('gates: ')[2].replace('`', '') or '<none declared>'}")
        root = Path(git(Path.cwd(), "rev-parse", "--show-toplevel")).resolve()
        if args.dry_run:
            say(
                f"(dry-run) check policy; prepare or resume factory/{slug}; build; review; gate; record; invoke PR hook"
            )
            return 0
        common = Path(git(root, "rev-parse", "--path-format=absolute", "--git-common-dir"))
        states = common / "hyodo-factory-queue"
        states.mkdir(mode=0o700, exist_ok=True)
        require(not states.is_symlink(), "Unsafe Factory checkpoint directory")
        lock_path = states / "queue.lock"
        with os.fdopen(
            os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "rb+"
        ) as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise Stop("Factory already has a running attempt; no work started") from exc
            runner = QueueRun(args, root, item, slug, states, lock.fileno())
            runner.record_attempt("IN_PROGRESS")
            say(f"run_id    : {runner.run_id}")
            try:
                with tempfile.TemporaryDirectory(prefix="hyodo-factory-") as temp:
                    runner.finish(Path(temp) / "event.json")
            except Stop as exc:
                runner.record_attempt("STOPPED", exc.code)
                raise
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                runner.record_attempt("STOPPED", 2)
                raise
            runner.record_attempt("PR_STAGE_COMPLETE", 0)
        return 0
    except Stop as exc:
        say(str(exc))
        return exc.code
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        say(f"UNOBSERVED: {exc}; item stays open")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
