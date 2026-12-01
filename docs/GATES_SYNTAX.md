# `.hyodo/gates.toml` field reference

Bring-Your-Own-Gates (BYOG) lets a checkout register its own quality
commands under `.hyodo/gates.toml`, and `hyodo check` runs them as
first-class gates. This page documents every field the loader
(`hyodo/gates.py`) accepts, its type, whether it is required, its default,
and the exact error `hyodo check` prints for a wrong value. Every claim below
was verified by running the loader against a broken file — see the "Source"
footer for file:line citations and the reproduction commands.

For a Node.js-flavored example and the full PASS/FAIL/SKIP/exit-code
contract, see [`onboarding-nodejs.md`](./onboarding-nodejs.md). This page is
the field-level reference; that page is the walkthrough.

## Location and schema

Path: **`.hyodo/gates.toml`**, resolved relative to the project root
`hyodo check`/`hyodo init` is pointed at.

The file is optional. If it does not exist, `load_gates_config` returns
`None` and `hyodo check` falls back to its built-in preset (or `--general`
gates) instead. If it exists but fails to parse or validate, the loader
raises `GatesConfigError` and `hyodo check` prints the error and exits `2`
("This is not a validation pass.") rather than silently running zero gates.

## Execution trust

Commands in `.hyodo/gates.toml` are executable code supplied by the checkout.
HyoDo therefore requires explicit approval before executing a new command set:

- In an interactive terminal, `hyodo check` prints the exact commands and asks
  for approval. A positive answer records the command-set fingerprint in
  per-user state outside the checkout (`~/.hyodo/state/workspaces/<id>/`,
  or `$HYODO_STATE_HOME`), bound to this checkout's resolved path.
- In CI, MCP, or another non-interactive context, an unseen or changed command
  set is reported as `SKIP` and is not executed.
- A previously approved fingerprint runs without another prompt. Any changed
  fingerprint requires a new approval and is never silently treated as PASS.

A `.hyodo/gates-trust.json` file inside the checkout is never read. Anything
the checkout contains can be authored by the checkout, so a receipt shipped
with a repository carries no authority; `hyodo check` reports it as ignored
(`trust.checkout_receipt_ignored` in `--json`). Approval does not follow a
copy or a clone of the tree to another path.

### `HYODO_GATES_TRUST_ALL=1`

This variable pre-approves whatever command set the checkout defines at the
moment it runs, including one a pull request just changed. Set it only where
changes to `.hyodo/gates.toml` already require human review before they reach
the job that runs `hyodo check` (for example, a protected branch with required
review, or a CODEOWNERS entry for `.hyodo/gates.toml`). Never set it on a job
that runs untrusted pull-request code. Approval controls whether commands
execute; it does not establish that the approved commands are safe or that
their results authorize a merge or deployment.

An approval made this way is recorded in per-user state with
`via: "env:HYODO_GATES_TRUST_ALL"` and outlives the variable: unsetting it
does not withdraw the approval. Withdraw it explicitly:

```bash
hyodo gates trust revoke             # every approval for this workspace
hyodo gates trust revoke --env-only  # only approvals recorded via the variable
```

After a revoke, the next non-interactive `hyodo check` without the variable
does not execute the command set and reports it `UNOBSERVED`. Revoking while
the variable is still set is reported, because the next run would record the
approval again.

### Approval collected by the host

A host that asks its operator somewhere other than this terminal (a signed
approval, a review step) can show the exact command set and then record the
operator's answer for one fingerprint:

```bash
hyodo gates trust show --json                     # commands, fingerprint, approved?
hyodo gates trust approve --fingerprint <hex> --via <host-label> --json
```

`show` is read-only: it never prompts, records or runs anything (exit 0
approved, 1 not approved, 2 no valid `gates.toml`). `approve` records nothing
unless `--fingerprint` equals the fingerprint of the named `gates.toml`
(`--config-root`, default `--root`), so it cannot approve a set the operator
was not shown; any later change to the file needs a new approval. The record
says `via: external:<host-label>`. HyoDo cannot verify that a person
approved: the host owns that, as it owns every other authority decision.

## Table: top level

| Field | Type | Required | Default | Meaning |
| --- | --- | --- | --- | --- |
| `schema` | string | yes | none | Must equal exactly `"hyodo.gates/v1"`. Any other value (including a missing key, which reads as `None`) is rejected. |
| `gates` | table of tables | yes | none | One sub-table per gate, keyed `[gates.<name>]`. Must be present and non-empty. |

## Table: `[gates.<name>]`

Each key under `[gates.*]` is a gate name (used as its report label) and its
value must be a TOML table with these fields:

| Field | Type | Required | Default | Meaning |
| --- | --- | --- | --- | --- |
| `pillar` | string | yes | none | One of `truth`, `goodness`, `beauty`, `benevolence`, `hyo`, `eternity`. In practice BYOG absorbs quality tools under truth/goodness/beauty, following `hyodo/virtues.py`: tests, typing, and static checks are `truth`; safety findings and coverage are `goodness`; lint and format are `beauty`. `hyodo init` proposes test runners as `truth`, but a pillar you write here is kept as written. Any of the six pillars may carry a command gate. Lens evidence reads only gates, so a pillar with no attributed gate is `UNOBSERVED` there; native pillar metrics (`hyodo/pillars.py`) appear in `hyodo dashboard` only. |
| `command` | string or array of strings | yes | none | A non-empty string is split with `shlex.split`; an array is used as literal argv (no shell parsing). A leading run of POSIX `KEY=VALUE` tokens is peeled off and applied as environment overrides for that gate — this is not a separate field, it is a prefix on `command`. |
| `timeout` | integer (seconds) | no | `120` | Must be a positive `int` (a TOML boolean is rejected even though `bool` is technically an `int` subclass). Applied as the `subprocess.run(..., timeout=...)` wall-clock limit. A gate that exceeds it did not report pass or fail, so it is `UNOBSERVED`, not `FAIL`: status `SKIP` with `reason: "timeout"` in `--json`, shown as `UNOBSERVED` in the terminal, with message `timeout after Ns (result not observed)` plus a bounded tail of its partial output. With no failed gate, a timed-out gate makes `hyodo check` exit `2`; any real `FAIL` still exits `1`. `hyodo init` writes `timeout = 600` for the pytest gates it proposes; an existing `timeout` is used as written. The timeout is not part of the gate-set fingerprint, so changing it needs no re-approval. |
| `unobserved_exit_codes` | array of integers | no | `[]` | Non-zero exit codes (1-255) the command uses to mean "could not observe" rather than "observed a failure". A matching exit becomes `SKIP` with a message starting `UNOBSERVED (exit code N)`, so the lens stays `UNOBSERVED` instead of showing a `FAIL` nobody measured. It can never produce `PASS`. Other non-zero exits stay `FAIL`. Setting it changes the gate-set fingerprint, so it needs trust re-approval. Example: `hyodo friction score` exits `2` when no observer recorded the window. |

Gates always run with `shell=False` (no pipes, no shell globbing except a
constrained in-root wildcard expansion HyoDo performs itself before exec).

Every approved gate runs with `PYTHONDONTWRITEBYTECODE=1` unless your
environment already sets `PYTHONDONTWRITEBYTECODE` (any value, including empty,
is kept) or the gate's own `KEY=VALUE` prefix sets it. Without it, a Python gate
writes `__pycache__/*.pyc` into a checkout that has no `.gitignore`, and
`hyodo check` reports that first run as "target tree changed during the run".
Effects: child processes a gate starts inherit the variable (Python sets
`sys.dont_write_bytecode`), and project modules are compiled from source on
every run instead of being cached. To opt out, set `PYTHONDONTWRITEBYTECODE`
yourself (an empty value means "write bytecode") or prefix the gate command,
for example `command = "PYTHONDONTWRITEBYTECODE= pytest -q"`. The tree
comparison itself is unchanged: any file a gate does write, a `.pyc` included,
still makes the run `UNOBSERVED` (exit 2), and the verdict names the changed
paths when `git status` shows them (JSON `target_changes`). The variable is not
part of the gate-set fingerprint, so it needs no re-approval.
See `onboarding-nodejs.md` section 3 for the shell=False trap and the
PASS/FAIL/SKIP contract.

## Annotated example

```toml
schema = "hyodo.gates/v1"

# Truth: static types, absorbed from an existing mypy setup.
[gates.mypy]
pillar = "truth"
command = "mypy src"
timeout = 120

# Truth: the project's own test suite. Array form avoids shlex parsing
# surprises when an argument itself contains spaces or shell metacharacters.
[gates.tests]
pillar = "truth"
command = ["pytest", "-q", "tests/"]
timeout = 300

# Beauty: lint/format, with a leading KEY=VALUE env override peeled off the
# command before exec (CI=1 becomes an environment variable, not an argv
# token or the executable path).
[gates.lint]
pillar = "beauty"
command = "CI=1 ruff check ."
# timeout omitted -> defaults to 120 seconds
```

## Validation errors (verified against the loader)

Each row below was reproduced by calling `hyodo.gates.load_gates_config()`
against a `.hyodo/gates.toml` with that specific defect, run under
`PYTHONPATH=<worktree> .venv/bin/python`. The message is copied verbatim
from the exception `hyodo check` prints (prefixed with the file path).

| Defect | Example value | Error message (path prefix omitted) |
| --- | --- | --- |
| Missing/wrong `schema` | `schema = "hyodo.gates/v2"` | `unsupported schema 'hyodo.gates/v2'; expected 'hyodo.gates/v1'` |
| No `[gates]` table, or an empty one | `schema` only, or `[gates]` with no entries | `no gates defined under [gates.<name>]` |
| Gate value is not a table | `lint = "oops"` under `[gates]` | `gate 'lint' must be a table` |
| Invalid or missing `pillar` | `pillar = "speed"` | `gate 'lint' has invalid pillar 'speed'; expected one of ['beauty', 'benevolence', 'eternity', 'goodness', 'hyo', 'truth']` |
| Missing or empty `command` | `command` key absent, or `command = ""` | `gate 'lint' is missing a valid 'command' (non-empty string or array of strings)` |
| `command` is only `KEY=VALUE` tokens | `command = "FOO=bar"` | `gate 'lint' command has only env assignments; missing executable after them` |
| Invalid `timeout` (non-int, `<= 0`, or a bool) | `timeout = "60"`, `timeout = 0`, `timeout = true` | `gate 'lint' has invalid timeout <repr of the bad value>` |
| Invalid `unobserved_exit_codes` (not an array of ints 1-255) | `unobserved_exit_codes = [0]`, `= "2"`, `= [true]` | `gate 'lint' has invalid unobserved_exit_codes <repr>; expected an array of integers from 1 to 255` |
| Malformed TOML syntax | unterminated string, bad table header, etc. | `invalid TOML: <underlying tomllib.TOMLDecodeError text>` |
| File exists but cannot be read (permissions, etc.) | n/a | `could not read file: <OSError text>` |

`hyodo check` surfaces any of these as `[red]<message>[/red]` followed by
`This is not a validation pass.` and exits with status `2`.

## Source

- Schema id, valid pillars, default timeout, config path constant:
  `hyodo/gates.py:69-72`
- `load_gates_config` (schema/gates-table checks, TOML/read errors):
  `hyodo/gates.py:180-214`
- `_parse_gate_spec` (`pillar`/`command`/env-prefix/`timeout`/
  `unobserved_exit_codes` checks): `hyodo/gates.py:217-276`
- `unobserved_exit_codes` mapping a matching exit to `SKIP`:
  `hyodo/gates.py:715-719` (`_run_one_gate`)
- `hyodo check` printing the error and exiting `2`: `hyodo/cli/main.py:2277-2280`
- Reproduction: each error row above was produced by writing the noted TOML
  to a scratch `.hyodo/gates.toml` and calling
  `hyodo.gates.load_gates_config(Path("."))` directly.
