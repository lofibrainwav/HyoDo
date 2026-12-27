# First-use onboarding (`hyodo start`)

The desired story (GitHub issue #163, M5-C): install, connect one host, then
type one prompt. Everything below that — stdio flags, Tailscale, pairing
tokens — stays available, but it is not what a first-time operator sees.

```text
hyodo start
```

## The four steps

1. **Workspace and detected hosts.** Shows the current directory and which
   hosts already look set up (`.claude`, `.cursor`, `.vscode`, `~/.codex`,
   Claude Desktop's config directory). Detection is presence-only — it never
   reads or trusts file contents.
2. **One audience question.** "Who is reading these results?" (vibe /
   engineer / professional). Unchanged from the profile HyoDo already ships;
   see `docs/AUDIENCE.md`. A profile is presentation wording only — it never
   changes a decision, exit code, or `--json` payload shape.
3. **One "connect which host now?" question.** At most three choices
   (detected hosts, capped at two, plus "skip"). Choosing a host previews
   the exact file(s) it would write and asks one yes/no confirm before
   anything happens. `claude-code` writes both the `hyodo connect` hook
   (`.claude/settings.json`) and the MCP entry (`.mcp.json`); every other
   host only writes its MCP entry.
4. **A first prompt to try**, plus the three commands to run by hand if you
   would rather not connect a host yet.

Non-interactively (`hyodo start` with stdin that is not a TTY — scripts, CI,
`| cat`), the same four steps print as plain text with the exact commands.
Nothing is asked and nothing is written.

At most three questions in the whole interactive flow, and nothing is ever
written without an explicit yes.

## Trust journey

The first connection should usually be observed before it is enforced:

```text
orientation -> shadow observation -> policy review -> enforcement
```

`hyodo connect claude-code --shadow --write` installs the same hook wiring but
records the decision it would have made without blocking the host. A later
`hyodo connect claude-code --write` leaves shadow mode and enforces the policy
through the host hook contract. Shadow mode is not a security boundary, and a
connected hook does not mean that the starter policy is hardened.

The lifecycle remains separate at every host:

```text
hook       = before/after tool-action policy and observation
pre-commit = commit-time quality checks
CI         = clean-environment reproducibility
release    = artifact and served-readback verification
```

## Host table

| Host | Config file | Key | Verified? |
| --- | --- | --- | --- |
| `claude-code` | `<root>/.mcp.json` | `mcpServers.hyodo` | Yes |
| `claude-desktop` | platform-specific (below) | `mcpServers.hyodo` | Yes |
| `cursor` | `<root>/.cursor/mcp.json` | `mcpServers.hyodo` | Yes |
| `vscode` | `<root>/.vscode/mcp.json` | `servers.hyodo` | Yes |
| `codex` | `~/.codex/config.toml` | `[mcp_servers.hyodo]` | No (below) |
| `chatgpt` | — | — | Always `UNOBSERVED` (below) |

`claude-desktop`'s config file path depends on the platform:

- macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`
- Windows: `%APPDATA%\Claude\claude_desktop_config.json`
- Other (documented convention, not an officially shipped install):
  `~/.config/Claude/claude_desktop_config.json`

`codex`'s `[mcp_servers.hyodo]` TOML table is a documented format, not
verified against a live install — the same caution `hyodo connect` applies
to the cursor/codex hook contracts. MCP config is not hook coverage.
A dual-host `allowed_tools` copy file is at
[`examples/host-policies/`](../examples/host-policies/).

`chatgpt` always reports `UNOBSERVED`: the remote connector
(`https://mcp.hyodo.app/mcp`) is not live. See
`docs/M5_REMOTE_CONNECTOR_CONTRACT.md`.

MCP instructions are an agent-facing orientation projection of the HyoDo
constitution. They do not replace the host policy gate, do not grant execution
authority, and do not turn a review signal into approval.

Every generated entry is the same underlying command:

```json
{"command": "hyodo", "args": ["mcp", "stdio", "--root", "<absolute root>"]}
```

No bearer token or secret ever appears in this path — the stdio adapter
needs none. Pairing tokens exist only for the advanced Tailscale bridge
(`hyodo mcp pair`, `hyodo mcp serve --paired`); see `docs/CONNECT.md` and
`docs/M5_REMOTE_CONNECTOR_CONTRACT.md`'s M5-B section.

## `hyodo mcp config <host>`

```text
hyodo mcp config <host> [--root PATH] [--write] [--json]
```

Default is print-only: shows the exact snippet and the target file path. `--write`
merges it in key-level — every other server or key already in the file is preserved. An
existing file gets a `.bak` alongside it when `--write` changes it and it has no `hyodo`
entry yet. A JSON `hyodo` entry that is not as HyoDo wrote it is replaced after such a
backup. An earlier backup is never replaced: if `.bak` exists with other content, the
new one is `.bak.1`, then `.bak.2`. Only the owner can read a new backup on macOS and
Linux; on Windows, and on a disk without access rules such as exFAT, the system decides.
An edited entry in the `codex` file is refused instead. While the entry is as HyoDo
wrote it, a later write makes no backup. Running `--write` again with no other change
makes no further edits.

VS Code and Cursor also get a documented one-click deep link
(`vscode:mcp/install?...`, `cursor://anysphere.cursor-deeplink/mcp/install?...`)
printed as text — generated from the documented URL scheme, never claimed
tested against a live install.

Exit codes: 0 on success (including "already up to date"), with or without
`--write`. 2 for an unknown host, for `chatgpt` (`UNOBSERVED`), and when the
existing file cannot be read, parsed or merged; nothing is written then. Print-only
exits 2 in the same cases, because it shows the merged result. `--write` also exits
2 on a write error.

## Connecting a second host

Once one host is connected, connect a second one the same way (`hyodo mcp
config <host>` or a paired bridge via `hyodo mcp pair`) and run
`hyodo mcp continuity --root <workspace>` to see both hosts sharing the same
local evidence — no second truth store, ChatGPT/remote honestly `UNOBSERVED`.
READY means integrity READY and coverage OBSERVED; run it before either host
connects and it reports `UNOBSERVED` (0/2 hosts observed), never a false
READY on an empty workspace. See `docs/M5_REMOTE_CONNECTOR_CONTRACT.md`'s
M5-D section.

## Advanced paths (unchanged, still available)

- `hyodo connect` — Claude Code hooks, pre-commit, GitHub Actions, shadow
  mode. See `docs/CONNECT.md`.
- `hyodo mcp stdio` / `hyodo mcp serve` — local and Tailscale MCP transports.
- `hyodo mcp pair` / `hyodo mcp serve --paired` — the M5-B pairing lifecycle
  (bearer token shown once, digest-only on disk). See
  `docs/M5_REMOTE_CONNECTOR_CONTRACT.md`.
- `hyodo dashboard --open` — the local evidence-graph viewer.

`hyodo mcp stdio` / `serve` are not `mcp.hyodo.app`.

None of this onboarding flow changes those contracts; it only gives a
shorter default path to the same writes.
