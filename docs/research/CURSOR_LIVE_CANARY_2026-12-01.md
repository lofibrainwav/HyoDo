# Cursor desktop Read canary, 2026-12-01

Cursor desktop 3.32.24 (arm64, build `35373c21b6adbc9abeeaff77fdc78e2c008ba8a0`) emitted one `preToolUse` event for `Read`. The host payload also reported version 3.32.24.

The hook used HyoDo 4.24.0 from checkout `5340c8dc24b22149dbd0bf2d3f4a8ed20bd8d5e1`. The virtual environment supplied the CLI entry point and dependencies. An explicit `PYTHONPATH` selected the checkout as the package source.

## Procedure and readback

1. Create a temporary workspace with a random value in `canary.txt`. Copy the [Claude and Cursor example policy](../../examples/host-policies/claude-and-cursor.policy.toml) to `.hyodo/policy.toml`.
2. Configure a version 1 project-local `.cursor/hooks.json` with a command directly under `hooks.preToolUse[]` and `failClosed` set to true.
3. Have the hook retain its stdin locally and pass those bytes to `hyodo event record --stdin --hook cursor --root . --json`. After a successful append, pass the same bytes to `hyodo policy check --stdin --hook cursor --native-response --json --root .`. Only the policy command's stdout and exit status go back to Cursor.
4. Ask the desktop agent to read the file once. Its reply matched the file contents, `b458192a-a6c5-4dd9-be69-ba3c74b506d1`. The recorder reported exit 0. Its event ID matched the host event name and tool-use ID.

## Canonical event

The single ledger entry is reproduced below. Its policy field reads `unevaluated` because the recorder ran before the separate policy check. The run exercised one file read. Denial and hook-failure behavior were outside its scope.

```json
{
  "actor": "agent",
  "actor_id": "97c428f1-6184-4eff-895e-379532617f19",
  "event_id": "cursor:preToolUse:call-b0d37c38-fb37-4932-99c6-3789a61641c7-0\nfc_e2b4a8ba-375f-9927-b96f-6dcba8f5a314_0",
  "evidence_refs": [],
  "io": {
    "bytes_in": 0,
    "bytes_out": 0,
    "input_digest": null,
    "output_digest": null
  },
  "kind": "tool_call",
  "meta": {
    "ephemeral": null,
    "model": null,
    "tags": [
      "host:cursor",
      "host_event:preToolUse"
    ]
  },
  "parent_event_id": null,
  "policy": {
    "decision": null,
    "evaluated_by": null,
    "reason": "unevaluated",
    "rule_id": null
  },
  "run_id": "97c428f1-6184-4eff-895e-379532617f19",
  "schema_version": "hyodo.agent-event/v1",
  "step_index": 0,
  "tool": {
    "args_digest": "1f02499a481c",
    "method": null,
    "name": "Read",
    "paths": [
      "/private/var/folders/5f/98q3zvzn3b597jrb4j0h81g00000gp/T/hyodo-cursor-live-vuozkcxb/canary.txt"
    ],
    "urls": []
  },
  "ts": "2026-12-01T20:42:54.895053+00:00"
}
```

SHA-256 of the original files, including their original formatting:

- Host hook stdin: `21ffeb3ae522cdc2c1b44b05422531056fa04073dae7ed1e353d885679011aa7`
- Canonical JSONL ledger: `8d801b82f9c3c8ff8348edf252613084aa4dcf9b56c2abed1904b56152b9e912`
