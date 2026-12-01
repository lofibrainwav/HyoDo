# Host Gaps 1·2·3 — Fill Plan

Date: 2026-12-01
Branch: docs/host-gaps-1-2-3

## 1. Cursor Live Canary Collection

**Goal:** Promote Cursor `live_canary` from UNOBSERVED to OBSERVED.

### Procedure
1. On Cursor ≥3.28.7, add to `~/.cursor/hooks.json`:
   ```json
   {
     "hooks": {
       "preToolUse": [
         {
           "matcher": "*",
           "hooks": [
             {
               "type": "command",
               "command": "hyodo policy check --stdin --hook cursor --native-response --json",
               "failClosed": true
             }
           ]
         }
       ]
     }
   }
   ```
2. Trigger one tool call (e.g. Read a file).
3. Collect the ledger event and record these five facts:
   - installed host version
   - host event name (`preToolUse`)
   - HyoDo commit / package version
   - package install mode
   - resulting canonical event
4. Save as `docs/research/CURSOR_LIVE_CANARY_YYYY-MM-DD.md`.

**Done when:** Receipt is committed and `docs/HOST_ADAPTERS.md` Cursor row is updated to OBSERVED.

## 2. Claude `connect --status` Old Hook Detection

**Goal:** Warn when an existing Claude Code install lacks `onFailure: block`.

### Design
Add to `hyodo/connect.py`:

```python
def check_claude_hook_shape(root: Path) -> list[str]:
    """Return warnings if the installed Claude PreToolUse hook lacks onFailure=block."""
    settings = _read_json(root / CLAUDE_SETTINGS_RELATIVE_PATH)
    if not settings:
        return []
    hooks = settings.get("hooks", {}).get("PreToolUse", [])
    warnings = []
    for entry in hooks:
        if not _is_owned_hook_entry(entry, HOOK_PRE_COMMAND_PREFIX):
            continue
        for item in entry.get("hooks", []):
            if isinstance(item, dict) and item.get("command", "").startswith(HOOK_PRE_COMMAND_PREFIX):
                if item.get("onFailure") != HOOK_ON_FAILURE_BLOCK:
                    warnings.append(
                        "HyoDo PreToolUse hook lacks onFailure=block. "
                        "Existing installs stay fail-open until you re-run: "
                        "hyodo connect claude-code --write"
                    )
    return warnings
```

Wire into `connect --status` (plain text + `--json`).

**Done when:** `--status` emits the warning for old hooks and tests cover old/new/shadow cases.

## 3. Codex apply_patch Path Extraction Limitation

**Gap:** Codex `apply_patch` heredoc paths are not extracted by the adapter. `blocked_path_globs` does not see them.

### Mitigation (documented)
- State in `docs/HOST_ADAPTERS.md` and `docs/HOST_CONTRACT.md` that apply_patch heredoc paths are not matched.
- Recommend Codex sandbox + approval policy as the enforcing layer for these paths.
- Optional later work: opt-in parser for `*** Update File:` lines (off by default).

**Done when:** The limitation is stated in both docs and users are pointed to the host sandbox.
