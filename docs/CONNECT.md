# `hyodo connect`

Wire a coding harness to HyoDo's gates instead of copy-pasting config by hand.
`connect` never re-implements a gate: every file it writes *calls* a `hyodo`
command that already ships in this package (`policy check`, `event record`,
`check`, `safe`).

> **The hook is a signal, not a sandbox.** HyoDo emits `ALLOW` / `DENY` / `ASK` /
> `UNOBSERVED`; the host must enforce it. Overlap `permissions.deny` with
> `.hyodo/policy.toml`. Details: [`HOST_CONTRACT.md`](./HOST_CONTRACT.md).

Default is dry run. Nothing is written until you pass `--write`.

```text
hyodo connect [<target>] [--write] [--yes] [--shadow] [--status] [--root PATH] [--json]
```

- No target: detect harnesses present in this checkout; writes nothing.
- `<target>`: preview (or, with `--write`, perform) that target's writes.
- `--status`: report drift between what `connect` wrote and what's on disk.

## Targets

| Target | File | What it does |
| --- | --- | --- |
| `claude-code` | `.claude/settings.json`, `.hyodo/policy.toml` | Adds a `PreToolUse` hook (`hyodo policy check --stdin --hook claude-code`; in enforce mode the entry carries `"onFailure": "block"`) and a `PostToolUse` hook (`hyodo event record --stdin --hook claude-code`); also bootstraps a permissive starter `.hyodo/policy.toml` when none exists yet, so the hooks have something to evaluate from the first tool call |
| `pre-commit` | `.pre-commit-config.yaml` | Adds the `hyodo-check` repo entry from this project's own `.pre-commit-hooks.yaml` |
| `github-actions` | `.github/workflows/hyodo.yml` | A workflow calling the `.github/actions/hyodo` composite action |
| `cursor` | — | Platform hook contract AVAILABLE; HyoDo adapter BUILT for native tool hooks. `connect` does not fabricate `.cursor/hooks.json`. A historical receipt observes one allowed Read on Cursor 3.32.24; other versions, denial, and failure paths require their own receipt. |
| `codex` | — | Platform hook contract AVAILABLE; HyoDo adapter BUILT for native `PreToolUse`/`PostToolUse`. `connect` writes nothing and reports `UNOBSERVED`. Live canary is **OBSERVED** for `codex-cli 0.154.0` by hand-written wiring (`docs/research/CODEX_LIVE_CANARY_2026-09-10.md`); that receipt describes a manual setup, not a `connect` target. |

A dual-host `allowed_tools` copy file (Claude Code names plus Cursor/demo
names) lives at [`examples/host-policies/`](../examples/host-policies/). It
is an allowlist, not a hook adapter — copying it does not make a live
Cursor/Codex canary observed. For a native hook command, pipe the host payload
to one of these two commands:

- To record what happened: `hyodo event record --stdin --hook cursor` (or
  `--hook codex`). This never returns a host permission response.
- To answer the host before an action:
  `hyodo policy check --stdin --hook cursor --native-response --json` (or
  `--hook codex`). `event record` ignores `--native-response`.

Serialization is verified by fixtures; live host enforcement remains
`UNOBSERVED` until a real callback receipt is captured. The Codex canary
(codex-cli 0.154.0) observed *recording*, not enforcement: it ran `event
record`, and that canary did not observe a host honoring a returned decision.
Later runs on codex-cli 0.172.0 did observe blocking (below).

Both `policy check` native-response modes exit 0 when they emit a valid permission envelope:

- `--hook codex --native-response --json`: `ALLOW` becomes `allow`;
  `DENY`, `ASK`, and `UNOBSERVED` become `deny`. Codex consumes the
  permission JSON on exit 0. Exit 2 with a stderr reason is its separate
  blocking error path (observed on codex-cli 0.172.0).
- `--hook cursor --native-response --json`: `ALLOW` becomes `allow`;
  `DENY` and `UNOBSERVED` become `deny`. `ASK` becomes `deny` for
  `preToolUse`, whose current documented consumer does not enforce ask;
  specialized command hooks keep their native `ask` response.
- Malformed/unreadable input, invalid event types, and unsupported native
  permission events exit 2 with a stderr reason. They do not become ALLOW
  or an uncaught exception. A post-action event cannot grant pre-action
  permission.
- With `--shadow`, stdout is a message-only object and exit is 0, including
  input errors, a wrong `HYODO_AUDIENCE` value, a `--root` that cannot be
  resolved, and an unexpected HyoDo error. An unsupported option still exits 2,
  and so does a wrong `--audience`. No permission or rewrite field is returned. The real
  decision remains in the message; shadow does not substitute `allow`.
- Without `--native-response` and `--shadow`, the plain CLI exits 0/1/2/3 are
  unchanged. With `--shadow`, the exit is 0 unless an option is unsupported.

A hook that cannot start or is killed has no completed HyoDo response.
Codex's own sandbox/approval policy remains necessary; Cursor's
`"failClosed": true` handles hook-process failures in enforce mode.
The [versioned verification receipt](./research/HOST_WRAPPER_CONTRACT_2026-12-14.md)
separates CLI regression results, installed Cursor source inspection, and
historical live canaries.

What each host does when a hook fails, times out, or is not trusted is in
[`HOST_ADAPTERS.md`](./HOST_ADAPTERS.md#host-enforcement-limits).

A host may also refuse to run a hook until a person approves it. Codex does,
and it keeps that approval in `config.toml` keyed by a hash of the hook, so
writing the file is not the same as being connected. See
[`HOST_ADAPTERS.md`](./HOST_ADAPTERS.md).

The adapter boundary is documented in [`HOST_ADAPTERS.md`](./HOST_ADAPTERS.md).
Fixture tests prove `hyodo_adapter = BUILT`; they do not promote
`live_canary = UNOBSERVED` to `OBSERVED`.

Before `--write` changes a file that is not as HyoDo last wrote it, it makes a `.bak`
alongside it, also if only its line ends are different. Only the owner can read the
backup on macOS and Linux; on Windows, and on a disk without access rules such as exFAT,
the system decides. An earlier backup is never replaced: if `.bak` exists with other
content, the new one is `.bak.1`, then `.bak.2`. Everything HyoDo does not own in that
file (other hooks, other pre-commit repos, other keys) keeps its value. If another hook
is in the same group as the HyoDo hook, it stays there with its matcher, and the HyoDo
hook moves to its own group.

The HyoDo hook is recognized by its exact command. Every copy of it is replaced by one
new hook for all tools, so a changed matcher or timeout is lost. If the command has other
options, such as `--root /other`, HyoDo did not write it: `connect claude-code` exits 2
and changes nothing. A command that starts in another way, such as a full path or a
wrapper, counts as another hook. It stays, and also blocks in shadow mode if it did before.

In a JSON file the keys are sorted and the layout is new. Running `--write` twice with
no other change makes no further edits to these files; only the `written_at` time in
`.hyodo/connect.json` changes. A `.hyodo/policy.toml` that already exists — written by
HyoDo before or authored by the operator — is never overwritten; `connect` only creates
one when the file is absent.

The `pre-commit` and `github-actions` targets always enforce (`--shadow` has
no effect on them); only the Claude Code `PreToolUse` gate has a shadow mode.

## Shadow mode

```
hyodo connect claude-code --shadow --write
```

installs the same hooks, but the generated `PreToolUse` command carries an
extra `--shadow` flag. In shadow mode, `hyodo policy check` (and `hyodo event
record`) still evaluate the real policy and print/record the real decision —
stamped `policy.shadow: true` in the ledger — but the hook **always exits 0**,
so nothing is blocked. It's the on-ramp for trust level 0: the evidence graph
fills in while the operator keeps working undisturbed.

For handled input, policy, mapping, validation, and ledger failures, shadow
returns no blocking exit code. This includes missing/invalid policy, malformed
JSON, invalid payload types, and a failed ledger append. A process that cannot
start or is killed has no HyoDo response; the host's failure setting still
applies. Every
one of those cases still prints its diagnostic to stderr — prefixed
`[SHADOW, not blocking]` — and, wherever an event exists to write it onto,
records `policy.shadow: true` with `policy.decision: "UNOBSERVED"` and the
reason (e.g. `policy_missing`), so the evidence graph shows exactly what
would have blocked instead of silently going quiet. Since `connect
claude-code` now also bootstraps a starter `.hyodo/policy.toml` (see above),
a fresh shadow install has a policy to evaluate from the start; a policy
file deleted or moved out from under it afterwards still cannot make shadow
block.

Leave shadow mode with a fresh, non-shadow write:

```
hyodo connect claude-code --write
```

## The Claude Code hook contract

HyoDo's Claude Code `PreToolUse` hook uses two outcomes only: exit 0
(proceed) or exit 2 (block, with the reason on stderr). Claude Code 2.1.332
lists `allow`, `deny`, `ask`, and `defer` as `PreToolUse` permission
decisions, but HyoDo does not emit them, and an `ask` round trip through
HyoDo has not been tested on a live host; treat host-side ASK as unverified.
Because of that, **`ASK` and `UNOBSERVED` are enforced as a hard block** the
moment this hook is installed — a real behavior change, not merely a report
shown later. `PostToolUse` cannot block at all (the tool already ran);
`hyodo event record --hook claude-code` is fire-and-forget there and always
exits 0 once the ledger append succeeds.

| HyoDo decision | Hook exit code |
| --- | --- |
| `ALLOW` | 0 |
| `DENY` | 2 |
| `ASK` | 2 (the hook does not use a third outcome, so ASK is enforced as blocked) |
| `UNOBSERVED` | 2 |
| malformed/unparseable hook payload | 2 |
| hook did not run (missing `hyodo`, timeout, interpreter failure) | no HyoDo exit; the host decides (below) |

A hook that fails to run returns no HyoDo decision. Claude Code's default for a failed
hook is `"onFailure": "continue"`: the tool runs. In enforce mode, `hyodo connect
claude-code --write` sets `"onFailure": "block"` on the HyoDo `PreToolUse` entry, so a
failed hook blocks the tool instead; shadow mode leaves it non-blocking. Installs
written by an earlier HyoDo version do not have it and stay fail-open until you re-run
`hyodo connect claude-code --write`; `hyodo connect claude-code --status` still reports
such an install as in sync, because it compares only the recorded digest, which ignores
line ends. Both behaviours were observed on Claude Code 2.1.332. The host changelog
lists `onFailure: "block"` for command hooks from 2.1.295, so use 2.1.295 or later; how
an older host treats the unknown key was not tested.

The mapped event also carries `actor_id`, set to the hook payload's own
`session_id` — the same value already used as `run_id`. `actor_id` is an
optional, opaque label (`hyodo.agent-event/v1`): it lets the local graph
viewer and `hyodo report --format graph` tell two agents apart within one
run instead of collapsing them into a single row, and HyoDo never derives
identity or authorization from it.

`hyodo mcp continuity` reads that same `actor_id` to count hook-wired hosts:
every distinct value recorded on an `actor: "agent"` event — including one
recorded only under `--shadow` — is a distinct observed host (`source:
"hook"`, identity `hook:<actor_id>`), even though it never appears in the
MCP access ledger. A repository onboarded only through `hyodo connect
claude-code` (no MCP client ever ran) can still reach `coverage_status:
OBSERVED` once enough distinct actors have recorded events — and in that
case its receipt's `reasons` array can be empty (nothing is blocking
`READY`) while its `notes` array still lists `access_ledger_absent` and
`hook_only_observation`, so a reader can always tell no MCP client has ever
connected even on an otherwise-`READY` receipt.

The hook is a signal, not a sandbox. What the mapper copies out of
`tool_input`, what `allowed_tools` / `blocked_path_globs` can actually
see, and what the host still has to enforce are in
[`HOST_CONTRACT.md`](./HOST_CONTRACT.md).

## Exit codes

`connect` with no target, or a `<target>` preview for `claude-code`,
`pre-commit`, or `github-actions`: 0. If an existing file that the target
depends on cannot be read or safely merged, the preview and `--write` both
exit 2 and write nothing. This covers text that cannot be read, and JSON that cannot
be parsed, has the wrong type, has the same key twice in one object, or has a value
that JSON does not define, such as `NaN`. A number that is too big for a float is refused too.

`.pre-commit-config.yaml` is read with PyYAML, the parser that `pre-commit` itself
uses. It must be one block mapping, and `repos` must be a block list, empty, or
absent; `repos: []` and more than 100 nested levels are refused. The new text is read
again before it is written. If anything except the one HyoDo entry would differ, nothing
is written. It is also loaded, as `pre-commit` does, and nothing is written if the loader
refuses it, as for an undefined alias, or does not find the HyoDo entry in `repos`, as
when a later key has the same meaning. Comments, layout and line ends are outside this
check, and stay because the rest of the text is copied. An entry that 4.24.3 wrote with
the wrong indent is repaired; any other invalid YAML is refused. If the
file has HyoDo markers, they must be around exactly the entry that HyoDo wrote; only
its indent and the plain version in `rev` can differ. The `rev` line itself is
rewritten: a comment on it is removed.

`.github/workflows/hyodo.yml` is not merged: an existing file with that name is
replaced. If it is not as HyoDo last wrote it, it is kept as a backup. `connect cursor`
and `connect codex` write nothing and exit 2 (`status: unobserved`), with or without
`--write`. `connect <target> --write`: 0 on success (including "already up to date"), 1
if a per-target confirmation was declined without `--yes`, 2 on an unknown/unsupported
target or a write error. `connect --status`: 0 in sync, 2 when a written file has
drifted from its recorded digest or `.hyodo/connect.json` itself cannot be read
(`UNOBSERVED`).

State lives at `.hyodo/connect.json` (schema `hyodo.connect/v1`): which
targets were written, when, shadow or enforced, and the digest of every file
`connect` wrote — the source `--status` reads back.

## What to commit

`.hyodo/` mixes team-shared policy with per-machine runtime state. Track the
policy files everyone should share; ignore everything `connect` and the
other HyoDo commands write as a local ledger:

| Commit (team-shared policy) | Ignore (per-machine runtime) |
| --- | --- |
| `.hyodo/policy.toml` | `.hyodo/connect.json` |
| `.hyodo/gates.toml` | `.hyodo/agent-events.jsonl` |
| `.hyodo/scan-exceptions.toml` (applies only after each operator approves it) | `.hyodo/reports/` |
| | everything else HyoDo writes under `.hyodo/` (manifests, config, evidence exports, and similar generated files) |

Operator decisions are not in this table because they are not in the
checkout at all: gate approvals, policy trust grants, pairing records, scan
exception approvals, and ledger origin anchors live in per-user state
(`~/.hyodo/state/`, or `$HYODO_STATE_HOME`). Committing a file with one of
those names grants nothing.

A `.gitignore` that keeps the two policy files while ignoring the rest:

```gitignore
.hyodo/*
!.hyodo/policy.toml
!.hyodo/gates.toml
```

## Known limitation

The pre-commit `rev` and the GitHub Actions composite-action ref are pinned
to this checkout's own version string (`v<version>`). `connect` runs with no
network access and cannot confirm that tag is a published, signed release in
`lofibrainwav/HyoDo` — verify it before relying on it in CI.
