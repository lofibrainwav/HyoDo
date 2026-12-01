# Factory loop (host-side example & Universal Skill Harness)

An unattended "software factory" takes features from a queue overnight, builds
each one on its own branch, has an independent reviewer attack it, and opens a
pull request only when the gates actually ran and passed. This directory shows
where HyoDo fits in that loop and, just as importantly, where it does not.

```text
[queue.md] -> [hyodo policy check] -> [build] -> [independent review]
           -> [hyodo check (fail-closed)] -> [hyodo event record + SARIF]
           -> [pull request] -> [a person merges]
```

## Developer Preview quickstart (source checkout)

Factory is a **Developer Preview**. It runs from a source checkout of this
repository. It is not part of the published `hyodo` package: the package on
PyPI is HyoDo Core, and Factory is the example harness in this directory.
Nothing here needs a package install, an account, or any other project.

You need `git` and Python 3.11 or newer. The commands below create files only
in a new temporary directory, and they never run a skill.

First create a temporary directory, clone the reviewed source into it, and
enter it. Nothing is written to the folder you run this from:

```sh factory-preview-clone
preview="$(mktemp -d)"
git clone https://github.com/lofibrainwav/HyoDo.git "$preview/HyoDo"
cd "$preview/HyoDo"
git checkout --detach 6e7b33e9b9a6654de95b9eade7f053cf51f6e4ce
```

Then, from the checkout root, discover two skills that share a name, register
one, and ask Factory to route a task. Put `--root` before the subcommand, and
set `PYTHONPATH` so Python can import the checkout's `hyodo` package:

```sh factory-preview-run
export PYTHONPATH="$PWD"
hyodo_factory() { python3 "$PWD/examples/factory-loop/hyodo_factory.py" "$@"; }

work="$(mktemp -d)"
for side in a b; do
  mkdir -p "$work/skills-$side/verify-demo"
  printf -- '---\nname: verify-demo\ndescription: Verify demo output\ncategory: quality\n---\n# Verify demo (%s)\nCheck the output and report what was observed.\n' "$side" \
    > "$work/skills-$side/verify-demo/SKILL.md"
done

echo "== doctor: a fresh workspace has nothing registered"
hyodo_factory --root "$work/ws" doctor | grep '"status"'

echo "== discover: same name, different bytes"
hyodo_factory --root "$work/ws" discover verify \
  --search-root "$work/skills-a" --search-root "$work/skills-b" \
  | python3 -c 'import json,sys; [print(c["skill"], c["status"], c["resolution"]) for c in json.load(sys.stdin)["conflicts"]]'

echo "== add one source, then route a task"
hyodo_factory --root "$work/ws" add "$work/skills-a" > /dev/null
hyodo_factory --root "$work/ws" route "verify the demo output and report the outcome" \
  | python3 -c 'import json,sys; d=json.load(sys.stdin); print("categories:", d["inferred_categories"]); print("selected:", d["selected_skills"])'

echo "== gaps: the other copy is still reported"
hyodo_factory --root "$work/ws" gaps "verify the demo output and report the outcome" \
  --search-root "$work/skills-b" \
  | python3 -c 'import json,sys; d=json.load(sys.stdin); print([(c["skill_id"], c["status"]) for c in d["source_conflicts"]])'
```

What you should see:

- `doctor` reports `UNOBSERVED`: nothing is registered yet, so there is
  nothing to be healthy.
- `discover` prints `verify-demo DIVERGENT HOST_DECISION_REQUIRED`. Two files
  with the same name but different bytes are two sources. Factory reports the
  difference and never picks one for you. Identical bytes would print `ALIAS`.
- `route` selects the one skill you registered, `skills-a/verify-demo`.
- `gaps` still lists the unregistered copy as `DIVERGENT`.

A skill declares its category in its frontmatter (`category: quality` above).
Valid values are `engineering`, `orchestration`, `simplification`, `design`,
`craft`, `quality`, `security`, `knowledge`, `research`, `office`, `creative`,
and `evaluation`. Without one, Factory guesses from the skill name and
description and falls back to `engineering`. A guessed category is only a
label: it never helps a skill get selected. Any other value is ignored like a
missing one; `add` and `update` print a warning on stderr naming the skill and
the valid values.

`route` selects a skill only when the skill's own metadata is relevant to the
task. It compares the task's words with the skill's name, description, and
declared capabilities, deterministically and without reading the skill body.
A selected skill needs a minimum score and at least two pieces of evidence: two
shared words, or one shared word plus a category the skill's author declared
and the task (or the `--profile`'s `active_categories`) names. One shared word
is enough only when it is distinctive: it appears in at most two skills of the
catalog and sits in the skill's own name or its "Use when ..." clause (for
example "branch" for `finishing-a-development-branch`). Very common filler words
("new", "add", "start", ...) never count. The plan's `relevance` field
lists each score, the cutoff, the pinned skills, and every skill it dropped
with the reason; `gaps` repeats that reason per skill as `route_reason`.

A skill is pinned (selected regardless of relevance) only by an evaluator
recommendation, a profile's `preferred_skills`, a host taste preference, or by
naming it exactly in the task: its full id (`superpowers/writing-plans`) or its
full multi-word name (`writing-plans`). A one-word name such as `review` is an
ordinary word and pins nothing, and neither does a module name. The text of an
exact pin and module names are not relevance evidence either, so naming
`superpowers/writing-plans` does not make "superpowers" select
`using-superpowers`.

Korean tasks: skill metadata is usually English, so the router carries a small
glossary of Korean developer terms (`_KO_GLOSSARY` in `factory/router.py`, for
example test, bug, error, fix, cause, review, request, plan, branch, merge,
verify, parallel, agent, skill). A Korean word that starts with a glossary term is
compared through that term's English word; particles and verb endings after it
are ignored. A term of fewer than three syllables must be followed by the end of
the word, another term, or a particle or ending, so a longer word that merely
starts with it (a certificate exam starting with "feature", "sheriff" starting
with "security") is not read as the term; a short list covers the few words that
still slip through. Homonyms remain: the glossary cannot tell a piano chord from
code or a movie review from a code review. The task then goes through the same relevance check, thresholds,
and cap as an English task, and the plan lists the terms it used under
`relevance.glossary_terms`. The glossary is fixed and is not a translator: words
it does not list are not compared. It started as general developer vocabulary
and was then extended and pruned while looking at the Korean and mixed task sets
under `tests/fixtures/factory_routing/`, so the numbers measured on those sets
are in-sample, not evidence about Korean tasks in general.

A word is comparable with the metadata when it is ASCII (English words, but also
numbers and acronyms) or a Korean word that starts with a glossary term. A task
whose words are at least half ASCII is measured whenever it has a content word
that can be compared, an English word or a glossary term; for an all-English task
this is the same rule as before the glossary. A mostly Korean task is measured
only when it shows it is software work: the glossary recognizes a developer term
(such as test, bug, error, review, branch, merge, agent, skill), or the task
contains a standalone English word that is part of the catalog's own skill
metadata (acronyms, brands, and numbers such as SNS, KTX, 2025 do not count). It
also needs half of its words comparable or at least two glossary terms. General
words such as plan, check, write, or analyze, and homonyms such as feature,
security, or deploy (distribution), also describe trips, contracts, and diets,
so they alone do not make a task measurable. Otherwise (including a task in
another language, or only filler such as "do it"),
`relevance.state` is `UNOBSERVED` and `relevance.unobserved_reason` says why
(`no_content_words`, `no_developer_terms`, `too_few_comparable_words`). Then
`route` selects only pinned skills and skills whose author-declared category is
named by the task's own words through Factory's intent keywords (which include
Korean) or by the `--profile`'s `active_categories`; the glossary's English
words never name a category there. It never presents a skill it could not score
as selected, and reports the relevance thresholds as `null` because none were
applied.

One consequence: a Korean task that the glossary makes measurable no longer
reaches that whole-category fallback. A natural Korean design request on a
catalog whose skills carry few descriptive words (only a declared category)
selects what its English equivalent selects, which can be nothing, where it
used to pull in every skill of the named categories and assemble the design
pipeline. Name the skills you want by id (`module/skill`) to select them.

`route` prints a notice on stderr whenever relevance was not measured or no
skill was selected, with the reason (no content words, only general Korean
words, how many words were comparable, or that no skill passed the relevance
check) and what you can do: name a skill id, or declare `category:` in the
skill's frontmatter and name that category in the task or through `--profile`.
A task that is not English is also told that skill metadata is usually English.

Workspaces registered before `category_declared` was recorded in `lock.json`
show those skills under `relevance.category_declaration_unknown`, and `doctor`
warns `category_declaration_unobserved:<skill>`. Until you re-read the module
with `hyodo_factory --root <ws> update <module>`, their declared categories do
not count as evidence.

Lexical overlap is a review signal, not an understanding of the task: a
paraphrase that happens to share words with another skill's description can
still pull that skill in. To measure routing on a fixed, labeled task set, run
`python examples/factory-loop/routing_eval.py`; to measure your own task file
in the same format, add `--tasks PATH` (its `catalog.path` resolves against that
file's directory, or against `--catalog-dir`).

What this preview does and does not establish:

- It shows discovery, routing, and conflict reporting on files you can read.
  It does not show that any skill is good, safe, or trusted.
- The host owns execution. `run` can start a host-supplied command and a
  separate verifier. That path is **experimental**, and it needs the host's own
  authorization and isolation. The verifier reports contract-level isolation
  and marks process credential isolation as unproven.
- A configured adapter or a matching source hash each establish one narrow
  fact. Neither shows that a host session is connected or verified. No host
  is listed as verified here.
- `hosts` reports what each host's configuration plan says. It never starts a
  host.

When you are done, delete the two temporary directories (`"$preview"` and
`"$work"`).

When the pinned revision changes, update it in this file, in the root
`README.md`, and in the site page together. `tests/test_factory_preview_docs.py`
checks that they agree and runs the block above.

## Architecture: HyoDo Core vs. Pluggable Factory Harness

- **HyoDo Core (`hyodo/`)**: Immutable, host-neutral trust, evidence, policy,
  and 6-virtue (`眞·善·美·仁·孝·永`) attestation engine. Never coupled to any
  external skill repository name or path.
- **Factory Harness (`examples/factory-loop/`)**: Replaceable host-side module
  manager (`factory/`, `adapters/`, `profiles/`, `hyodo_factory.py`) that mounts
  and unmounts external skills (`Agent Skills` `SKILL.md`, `Claude Code Plugins`
  with hooks/binaries like `gstack`, or zero-authority external evaluators like
  `JEV`) as hot-swappable parts.

```text
examples/factory-loop/
├── hyodo_factory.py          # Thin CLI entry point & backward-compatible facade
├── factory-loop.sh           # Reference unattended shell runner
├── factory/
│   ├── contracts.py          # ModuleRecord, SkillUnitSpec, PermissionBoundary
│   ├── registry.py           # .hyodo/factory/registry.toml & lock.json
│   ├── lifecycle.py          # add / enable / disable / update / rollback / remove / doctor
│   ├── router.py             # Progressive Disclosure natural-language router
│   └── runner.py             # Fault-isolated modular runner
├── adapters/
│   ├── agent_skills.py       # Standard SKILL.md / AGENTS.md loader
│   ├── claude_plugin.py      # Hook / binary / runtime plugin loader
│   └── external_evaluator.py # Zero-authority external evaluator adapter
└── profiles/
    ├── minimal.toml
    ├── development.toml
    ├── design.toml
    └── research.toml
```

## Claims (honest)

- HyoDo **runs the gates itself** (`hyodo check`). It never accepts a "tests
  passed" claim from the builder or the reviewer, so there is nothing for a
  hallucinated report to fool.
- `hyodo check` exits **0** only when at least one configured gate ran and all
  passed, **1** when a gate failed, and **2** when no executable gate ran.
  Exit 2 is UNOBSERVED. It is not a lie detector; it is the honest answer when
  there was nothing to observe. UNOBSERVED is never green.
- `hyodo policy check` evaluates one recorded event against `policy.toml`.
  HyoDo does not intercept tool calls by itself; the host (this script, an MCP
  middleware, a harness hook) must enforce a DENY.
- `hyodo event record` stores digests, not payloads, by default.
  `hyodo report --format sarif` renders a SARIF 2.1.0 file from that ledger.
- `hyodo eye` is **ephemeral** visual evidence: it deletes the capture after a
  TTL and records a perceptual hash plus a destruction proof. It does not
  attach screenshots to pull requests. If your loop needs a screenshot in the
  PR, that is host work.
- Branching, building, reviewing, opening and merging the PR are **host-owned**.
  HyoDo observes, validates, records, and measures. It never authorizes a
  merge. See [`docs/PRODUCT_BOUNDARY.md`](../../docs/PRODUCT_BOUNDARY.md).
- The trust ladder's `AUTO_RUN` stage is not authority either. The harness can
  build an approval *request* (`issue_host_approval_request`, schema
  `hyodo.factory-approval-request/v1`), but it cannot vouch for who approved
  it. `AUTO_RUN` promotion and every `auto` execution require an
  `authority_verifier` callable supplied by the host, for example one that
  checks a passkey-signed approval in the host's own approval system. Without
  one, a skill stops at `TRUSTED` / `ASK_COMMANDER`.
  `.hyodo/factory/trust_state.json` is a cache that any local process can
  rewrite. Its digest detects corruption, not forgery. Its `trust_stage`,
  `verifier_status` and `eval_verdict` can only block a run, never allow one:
  execution re-asks the host's verifier every time.
- The approval request binds the skill's `SKILL.md` hash, its permission
  boundary, the module source path, a digest of every file in the module tree
  (relative path, executable bit and content; only the module root's own
  `.git/` is left out, so nested `.git/` or `.hyodo/` directories are hashed;
  a symlink anywhere in the tree makes the module unbindable), the exact
  command the host will run (`None` for a run with no subprocess command), and
  the restrictions the host attests it enforces. Any difference blocks an
  `auto` run. A changed module tree or source path also demotes the skill's
  trust to `VERIFY`.
- An `auto` run re-checks the permission and every binding immediately before
  each skill's process starts, not once per wave, because an earlier skill in
  the same run can change files. A command then runs with
  `CLAUDE_PLUGIN_ROOT` / `CLAUDE_SKILL_DIR` pointing at a private, read-only
  copy of the module tree whose digest matched the approval at that moment;
  the copy is re-hashed after the run and discarded, and a change to it is a
  violation. What is observed is only that the copy was provided and was
  unchanged afterwards, never which files the process read, so outputs say
  `executed_from: MODULE_SNAPSHOT_PROVIDED` with `module_snapshot_coverage:
  UNOBSERVED`. When the command line visibly names the original module
  directory it says `ORIGINAL_PATH_REFERENCED` instead; a command that reaches
  the original another way (a split or computed path) is not detected. What
  remains open: such a command reads the original, which can change after the
  check; a process running as the same user can make the copy writable again
  (that is detected afterwards, not prevented); and files outside the module
  tree are not bound at all.
- What the runner enforces, per skill, is in `boundary_enforcement` on every
  skill output: `subprocess_exec` is `ENFORCED` (pre-exec gate for host
  commands); `filesystem_write=false` is `PARTIAL` (workspace files only, by
  POSIX write bits plus snapshot rollback, which unlinks and recreates a
  changed file instead of writing or chmod-ing through it and records a planted
  hard link as `hardlink_planted`; directories are reported, not restored:
  a file replaced by a directory, or a directory made read-only, is reported
  as `restore_failed` and left for a person to repair, and a removed directory
  is recreated (with default permissions) only as far as needed to put its
  files back; `.git/`, `.hyodo/` other than
  `.hyodo/factory/`, and paths outside the workspace are not covered); `network_access=false`,
  `browser_automation=false` and declared `allowed_paths` / `allowed_tools`
  are `UNENFORCED` (proxy variables are dropped and
  `HYODO_FACTORY_NETWORK_DISABLED=1` is set, which stops nothing; the
  allowlists are never evaluated). `auto` execution is refused while a
  boundary relies on a `PARTIAL` or `UNENFORCED` restriction, unless the host
  passes `host_enforced_restrictions` (for example because it runs commands in
  a network-isolated sandbox). Only those five names are accepted; the claim
  is reported as `HOST_ATTESTED`, not as something HyoDo observed, is bound
  into the approval request, and is recorded in agent events (`meta.tags`) and
  orchestration observations (`evidence_refs`). A write that a parallel wave
  makes is rolled back and recorded once for the wave with
  `attribution=UNOBSERVED`, because which skill wrote it is not observable.
- Every skill command runs in its own process group, and the whole group is
  killed when the skill exits (`descendants_killed_after_exit: true` when
  something was still running) or times out (then also
  `process_group_killed_on_timeout`; the killed group includes the skill
  process itself). Then `.hyodo/factory/` (registry, lock, trust
  cache, `host_taste.json`) is compared with its state before the skill ran:
  any change, including a planted symlink, is rolled back and recorded as
  `factory_state_write_forbidden`. This holds for read-only and write-allowed
  skills, and also when the wave ends in an exception. It does not cover a
  process that left the skill's process group (for example with `setsid`) or
  any other process running as the same user: such a process can still write
  there later, and that is not detected.
- `hyodo_factory.py run` exits `0` only when every routed skill actually
  executed and passed and an independent verifier (`--verify-cmd`) ran and
  passed, `1` on a fault, permission violation, failed build or failed/held
  verifier, and `2` (UNOBSERVED) otherwise. The result's `run_verdict` says
  which.
- `--selective` / `selective_activation=True` is task-scoped: it enables only
  the task's skills for the run and restores every module's and skill's
  previous `enabled` flag afterwards, also when the run raises. The run lock
  is held from before the activation until after the restore. A failed
  restore is reported (`registry_state_after_run: RESTORE_FAILED`, verdict
  `FAIL`) and the run's result is still returned.
- Personal Taste provenance is reported as it is: only rules from
  `.hyodo/factory/host_taste.json` or explicit feedback are `HOST_CONFIGURED`
  and handed to subprocesses as `HYODO_HOST_PERSONAL_TASTE_JSON`. A chosen
  profile's rules are `PROFILE_DEFAULT`. Gap analysis without `--profile` uses
  no profile (`"profile": "auto"`).
- `add` and `update` record each module's origin in `lock.json` (`origin`):
  source path, git remote URL (userinfo, query string and fragment removed),
  commit, dirty flag, and the module tree digest. `doctor` reports
  `module_tree_drift` and `module_origin_drift` for enabled modules and lists
  every module's state in `module_provenance` (`UNCHANGED`, `DRIFTED`,
  `UNRECORDED`, `UNBINDABLE`). An unrecorded or unbindable module, or an
  empty registry (`no_modules_registered`), makes `doctor` report
  `UNOBSERVED` with a warning; the CLI exits `0` HEALTHY, `1` DEGRADED, `2`
  UNOBSERVED. Nothing here verifies how many external repositories or skills
  exist anywhere; no such count is claimed.
- `doctor`'s `status` covers only what `status_scope` names: registry state,
  content integrity, the recorded upstream origin and, only when
  `--host-skill-root` is given, host copies that differ from the registered
  content. A tree digest that still
  matches proves only that a copy did not change after it was added, so a
  module without a recorded clean git commit (`recorded_upstream` is
  `NO_GIT_ORIGIN`, `DIRTY_AT_RECORD`, `NOT_IN_COMMIT` for untracked or
  ignored module files, `LOCAL_COMMIT_ONLY` for a commit with no recorded
  remote, or `UNRECORDED`) makes `doctor`
  `UNOBSERVED` (`module_upstream_unrecorded:<id>|<state>`), never `HEALTHY`;
  so does a registered module whose source directory is gone
  (`module_source_missing:<id>`), enabled or not.
  Everything else is a separate axis under `axes` and never raises the status:
  `install` (`PRESENT`/`MISSING`); `host_connection`, `CONNECTED` only when a
  root passed with `--host-skill-root` serves exactly the registered
  `SKILL.md`, judged per root so one drifted root is drift even when another
  is `CONNECTED` (`DRIFTED` is a problem, `ABSENT` a warning, `SHADOWED` a
  warning when the copy is exactly another registered skill's, no root
  `UNOBSERVED`; a root that is not a readable directory is
  `host_root_unreadable`, not `ABSENT`); `execution`, from
  `.hyodo/orchestration-observations.jsonl`, where only rows that name the
  registered `SKILL.md` digest and are not older than the module's current
  registration count and the latest such row decides (`EXECUTED_PASS`,
  `EXECUTED_FAILED`, `DISCLOSED_ONLY`, `STALE_CONTENT`, `UNOBSERVED`). A row
  also has to join an event in the existing agent ledger
  (`.hyodo/agent-events.jsonl`) with the same `event_id`, `run_id` and
  `tool.name` equal to the skill id and the same timestamp, one-to-one (an
  event that two rows name, or that the ledger holds twice, corroborates
  neither), which is what the harness runner writes
  for every skill it runs (`execution_evidence_source:
  AGENT_LEDGER_CORROBORATED`). A row that exists only in the shared sidecar,
  for example from `hyodo observation record` or another host, is
  `UNCORROBORATED_CLAIM` (`execution_claim_uncorroborated:<skill>`), never
  `EXECUTED_*`. Both files are plain local files: a process running as the
  same user that writes matching rows to both is not detected, so this is
  corroboration, not authentication;
  `independent_verification` and `trust_stage`, read from the trust cache
  without the demotion write, and `INVALIDATED` / `VERIFY` once the content,
  tree, version or source path changed; `helped`, always `UNOBSERVED`
  because the harness has no outcome evidence; and `upstream_verified`,
  `UNOBSERVED` because `doctor` does not contact the remote.
  `registry_view_out_of_sync:registry.toml` means `registry.toml` no longer
  matches `lock.json` (the state; the TOML is its rendered view), for example
  after an interrupted write; the next lifecycle write re-renders it. An
  unreadable trust cache, observation file or host copy makes that axis
  `UNOBSERVED` with a warning instead of failing the whole report. These
  evidence warnings are not treated as skill defects by gap analysis.
- `verify-upstream <module>` runs `git ls-remote --heads --tags` against the
  recorded remote and never fetches into the module. The remote URL comes from
  the module's own git config, so a URL that starts with `-` or uses `ext::`
  is refused (`remote_url_refused`; only https, ssh, git and scp-like remotes
  are asked), no credential helper or `GIT_ASKPASS`/`SSH_ASKPASS` is used, git
  runs from a neutral directory without the module's fsmonitor hook, and it
  never waits for a credential
  prompt. It exits `0` only for
  `VERIFIED_AT_REF` (the recorded commit is a branch or tag tip there) and `2`
  otherwise: `COMMIT_NOT_A_REF_TIP` (possibly an older commit, so not proof of
  tampering) or `UNOBSERVED` (no recorded commit or remote, or the remote
  could not be reached). A local path or `file://` remote is `LOCAL_REMOTE`:
  a module vouching for itself is not an independent check. It does not
  compare file contents; that is the module tree digest, a separate check.
  Known limits: a run that reuses a `run_id` keeps the first run's evidence
  (the runner refuses the conflicting rows), and a skill whose agent event
  could not be written reads `UNCORROBORATED_CLAIM` (fails closed).
- A run that is killed leaves `.hyodo/factory/run.lock` behind. The lock
  records the owner's pid and host, and the run records each skill's process
  group under `.hyodo/factory-run-state/`. A lock counts as stale only when
  what is checked holds: that pid no longer exists on this host and no group
  in that record has a live member. The record itself can be erased by a skill
  that kills the harness first (see the next item), so this is not proof that
  every skill of the run is gone. Then the next run fails with
  `STALE_RUN_LOCK:<pid>` and
  `doctor` reports `stale_run_lock:<pid>`; while a group is still running it is
  `ORPHANED_SKILL_PROCESSES` / `orphaned_skill_processes` instead. A killed
  `--selective` run also shows as `selective_activation_not_restored:<run_id>`.
  Recover with
  `python examples/factory-loop/hyodo_factory.py --root <workspace> recover-stale-lock`.
  It runs under the same lifecycle lock that taking a run lock needs, so no new
  run can start halfway through, and in this order: confirm the lock is still
  the same stale lock, restore the flags that run's own `--selective` record
  holds (records are kept per run id, so one run never consumes another's),
  clear that record, append a receipt to `.hyodo/factory/lock_recoveries.jsonl`,
  and remove the lock last. A lock from another host or with a running pid is
  never removed, and one with a running recorded group is never removed
  automatically: only the explicit, receipted `--discard-process-group-record`
  flag can remove it, after the operator has inspected the processes. Messages
  name an inspection
  command (`ps -A -o pid,pgid,command`, PGID column), never a kill command.
- The process-group record under `.hyodo/factory-run-state/` is harness state:
  a skill run that changes it is rolled back and recorded as
  `factory_state_write_forbidden`, like `.hyodo/factory/`. Any other process
  running as the same user can still write it, and so can a skill that kills
  the harness before the post-run check. Erasing the record can let recovery
  proceed while that run's skills are still alive; forging it can block
  recovery. A group id that no skill can have (`<= 1`, the checking process's
  own group or session, or one this user may not signal) or an unreadable
  record makes the lock `UNKNOWN` (`process_group_record_invalid`, doctor
  `run_state_record_invalid:<pid>`), never `ORPHANED`. After inspecting the
  processes yourself, clear such a record, or one naming groups that are not
  this run's skills, with
  `recover-stale-lock --discard-process-group-record`. It is never applied
  automatically, it still requires the owner pid to be gone on this host, and
  the receipt records the discarded record's content.
- Waiting for the lifecycle lock is bounded: after
  `HYODO_FACTORY_LOCK_TIMEOUT_S` seconds (default 30) a run or lifecycle
  command fails with `LIFECYCLE_LOCK_BUSY` instead of waiting forever on a
  process that holds `.hyodo/factory/lifecycle.flock`.
- `hosts` inspects local connect/MCP configuration plans only. It never runs a
  host, so `live_contract` is `UNOBSERVED` and `verified_live_contract` is
  `false` for every host.

## Files

| File | Owner | What it is |
|---|---|---|
| `queue.md` | host | Frozen feature contracts: goal, non-goals, mock, gate names. |
| `policy.toml` | host, evaluated by HyoDo | Night-shift fence: `max_steps`, `allowed_tools`, `blocked_path_globs`. |
| `factory-loop.sh` | host | Reference queue entry point; `factory_queue.py` owns the checkpoint and calls the host hooks and HyoDo CLI. |
| `hyodo_factory.py` | host | Modular skill harness CLI (`add`, `list`, `enable`, `disable`, `update`, `rollback`, `remove`, `doctor`, `route`, `discover`, `hosts`, `run`, `recover-stale-lock`) and 6-lens workspace bridge. |

## Modular Skill Lifecycle CLI (`hyodo_factory.py`)

Run these from the checkout root with `PYTHONPATH` set as in the quickstart
above. `--root` is a global option, so it goes before the subcommand.

```bash
export PYTHONPATH="$PWD"

# Discover compatible skill packages across external roots or catalogs
python examples/factory-loop/hyodo_factory.py --root . discover "security" --search-root /path/to/skills

# Attach external skill repositories or evaluators (auto-detects adapter)
python examples/factory-loop/hyodo_factory.py --root . add /path/to/gstack
python examples/factory-loop/hyodo_factory.py --root . add /path/to/mattpocock-skills

# List installed modules and active sub-skills
python examples/factory-loop/hyodo_factory.py --root . list

# Enable only a specific sub-skill (plus its required intra-module dependencies)
python examples/factory-loop/hyodo_factory.py --root . enable gstack/qa --only

# Disable a module or sub-skill
python examples/factory-loop/hyodo_factory.py --root . disable gstack/qa

# Update or rollback a module atomically
python examples/factory-loop/hyodo_factory.py --root . update gstack
python examples/factory-loop/hyodo_factory.py --root . rollback gstack

# Verify dependencies, content digests, script syntax, and path containment
python examples/factory-loop/hyodo_factory.py --root . doctor

# Also read back what a host serves (repeatable; read-only)
python examples/factory-loop/hyodo_factory.py --root . doctor --host-skill-root ~/.claude/skills

# Read-only supply-chain check: is the recorded commit a branch/tag tip at its remote?
python examples/factory-loop/hyodo_factory.py --root . verify-upstream gstack

# Inspect host connection and support matrix (Claude Code, Cursor, Codex, Antigravity)
python examples/factory-loop/hyodo_factory.py --root . hosts

# Route a natural-language task using Progressive Disclosure and slot deduplication
python examples/factory-loop/hyodo_factory.py --root . route "Audit root cause and run browser QA"

# Execute a modular run with isolated subprocesses and independent verification
python examples/factory-loop/hyodo_factory.py --root . run "Implement feature with TDD" --verify-cmd "pytest -q"

# Detach a module and clean up registered hooks and manifest entries
python examples/factory-loop/hyodo_factory.py --root . remove gstack
```

## Quick try (`factory-loop.sh`)

```bash
# From a checkout that has .hyodo/gates.toml (run `hyodo init` first):
cp examples/factory-loop/queue.md examples/factory-loop/policy.toml .
bash examples/factory-loop/factory-loop.sh --dry-run
```

The dry run prints the stages without creating a worktree, writing checkpoints,
or running hooks. The shell entry point uses Python 3.10+ (`python3`, or set
`FACTORY_PYTHON` to the desired interpreter) and a POSIX file lock.

Before the first unattended run, approve the gate command set once, with a
person watching: run `hyodo check` interactively in the checkout and accept
the commands it shows. In a non-interactive shell HyoDo skips gates whose
command set nobody has approved and reports UNOBSERVED (exit 2). The runner
never sets `HYODO_GATES_TRUST_ALL=1` for you; pre-approving every command
blindly is exactly the kind of green this loop exists to refuse.

For a fresh worktree the approval must target its planned path, not the parent
checkout. Inspect `hyodo gates trust show --root <worktree> --config-root
<checkout>` and approve only the exact fingerprint after operator review.
Every gate named by the queue entry must be configured and observed passing
on the exact candidate; a sampled fallback or another passing gate does not
satisfy the entry.

A real run needs four host hooks and a pinned publication destination:

```bash
FACTORY_BUILD_CMD='your-agent build --item csv-export' \
FACTORY_REVIEW_CMD='your-agent review --adversarial --fresh-context' \
FACTORY_PR_TARGET='provider:immutable-repository-id' \
FACTORY_PR_BASE_REF='refs/heads/main' \
FACTORY_PR_HEAD_REF='refs/heads/factory/csv-export' \
FACTORY_PR_READ_CMD='/path/to/read-draft' \
FACTORY_PR_CMD='/path/to/find-or-create-draft' \
bash examples/factory-loop/factory-loop.sh
```

The builder must commit the intended change in the allocated worktree. A failed
or interrupted build is preserved for the operator; the loop does not guess
whether the partial change is complete. The reviewer must review the fixed
commit in a separate context. The PR hook must verify the requested remote base
and head, find the existing draft before creating one, and return success only
after readback. A bare `gh pr create` is not a retry-safe hook.

`FACTORY_PR_READ_CMD` is read-only. It must check the actual provider repository
identity, both refs, and matching PRs in all states. Its only stdout is a JSON
object with `target`, `base_ref`, `head_ref`, `base_sha`, `head_sha`, `state`,
`draft_id`, `draft_base_sha`, and `draft_head_sha`. Return `NO_DRAFT` only after
observing that no matching PR exists; set all three `draft_*` fields to `null`
in that case. An absent head ref is `head_sha: null`. Return `OPEN_DRAFT` only
for one open draft and supply its stable ID and observed SHAs. Ambiguous or
unreadable results must fail, not masquerade as absence. The remote base must
match the allocation's `FACTORY_PR_BASE_SHA`. The publication hook must recheck
the same destination and SHAs immediately before external writes.

When the PR hook fails or the process exits after validation, run the same
command again. The queue item and worktree are reused only if the checkpoint
matches the queue entry, policy, exact commit, gate configuration, ledger, and
SARIF. The runner refuses remote destination or ref drift, and calls no write
hook if the exact draft already exists. The PR hook gets the same `FACTORY_CANDIDATE_SHA` and
`FACTORY_EVIDENCE_RUN_ID`, with a new `FACTORY_RUN_ID` for the retry. The loop
never force-pushes, resets a branch, or adopts a worktree without a checkpoint.
If the sealed commit or evidence changes, it stops; use a separately reviewed
queue attempt for the new candidate. Checkpoints and per-invocation receipts
live under `hyodo-factory-queue/` in the repository's common Git directory.
The runner uses Core's event-recording replay check before sealing an existing
ledger entry. If the ledger changes while the report is generated, it stops
instead of pairing the report with the newer ledger.
These local records are not signatures, approvals, or cross-host locks. Hooks
must remain synchronous; the loop does not track detached work.

What the exit codes mean for the night shift:

| Exit | Meaning | What the loop does |
|---|---|---|
| 0 | item reached the PR stage, or the queue was empty | move to the next item, or stop |
| 1 | reviewer, a gate, or the policy said no (FAIL / DENY) | leave the branch, keep the item open |
| 2 | UNOBSERVED (no gates, unapproved gate set, no policy, no hook) | stop the loop; a person looks in the morning |
| 3 | the policy answered ASK (operator decision required) | stop the loop; a person decides in the morning |

DENY, ASK, and UNOBSERVED are three different answers and the loop keeps them
apart, exactly as `hyodo policy` does (`0` ALLOW · `1` DENY · `2` UNOBSERVED ·
`3` ASK).

## What this example deliberately leaves out

- A builder or reviewer implementation. HyoDo is model-agnostic; the loop
  works with any agent that can run inside a worktree. The reviewer must run in
  a separate process with a fresh context, assuming the build is wrong.
- Screenshot attachment or visual diffing in the PR.
- Anything that marks a queue item done. A person does that after the merge.
