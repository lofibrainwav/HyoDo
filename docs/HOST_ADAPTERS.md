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

With `--native-response --json`, both hosts receive valid permission
envelopes on exit 0. Codex maps `ALLOW` to `allow` and the other decisions
to `deny`. Cursor maps `ASK` to `deny` for `preToolUse`, and to `ask`
for its specialized command hooks; `DENY` and `UNOBSERVED` become `deny`.
The plain CLI codes 0/1/2/3 remain unchanged without `--native-response`.

Handled input/mapping/validation errors return `UNOBSERVED`, exit 2, and a
stderr reason. Unsupported post-action permission checks take that same
error path, rather than raising an uncaught serializer exception. Codex
rejects an `updatedInput` rewrite unless the decision is `ALLOW`.

Native shadow emits a message-only object, with the real decision and exit 0:
`systemMessage` for Codex, `user_message`/`agent_message` for Cursor.
It emits neither an allow nor a deny, and no rewrite. The same non-authorizing
shape applies to malformed input, a wrong `HYODO_AUDIENCE` value and an
unexpected HyoDo error; an unsupported option still exits 2. See the
[2026-12-14 verification receipt](./research/HOST_WRAPPER_CONTRACT_2026-12-14.md)
for regression coverage and the installed Cursor schema/merge evidence.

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
  decision in the JSON. Malformed input now exits 2 with a stderr reason;
  native shadow instead emits a non-authorizing message and exits 0.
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
  `"failClosed": true`. HyoDo now returns valid native permission responses
  with exit 0; `"failClosed": true` remains necessary for startup failure,
  crash, timeout, or empty output in enforce mode.
- Exit 2 blocks the action.
- Cursor also loads hooks from `~/.claude/settings.json` (and from a trusted
  project's `.claude/settings*.json`), so Claude Code hooks can run inside
  Cursor too.

The installed Cursor 3.32.25 schema and response merger were also inspected
read-only on 2026-12-14. They accept message-only permission-hook responses
without adding an allow, deny, or ask. This is source inspection, not live
enforcement evidence; the version and bundle hash are in the
[verification receipt](./research/HOST_WRAPPER_CONTRACT_2026-12-14.md).

## Live-canary rule

Passing adapter fixtures proves only `hyodo_adapter = BUILT`. It does not prove
`live_canary = OBSERVED`. A canary receipt must include the installed host
version, host event name, HyoDo commit, package install mode, and the resulting
canonical event. Hosted tools or specialized host paths not covered by a canary
remain `UNOBSERVED`.

## Current live-canary state

| Host | `live_canary` | Receipt |
| --- | --- | --- |
| Codex 0.154.0 | Historical recording `OBSERVED` | [Manual hook recording canary](./research/CODEX_LIVE_CANARY_2026-09-10.md); no enforcement claim |
| Cursor 3.32.24 | One allowed Read `OBSERVED` | [Desktop `preToolUse` receipt](./research/CURSOR_LIVE_CANARY_2026-12-01.md); denial/failure not exercised |
| Current candidate on either host | `UNOBSERVED` | Wrapper tests and installed-source inspection do not establish a new callback |

Synthetic or manually fed payloads do not promote the current candidate's
`live_canary` to `OBSERVED`. The historical wiring was written by hand;
`hyodo connect` has no installer for either Cursor or Codex.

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
