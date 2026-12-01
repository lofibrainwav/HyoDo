# Native host adapters

HyoDo separates three facts for every host:

| Fact | Meaning |
| --- | --- |
| `platform_contract` | The host documents a hook surface. |
| `hyodo_adapter` | This package can normalize the host payload. |
| `live_canary` | This exact installed host emitted a payload through HyoDo. |

Cursor and Codex currently have documented hook contracts. HyoDo's native
adapters normalize their tool hooks into `hyodo.agent-event/v1`:

- Cursor: `preToolUse`, `postToolUse`, `beforeShellExecution`,
  `beforeMCPExecution`, `afterShellExecution`, `afterMCPExecution`, and
  `afterFileEdit`.
- Codex: `PreToolUse` and `PostToolUse`.

The adapters do not claim coverage for events that the current HyoDo v1 event
schema cannot represent. Cursor and Codex subagent lifecycle events, and
Codex `PermissionRequest`, therefore return an explicit unsupported reason;
callers must surface that as `UNOBSERVED`. They are not silently converted to
tool calls or model responses.

The observation adapters are pure mappers. They do not append to the ledger
or evaluate policy. The CLI remains responsible for validation, policy, and
recording; the native response adapters serialize a policy decision into the
host's stdout contract:

- Cursor: `--native-response` emits `permission` and optional `updated_input`.
- Codex: `--native-response` emits `hookSpecificOutput` with
  `permissionDecision`/`updatedInput` or `PermissionRequest.decision`.

Under `--hook codex --native-response --json`, `policy check` exits 0
whenever it writes a valid envelope, and the decision lives in the JSON
(`ALLOW` -> `allow`; `DENY`, `ASK`, `UNOBSERVED` -> `deny`). Under
`--hook cursor --native-response --json`, the plain exits (0 `ALLOW`, 1
`DENY`, 2 `UNOBSERVED`, 3 `ASK`) are kept.

This proves response serialization only. It does not prove that an installed
host invoked the command or honored the response. Native response adapter
fixtures are `BUILT`; live enforcement remains `UNOBSERVED` until a real host
receipt is captured.

## Host enforcement limits

A HyoDo decision only counts when the host honors it, and every host has a
path on which it does not. Each line below names how it was established:
*observed* (a local run of that host version), *read* (from the host's own
bundled code, not run), or *unobserved*. Local runs do not change
`live_canary` below; no receipt from them is committed to this repository.

Codex (`codex-cli 0.172.0`, observed):

- A hook that fails, times out, is missing, or prints non-JSON output lets
  the tool run. This remains true after HyoDo's exit-0 native response: a
  hook that does not run cannot block on Codex, so keep Codex's own sandbox
  and approval policy as the enforcing layer.
- A hook that exits non-zero is treated as failed and its JSON is ignored,
  unless it exits 2 with a reason on stderr (that blocks). HyoDo's Codex
  native response exits 0 when it writes a valid envelope and carries the
  decision in the JSON; input that is not JSON still exits 2 with no stderr
  reason (known gap).
- A hook that has not been trusted is skipped silently; `codex exec --json`
  shows no warning, and the tool runs.
- Trust is granted per hook entry, bound to the handler (command string plus
  its settings), in the
  user-level Codex config only. Codex refused trust from the command line and
  from a repository `.codex/config.toml`.
- Paths inside an `apply_patch` heredoc run through the shell are not
  extracted; HyoDo's Codex adapter reads only `tool_input.file_path`, so
  `blocked_path_globs` does not see them (known gap). The native
  `apply_patch` tool payload is unobserved. Use Codex's own sandbox and
  approval policy as the enforcing layer for these paths. See
  [`HOST_CONTRACT.md`](./HOST_CONTRACT.md#codex-apply_patch-heredoc-paths).
- Codex's own sandbox and approval policy remain the enforcing layer; a HyoDo
  `ALLOW` was not observed to widen the MCP approval policy (the sandbox was
  tested only without a HyoDo hook).

Claude Code (2.1.332, observed):

- The host default for a hook that fails to run is `"onFailure": "continue"`:
  the tool runs. `hyodo connect claude-code --write` in enforce mode sets
  `"onFailure": "block"` on the HyoDo `PreToolUse` entry; re-run it on
  existing installs. Requires 2.1.295 or later per the host changelog; older
  versions were not tested.
- A shell command is not path-matched: a policy whose `blocked_path_globs`
  blocked `Read` of `secret.txt` still let `cat secret.txt` run through
  `Bash`. See [`HOST_CONTRACT.md`](./HOST_CONTRACT.md).

Cursor (3.28.7, read-only inspection of hook failure behavior):

- A non-zero exit other than 2, a timeout, or empty output is treated as a
  hook failure, and the action proceeds unless the hook sets
  `"failClosed": true`. HyoDo's Cursor native response exits 1 for `DENY` and
  3 for `ASK`, so set `"failClosed": true` on every permission hook.
- Exit 2 blocks the action.
- Cursor also loads hooks from `~/.claude/settings.json` (and from a trusted
  project's `.claude/settings*.json`), so Claude Code hooks can run inside
  Cursor too.

## Live-canary rule

Passing adapter fixtures proves only `hyodo_adapter = BUILT`. It does not prove
`live_canary = OBSERVED`. A canary receipt must include the installed host
version, host event name, HyoDo commit, package install mode, and the resulting
canonical event. Hosted tools or specialized host paths not covered by a canary
remain `UNOBSERVED`.

## Current live-canary state

| Host | `live_canary` | Receipt |
| --- | --- | --- |
| Codex | `UNOBSERVED` | No current receipt; adapter fixtures only |
| Cursor | `OBSERVED` | [Cursor desktop 3.32.24, `preToolUse` for `Read`](./research/CURSOR_LIVE_CANARY_2026-12-01.md) |

The current checkout has no receipt proving that an installed Codex emitted
through HyoDo. The native adapter remains built and can be exercised with
`hyodo event record --hook codex`, but synthetic or manually fed payloads do
not promote `live_canary` to `OBSERVED`. The wiring was written by hand in
the past; `hyodo connect` has no installer for either host.

## Installing a hook is not observing one

A host can require a person to approve a hook before it runs, and Codex does.
Writing the file leaves three distinguishable states:

```text
CONFIGURED      the hook file names HyoDo
TRUST_PENDING   the host has not yet been told to run it
OBSERVED        a payload from that host reached the ledger
```

These subdivide `live_canary`; they are not a fourth provenance axis. Codex
records approval in `config.toml` under `hooks.state`, keyed by hook file path
and snake_case event name, with a hash over the hook's own serialization. The
hash cannot be reproduced from the command text, so the record cannot be
written from outside the host — approval is a human action by design.

An installer must therefore report `CONFIGURED` and `TRUST_PENDING` rather than
"connected", and must say that editing the command invalidates the approval.
`hyodo connect codex` has no installer: it writes nothing, reports
`UNOBSERVED`, and exits 2.
