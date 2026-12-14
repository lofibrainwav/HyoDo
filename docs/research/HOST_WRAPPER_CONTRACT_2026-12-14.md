# Native wrapper contract verification, 2026-12-14

This receipt separates HyoDo CLI execution, installed-host source inspection,
and live callbacks. It covers the bounded host-wrapper fixes in
[issue #746](https://github.com/lofibrainwav/HyoDo/issues/746).
The baseline was HyoDo 4.24.3 at
`0dfebce89e332bb77796a727a7c4f2ecfff990b8`.

## HyoDo execution

The CLI was invoked with synthetic input, temporary policies, and isolated
HyoDo user state. No host or model ran, no hooks were installed, and no trust
record or global setting was changed.

The baseline reproduced four failures: native shadow returned a denial,
unreadable input exited 2 even in shadow, list/object event names raised a
`TypeError`, and post-action events reached a permission serializer that raised
a `ValueError`. Cursor native denial also exited 1, which its hook runner
treats as failure rather than a consumable permission response.

Regression coverage is in
[`test_native_hook_failure_contracts.py`](../../tests/test_native_hook_failure_contracts.py)
and [`test_host_adapters.py`](../../tests/test_host_adapters.py).

| Input or condition | Enforce-mode wrapper output | Shadow-mode wrapper output | What was verified |
| --- | --- | --- | --- |
| Valid `ALLOW` | Native allow envelope, exit 0 | Message-only object, exit 0 | CLI and serialization |
| Valid `DENY` or `UNOBSERVED` | Native deny envelope, exit 0 | Real decision in a message; no permission field, exit 0 | CLI and serialization |
| Valid `ASK` | Codex and Cursor `preToolUse`: deny; Cursor specialized command hooks: ask; exit 0 | Real `ASK` in a message; no permission field, exit 0 | CLI and serialization; no human approval round trip |
| Invalid JSON or empty stdin | `UNOBSERVED`, exit 2 and stderr reason | `UNOBSERVED` message, exit 0 | CLI error path |
| JSON null, list, string, or empty object | `UNOBSERVED`, exit 2 and stderr reason | `UNOBSERVED` message, exit 0 | CLI error path |
| Non-string event name | Explicit mapping error; no `TypeError` | Same observation without blocking | Mapper and CLI |
| Post-action event requested as a native permission check | Unsupported-event error, exit 2 and stderr reason | Unsupported-event observation, exit 0 | No fabricated pre-action authority |
| Canonical event validation failure | `UNOBSERVED`, exit 2 and stderr reason | `UNOBSERVED` message, exit 0 | Validation boundary |
| Hook process cannot start, crashes, or is killed on timeout | No completed HyoDo decision is guaranteed | No completed HyoDo decision is guaranteed | Host failure handling is outside these CLI tests |

Codex `updatedInput` is rejected unless the decision is `ALLOW`; a denial
must not carry a rewrite. Plain CLI decision codes remain 0/1/2/3 when
`--native-response` is absent.

## Installed Cursor source inspection

The installed desktop application reported version **3.32.25**, product
commit `d3b7354f6e7809088c6623719f50cfbdf33a0480`.
The inspected file was
`Resources/app/out/vs/workbench/workbench.desktop.main.js`, SHA-256
`eb15be92cf162206d0448cbffa0156d5f8b3a431fe28dabb030e59cd27266a29`.

This was a read-only inspection, not a callback or a live enforcement test:

- The `preToolUseResponse.ts` and
  `beforeCommandExecutionHookResponse.ts` validators make `permission`
  optional and accept string `user_message`/`agent_message` fields.
- The response merger combines permission values only when a response
  actually contains that field. A message-only response supplies neither an
  allow nor a veto, and does not replace another hook's deny or ask.
- The command runner consumes successful response JSON on exit 0. Exit 2
  produces a denial. Other nonzero exits, startup errors, timeouts, and empty
  output use the hook's `failClosed` setting.
- Invalid JSON or an invalid response shape blocks a permission hook.
  Returning an arbitrary diagnostic object or an empty byte stream is
  therefore not a suitable substitute for a verified shadow envelope.

These findings justify message-only Cursor shadow output without inventing an
`allow` decision. They do not prove a desktop callback for this candidate.

## Documented contracts and version boundaries

[Codex hooks](https://learn.chatgpt.com/docs/hooks) document
`systemMessage` without a permission decision, exit 2 with a blocking stderr
reason, and `updatedInput` only with `permissionDecision: "allow"`.
HyoDo uses the message-only form in native shadow mode.

The [Cursor hooks URL](https://cursor.com/docs/agent/hooks) redirected to the
[Agents Window hooks reference](https://docs.grok.com/build/agents-window/hooks)
when checked. That reference distinguishes its desktop/Agents Window surface
from the Terminal UI. It states that `preToolUse` does not enforce `ask`,
while the specialized command hooks support it. These names do not establish
compatibility with every installed version.

The committed [Cursor 3.32.24 canary](./CURSOR_LIVE_CANARY_2026-12-01.md)
observed one allowed Read callback; it did not test denial or hook failure.
The [Codex 0.154.0 canary](./CODEX_LIVE_CANARY_2026-09-10.md) observed recording
through manually configured hooks. Neither historical receipt proves that
the new candidate is running in the current host.

## A live canary without changing trust policy

Use a disposable project and the host's supported per-invocation or
project-local configuration. Preserve all existing permission/sandbox guards.
Use a harmless marker action to distinguish a blocked action from a skipped
or failed hook. Capture host version, exact hook definition, HyoDo source and
install identity, stdout/stderr/exit status, and the marker result.

Test ordinary allow, explicit deny, message-only shadow, malformed output,
empty output, process failure, and timeout independently. A skipped,
untrusted, or never-invoked hook is `UNOBSERVED`, not a denial success.
Do not forge a trust record, widen approval settings, or infer live behavior
from these serializer tests.
