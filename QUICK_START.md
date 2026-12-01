# HyoDo Quick Start

Add local guardrails to an existing project without replacing its tests,
linters, or CI. HyoDo supports Python 3.10+.

## Install and scan

```bash
pipx install hyodo
cd your-project
hyodo safe --strict
```

`safe` is an early-warning scan, not a full security audit. Use `--json` for
machine-readable output. With no path it scans your uncommitted changes; a
clean checkout has nothing to scan and reports `UNOBSERVED` (exit **2** under
`--strict`), never `PASS`. In CI, where the checkout is clean, pass the tree:

```yaml
- uses: actions/setup-python@v5
  with:
    python-version: "3.12"
- run: pip install hyodo
- run: hyodo safe . --strict --max-files 0 --json
```

## Run existing project checks

```bash
hyodo init
hyodo check
```

`init` detects supported test and lint tools. When it finds supported tooling,
it writes `.hyodo/gates.toml`; with zero detections it writes
`.hyodo/gates.toml.example` instead, creates no live gates file, and `check`
keeps the built-in sampled fallback. Review and commit a live gates file with
your team policy. An existing config is left alone unless `--force` is given.
`init` proposes pytest only where the project declares it: `pyproject.toml`
has a `[tool.pytest]` table (for example `[tool.pytest.ini_options]`) or lists
pytest in a dependency list (`[project]`, `[project.optional-dependencies]`,
`[dependency-groups]`, Poetry, Hatch, PDM, or `dev-dependencies` under
`[tool.uv]` / `[tool.rye]`), or a `pytest.ini`, `tox.ini [pytest]` or
`setup.cfg [tool:pytest]` exists, at the root or in a subproject.
`pyproject.toml` is parsed, so a tool named only in a comment or a description
is not a declaration. Test files alone, `.pytest_cache/`, `__pycache__/`,
`requirements*.txt`, `Pipfile`, `tox.ini [testenv]`, `[tool.tox]`,
`noxfile.py` and `conftest.py` are not a declaration either; when tests go
unrun, `init` names the ones it saw (at the root and in the subproject holding
the tests) as hints. A file `init` cannot read (unreadable, not UTF-8, a
byte-order mark, invalid TOML) proposes nothing and is named in the output;
this covers `pyproject.toml`, `pytest.ini`, `tox.ini`, `setup.cfg` and
`package.json`. When files named `test_*.py` or `*_test.py` (in `tests/`,
`test/`, `testing/`, a package's `tests/`, or at the root) have no proposed
gate that runs them, `init` says so; the sampled `check` (no gates configured)
says they were not run. Its JSON `unrun_test_dirs` lists paths relative to the
checkout: `.` for the root, nested paths such as `services/api/tests`, and
package directories. The scan is bounded; when it stops early the output says
there may be more and JSON adds `unrun_test_dirs_truncated: true`. Files are
matched by name only. Neither runs anything undeclared.
No detected tools means no invented passing gate; `check` exits **2** when no
executable gates run, **1** when a gate fails, and **0** only when at least one
gate ran and all passed. A BYOG gate or the built-in pytest gate that hits its
timeout did not report pass or fail: with no failed gate the run is
`UNOBSERVED` and exits **2**, the message reads `timeout after Ns (result not
observed)` with the end of the partial
output, and JSON lists the gate under `timed_out`. A real failure still exits
**1**. `init` writes `timeout = 600` for the pytest gates it proposes, and
HyoDo's own checkout pytest gate also allows 600 seconds. The built-in ruff,
pyright and sampled checks still report a timeout as a failure. See the
[gate configuration reference](./docs/GATES_SYNTAX.md).

For example, `init` on a project containing only `pyproject.toml` and a README
creates the example config but no live gates. A subsequent `check --json`
reports `sampled: true`, `project_coverage: SAMPLED`, `complete: false`, and
exits **2** because the sample found no executable gate. CI jobs that treated
this file-only case as exit 0 must supply reviewed live gates or handle exit 2
as an unobserved result; it is not a pass.

This sampled case is separate from the BYOG compatibility contract. With one
approved BYOG gate passing and another skipped, JSON keeps the 4.20 machine
`status: PASS` and exit **0**, while `effective: UNOBSERVED` states that the
result is incomplete. An observed BYOG failure remains exit **1**, and a
changed, unapproved command set remains exit **2**.

## Optional integrations

For agent event and policy checks:

```bash
hyodo event validate --file step.json
hyodo event record --file step.json --root . --policy .hyodo/policy.toml
hyodo policy check --file step.json --config .hyodo/policy.toml
```

Events are digest-only by default. A DENY result is evidence; the caller must
stop the agent. For an evidence panel, run `hyodo dashboard --open`. To connect
an MCP host, install the optional extra **into the same environment that runs
`hyodo`** — `pipx install --force 'hyodo[mcp]'` if you installed with pipx,
`pip install 'hyodo[mcp]'` if you installed with pip — and follow the
[host onboarding guide](./docs/ONBOARDING.md). Host support and remote connector
status are documented there; remote ChatGPT MCP remains contract-only.

## Emit lens evidence from an existing envelope

You do not need an agent host, a gateway, or a separate service. From a
clean Git checkout with reviewed project checks, run `hyodo dashboard`.
After the dashboard is ready, save its local `/api/evidence` response to
`dashboard-evidence.json` outside the checkout. Use `git rev-parse HEAD` from
the measured checkout to get the full subject SHA.

Given that `hyodo.dashboard-evidence/v2` JSON envelope, emit the six
canonical `hyodo.lens-evidence/v1` receipts without running project gates or
writing to the input project:

```bash
hyodo lens-evidence emit --file dashboard-evidence.json --subject-sha FULL_SUBJECT_SHA
```

`FULL_SUBJECT_SHA` must be the full 40- or 64-character hexadecimal subject
digest. The command prints JSON to standard output and fails closed for missing,
malformed, or unsupported evidence input. Receipts are evidence only: they do
not represent a PASS, score, decision, or authorization.

The first successful local history append can be observed under Eternity
when at least one check actually ran. It records one run, not a proven
streak. Lenses without relevant evidence remain `UNOBSERVED`, not zero.

## Command outcomes

| Command | Exit contract |
| --- | --- |
| `safe` | `0` report · `1` strict high finding · `2` bad path |
| `init` | `0` config written · `1` config exists without `--force` |
| `check` | `0` executed gates passed · `1` gate failed · `2` none/malformed |
| `event validate` | `0` valid · `1` invalid · `2` unreadable input |
| Policy result | `0` ALLOW · `1` DENY · `2` UNOBSERVED · `3` ASK |
| `schema check` | `0` valid · `1` validation error · `2` unobserved input |

Exit codes are per-command mechanical contracts — each row above stands alone.
`UNOBSERVED` is an evidence state, not an exit code: HyoDo looked but could
not determine pass or fail. An exit `2` often carries an unobserved outcome,
but the two are not identical (`safe` exit `2` means bad path; Policy has a
separate exit `3` for ASK).

`UNOBSERVED` means there is not enough evidence to say whether a check passed
or failed. It is neither a pass nor a failure.
Policy results come from `event record --policy` and `policy check`; an invalid
event can stop before policy evaluation. Host hook modes change the policy
exit: `--hook claude-code` uses 0 (`ALLOW`) or 2 (anything else; `--shadow`
always exits 0), and
`--hook codex --native-response --json` exits 0 with the decision in the JSON.
A host still decides what happens when a hook fails; see
[docs/HOST_ADAPTERS.md](./docs/HOST_ADAPTERS.md#host-enforcement-limits).

Missing or unmeasured evidence is never a healthy result. Scores are review
signals, not approval. See the [product boundaries](./docs/PRODUCT_BOUNDARY.md)
and [security model](./SECURITY.md).

## Next steps

- [Product overview](./README.md)
- [Docs index](./docs/README.md)
- [Contributing and full verification](./CONTRIBUTING.md)
- [Release history](./CHANGELOG.md)
