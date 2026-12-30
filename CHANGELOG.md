# Changelog

All notable changes to HyoDo will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [5.2.0] - Unreleased

Completes the `hyodo instrument` panel: Mi, In, and Yeong are wired
alongside Jin, Seon, and Hyo, all reading from `--events` records. Mi
shows declared-spec conformance and the human verdict ledger (labeler
required) as separate sub-proxies, never merged; In reads
cognitive-friction proxies (decisions demanded per task, re-asks of
decided matters, stacked reports), lower friction reading stronger;
Yeong reads continuity evidence (ledger gaps and hash breaks, decision
retrievability, still-true re-verification). Each axis ships labelled
calibration seed cases (`calibration/mi|in|yeong/cases.yaml`) and reads
UNOBSERVED without records, receipts, or passing calibration. Bands stay
ordinal, coverage stays next to the band, and there is still no
composite score.

## [5.1.0] - Unreleased

Adds the `hyodo instrument` panel: six evidence gauges
(Jin-seon-mi-in-hyo-yeong), read side by side, never summed. Jin reads
claim-observation receipts; Seon reads declared-rule conformance and Hyo
reads burden/respect proxies from `--events` records. Axes without
evidence read UNOBSERVED, never zero. The generational care story behind
the name is told in PHILOSOPHY.md and on hyodo.app.

## [5.0.0] - 2026-12-27

Adds dangerous-command coverage to `hyodo safe` and artifact-bound
verification evidence. Neither grants approval or runs an agent.

This is a major release because it changes exit codes and results that 4.24.3
documented or returned. A script that relies on them can read a denial as
success.

**Breaking changes. Read these before you upgrade:**

- `hyodo policy check --stdin --hook cursor --native-response --json` now exits
  0 when it writes a valid response, including a denial. 4.24.3 exited 1 for
  `DENY`, 2 for `UNOBSERVED`, and 3 for `ASK`. Exit 0 means that the response
  was delivered, not that the action is allowed. If a script reads this exit
  code, read the `permission` field instead. Without `--native-response` and
  `--shadow`, the exit code for each decision is unchanged.
- With `hyodo policy check --native-response --shadow`, the Cursor and Codex
  responses now contain only messages. 4.24.3 returned the permission as in
  enforce mode. A script that reads `permission` or `hookSpecificOutput` in
  shadow mode finds no such field.
- With `--shadow`, `hyodo policy check` and `hyodo event record --policy` now
  exit 0 also when the input is missing, unreadable, or invalid. 4.24.3 exited 1
  or 2 in most of these cases. The same applies to a wrong `HYODO_AUDIENCE`
  value and to an event ledger that has unreadable lines, where no row is added.
  An unsupported option still exits 2, and so does `hyodo event record --shadow`
  without `--policy`. Shadow mode never blocks, so do not use its exit code as a
  check.
- `hyodo policy check --native-response` now exits 2 with a reason for an event
  that cannot carry a permission, such as a post-action event. 4.24.3 stopped
  with an uncaught error and exit 1.
- `hyodo policy check` and `hyodo event` now report input that they cannot parse
  or use, and exit 2 outside shadow mode. Examples are JSON that is nested too
  deeply, an integer that is too long, an invalid Unicode character, and,
  without `--root`, a working directory that is not a valid path. 4.24.3 could
  stop with an uncaught error and exit 1 for such input. `NaN` and `Infinity`,
  which JSON does not have, are refused in the same way. So is a number that is
  too big for a float, such as `1e400`, although JSON allows it. The reason code
  is then `number_too_big`. 4.24.3 accepted these values. `hyodo admission
  record` already refused them, and now gives another reason. A
  `policy.decision` that is a list or an object also stopped 4.24.3. It is now a
  validation error: `hyodo policy check` exits 2, and the `hyodo event` commands
  still exit 1. A validation error that 4.24.3 already reported keeps its exit
  code outside shadow mode.
- A line in `.hyodo/agent-events.jsonl` that cannot be read, or that has no
  valid `run_id`, now makes the step count unknown. With `max_steps`, the
  decision is then `UNOBSERVED`, unless `allowed_tools` or `blocked_path_globs`
  denies the action. Rules that come after the step count, such as those for web
  methods, are then not reached. At trust level 2 and higher, so is the decision
  for an action that needs `ASK` at level 1. 4.24.3 skipped such a line and
  could count too few steps. If each line is still a JSON object, `hyodo event
  record --policy` adds its row with this decision and exits 2. In shadow mode
  it exits 0 and gives the reason on stderr.
- An `ASK` decision is now `deny` instead of `ask` in Cursor `preToolUse` native
  responses.
- `map_codex_permission_response` now raises `ValueError` if `updated_input` is
  given for a decision other than `ALLOW`. 4.24.3 returned a denial that carried
  the changed input.
- The independent verifier now reports the worktree as `UNOBSERVED` if a tracked
  file uses an executable Git filter, such as Git LFS, or if the repository has
  a submodule. A staged change is still reported as dirty. 4.24.3 ran Git status
  there and could report a pass.
- The independent verifier now reads the `verification` key of its evidence in a
  defined format and never returns `PASS` for any other value. The same applies
  if the input contains `verification_summary`, which is for output only. 4.24.3
  did not check these two keys. Move free text to another key.
- `hyodo safe --strict` can now exit 1 on SQL that 4.24.3 did not report, such
  as `TRUNCATE TABLE users;`. For `rm` and `git push`, it blocks exactly what
  4.24.3 blocked. Other forms that can be dangerous, such as `git push -f origin
  main` and `rm -rf "$HOME"`, are now a warning, and `--strict` exits 0. The new
  findings also count in `hyodo score --from-check` and in the dashboard
  evidence. The same files can therefore get a lower score and a higher risk.
- `hyodo connect` with a target, `hyodo mcp config` and `hyodo skills ingest`
  now exit 2 before they write anything if an existing JSON or TOML file that
  they would change cannot be read or parsed. A preview exits 2 too. If the
  policy does not allow the ingest, `hyodo skills ingest` does not read its
  manifest, and records the decision as before. 4.24.3 could replace such a
  file. For `connect` and `mcp config`, a JSON file with `NaN`, with a number
  that is too big for a float, or with the same key twice in one object, is
  refused too. This is not a check of the event ledger: a damaged line there
  does not stop `hyodo skills ingest` unless the policy needs a step count. The
  policy file is only checked for readable text, and `connect` does not check
  YAML syntax in workflow files. A write that fails later, for example on a full
  disk, can still leave some files written.
- `hyodo connect pre-commit` now reads `.pre-commit-config.yaml` with PyYAML,
  before and after the change, and exits 2 if anything except the one HyoDo
  entry would differ. It also exits 2 for a file that is not valid YAML, for a
  file that the YAML loader refuses or in which it would not find the HyoDo
  entry, and for a layout that it cannot extend, such as `repos: []`. The only
  invalid file that it repairs is one where 4.24.3 wrote its own entry with the
  wrong indent. 4.24.3 added a second `repos` key, which hid the entries that
  were there. If the entry between the HyoDo markers was edited or is not alone,
  it exits 2; 4.24.3 replaced everything between them. The `rev` line is still
  rewritten, so a comment on that line is removed.
- `PyYAML` is a new runtime dependency.
- A local file or folder that a command cannot use no longer causes an uncaught
  error. Examples are invalid UTF-8 and a folder without read permission. 4.24.3
  could stop with an uncaught error and exit 1, or in a few cases with another
  code. A command that stops for this now gives a reason and exits with its own
  error code. That is 2 in most commands and 1 in `hyodo inspect
  --remote-inventory` and `hyodo eye verify`. A command that can go on without
  the file gives its usual result and exit code. The reason is on stdout where
  the command already reports errors there, such as `hyodo connect --json` and
  `hyodo inspect`, and otherwise on stderr.
- `hyodo mcp config codex --write` now exits 2 if the file already has a `hyodo`
  server that HyoDo did not write, or if the entry between the HyoDo markers was
  edited. 4.24.3 added a second server, which made the file invalid TOML, or
  replaced the edited entry without a backup.
- `hyodo connect --write` and `hyodo mcp config --write` now make a new backup
  each time before they change an existing file. 4.24.3 did not make one for a
  file that it had written or recorded before, so later edits could be lost. If
  the backup cannot be made, for example in a read-only folder, the command
  exits 2 and does not change the file. An earlier backup is never replaced. If
  `.bak` exists, the new backup is `.bak.1`, then `.bak.2`. 4.24.3 could replace
  `.bak`. Only the owner can read a new backup on macOS and Linux; on Windows,
  and on a disk without access rules such as exFAT, the system decides.
- `hyodo connect claude-code` now keeps another hook that is in the same group
  as the HyoDo hook. The HyoDo hook then moves to its own group. 4.24.3 removed
  the other hook. All copies of the HyoDo hook are replaced by one. 4.24.3
  replaced only the first. It exits 2 if the command of a HyoDo hook has other
  options than HyoDo writes, such as `--root /other`. 4.24.3 could replace such
  a hook.
- `hyodo inspect` now exits 1 if a `--remote-inventory` file is one of the two
  manifest files that it writes. 4.24.3 replaced that file. It exits 2 if
  `.hyodo` or one of the two files is a symbolic link, or if one of the two is
  not a regular file or has a second name (a hard link). 4.24.3 wrote through a
  link.
- `hyodo inspect` now lists a folder that it cannot read, and a named pipe,
  socket or device, under `unreadable`, and counts it as expected in `coverage`.
  4.24.3 left out such a folder, so the coverage looked complete.
- `hyodo inspect` no longer reads the two manifest files that it writes, so they
  are not in `files`, in the chunks or in `coverage`. A symbolic link to one of
  them is listed under `unreadable`. 4.24.3 read them if they were in the
  inspected folder, so each run changed the result of the next one.
- `hyodo connect --status` now exits 2 if its own record cannot be read, is
  damaged or has an unsupported schema. 4.24.3 exited 0 for invalid JSON and for
  a record that it could not find because `.hyodo` was not a folder.

### Added

- Two-level dangerous-command findings in `hyodo safe`: ALWAYS BLOCK (`high`,
  fails `--strict`) and WARN (`medium`, exit 0). See the
  [rule list](docs/SAFE_RULES.md) (#739, #740).
- `hyodo score --yeong-evidence FILE --subject-sha SHA` reports Eternity (Yeong)
  evidence beside the five-input score. This evidence does not
  change the score or its exit code. If the evidence file is missing, unreadable, or about another commit,
  Eternity is `UNOBSERVED`. HyoDo does not judge the age of the evidence, so check
  its time yourself. If one option is missing or the SHA is not a full commit or
  artifact SHA, the command exits 2 (#738).
- Optional artifact-bound check results for the independent verifier. A pass
  stays within `HOST_REPORTED` and does not prove that a check ran (#747).

### Changed

- The optional `mutation` extra now pins mutmut 3.10.0 instead of 3.8.1.

### Fixed

Most fixes change a result, so the list above has them. These are the others:

- The inspected Cursor 3.32.25 code treats exit 1 and exit 3 as a hook failure.
  Without `"failClosed": true`, a `DENY` or `ASK` could therefore let the action
  run. This was read from the code, not observed on a running host. It also
  accepts `ask` in `preToolUse` but does not enforce it. Other Cursor versions
  were not checked. See the
  [verification receipt](docs/research/HOST_WRAPPER_CONTRACT_2026-12-14.md) (#747).
- An invalid policy file is `UNOBSERVED` also if it is not UTF-8, and an invalid
  display config is ignored. Any other unexpected error in `hyodo policy check`
  and `hyodo event record` exits 2, or 0 with `--shadow`.
- `hyodo connect pre-commit` follows the list indentation of the existing file.
- `hyodo connect pre-commit` and `hyodo mcp config codex` keep Windows line ends
  (CRLF). 4.24.3 changed them in the whole file.
- A ledger whose last row has no newline stays readable after the next append.
  4.24.3 joined the two rows in some ledgers and damaged both.
- The independent verifier does not run repository filter programs or the
  fsmonitor program when it observes a checkout (#747).

### Evidence

- See [the release receipt](docs/releases/5.0.0.md) for measured publication
  and install evidence. Steps that nobody has measured stay `UNOBSERVED`.

## [4.24.3] - 2026-12-06

Maintenance patch for the runtime-ownership evidence oracle.

### Fixed

- Report missing, stale, or mismatched observations without granting execution
  authority. Correlated owner, effect, and authority conflicts cannot pass (#734).
- Keep Factory independent-verifier results separate from runtime ownership while
  preserving passing receipt digests and their existing replay protection (#734).

### Evidence

- See [the release receipt](docs/releases/4.24.3.md) for measured publication
  and install evidence.

## [4.24.2] - 2026-12-06

Maintenance patch release on top of the frozen 4.24.1 baseline.

### Security

- Clear CodeQL CORS header taint in the local dashboard server and add the
  GitHub repository advisory link to `SECURITY.md` (#728).
- Upgrade `filelock` to `>=4.3.0` (`4.3.3`) in `uv.lock` to resolve 30
  upstream vulnerability advisories in audit checks (#726).

### Changed

- Build `tarjan_scc` strongly connected component cycle findings in linear time
  with identical output parity (#725).

### Fixed

- Add a relative score floor (`0.20`) for single-term skill matches in Factory
  routing, lifting benchmark micro-precision to `0.805` (`0.800` holdout)
  without reducing recall (#727).

## [4.24.1] - 2026-12-01

### Fixed

- Codex native policy checks include a blocking reason on stderr when hook
  input cannot be loaded. Malformed JSON reports `UNOBSERVED` and exits 2 (#543).
- `hyodo connect --status` warns when an enforced Claude Code hook needs
  `hyodo connect claude-code --write` to install its failure guard (#707).

### Evidence

- The [Cursor desktop receipt](docs/research/CURSOR_LIVE_CANARY_2026-12-01.md)
  records a file read. The [host contract](docs/HOST_CONTRACT.md) documents
  the Codex shell heredoc path limitation (#707).

## [4.24.0] - 2026-12-01

Host hooks that block when they should, checks that observe without touching
the target, and timeouts that report UNOBSERVED instead of FAIL.

### Fixed

- `hyodo policy check --hook codex --native-response --json` exits 0 whenever
  it writes a valid Codex envelope; the decision is in the JSON (`ALLOW` ->
  `allow`, `DENY`/`ASK`/`UNOBSERVED` -> `deny`). It used to exit 1, 3, or 2
  with empty stderr, which codex-cli treats as a hook failure and then runs
  the tool: a DENY did not block. Observed on codex-cli 0.172.0 before and
  after. Plain CLI exits and the Cursor native contract are unchanged (#703).
- `hyodo connect claude-code --write` in enforce mode sets
  `"onFailure": "block"` on the HyoDo `PreToolUse` hook, so a hook that cannot
  run (hyodo missing, interpreter failure, timeout) blocks the tool instead of
  letting it run. Shadow mode stays non-blocking. Requires Claude Code 2.1.295
  or later (host changelog); verified on 2.1.332. **Existing installs stay
  fail-open until you re-run `hyodo connect claude-code --write`;**
  `connect --status` does not flag the old shape (#701).
- A gate that hits its timeout is `UNOBSERVED` (exit 2, JSON `timed_out`,
  gate row `reason: "timeout"`, with a bounded tail of partial output), never
  `FAIL` or `PASS`; a real failure still exits 1. Applies to BYOG gates and the
  built-in pytest gate, whose default is now 600 s; `hyodo init` writes
  `timeout = 600` for the pytest gates it proposes. A `timeout` you set is used
  as written and is not part of the approval fingerprint. The built-in ruff,
  pyright and sampled checks still report a timeout as a failure (#700).
- `hyodo check` observes the target without writing to it or running its code:
  the sampled syntax gate no longer leaves `__pycache__` or imports a target
  file that shadows a stdlib module; `score --from-check` runs ruff/pyright
  isolated and without a cache; MCP runs HyoDo's own CLI, not a workspace copy
  (#692).
- The first approved pytest run is observable: approved gates run with
  `PYTHONDONTWRITEBYTECODE=1` unless already set, an UNOBSERVED verdict names
  the changed paths (`target_changes`), and `check` says why tests are not run
  when pytest is installed but not declared (#690).
- `hyodo init` detects only readable declarations: no crash on non-UTF-8
  files, no pytest/mypy/pyright/ruff gate from a substring or comment, nested
  `pytest.ini` / `tox.ini [pytest]` / `setup.cfg [tool:pytest]` detected, and
  hints say exactly what was checked (#693).
- Release preparation never calls an unpublished target "published"; ROADMAP
  "published" claims require an observed release receipt (#684).

### Documentation

- Host enforcement limits are stated per host, labelled observed / read from
  host code / unobserved: on Codex a hook that fails to run (missing binary,
  crash, timeout, untrusted hook) still lets the tool run; Claude Code's
  default `onFailure` is `continue`; Cursor (3.28.7, code reading only) needs
  `failClosed: true`. A shell command such as `cat secret.txt` is not
  path-matched by `blocked_path_globs`. Connect preview exit codes corrected
  (`connect cursor` / `connect codex` exit 2) (#702).

### Factory Developer Preview (source checkout only, not in the package)

- `route` selects skills by per-skill relevance measured on a fixed labelled
  task set instead of returning whole categories (#691), and routes Korean
  tasks through the same check (#694). Known limits, recorded as strict
  xfails: recall on unseen Korean tasks is 0.333 (mixed Korean+English 0.25),
  and the Korean precision target (0.70) is not met. #686 stays open.

### Known gaps (not fixed in this release)

- Codex: malformed JSON on stdin still exits 2 with no stderr reason; heredoc
  `apply_patch` paths are not extracted. Blocked attempts are not recorded in
  the ledger, and a failed-open DENY is not flagged. Tracked in #543.
- Cursor host enforcement is unobserved.

## [4.23.0] - 2026-11-30

### Added

- `hyodo friction score --receipt PATH` checks that the scored events file is
  the one a KINGDOM-style land receipt attests: `mode=live`, `readback=MATCH`,
  both `cloud` and `local` sources `FRESH`, the SHA-256 of the scored bytes and
  the event count. Any miss reports `UNOBSERVED` (exit 2) with `partial=true`
  and keeps the score visible. `--max-age-seconds N` refuses a receipt whose
  landing is older than N seconds. The output reports receipt integrity,
  authenticity (always `UNOBSERVED`: the receipt is unsigned), the landing age
  and the observation-window age as separate fields (#681).
- `hyodo connect claude-code` states in its dry-run and `--write` output that
  the hook is a signal, not a sandbox: HyoDo emits decisions and the host must
  enforce them. `--json` output and the other targets are unchanged (#682).

### Changed

- `score_file(..., max_age_seconds=...)` now requires a positive integer and a
  receipt; anything else raises `ValueError`, matching the CLI (#681).
- Dependency refresh: markdown-it-py, annotated-doc, cyclonedx-bom and
  cosmic-ray, with matching locks (#678).

### Fixed

- A friction events line that is pathologically nested or holds an oversized
  integer is an unreadable line instead of a crash (#681).

### Factory Developer Preview (source checkout only, not in the package)

- `doctor` reports evidence axes separately and adds `verify-upstream`; an
  identical skill folder shipped twice is registered once, while any
  difference still blocks as `duplicate_skill_id` (#633, #677, #680).

## [4.22.10] - 2026-11-29

### Fixed

- Pin the Factory quickstart link in PyPI metadata to the release tag.
- Run the same description-link check on the built wheel and source archive
  before upload. No runtime behavior changes from 4.22.9.

## [4.22.9] - 2026-11-29

### Fixed

- Dashboard evidence can link Eternity to the verified JSONL row appended by
  the current run. A replaced checkout, partial row, redirected ledger, or
  malformed envelope cannot support that claim.
- A failed history append or unavailable descriptor does not erase gate
  evidence independently bound to the same clean checkout.

### Documentation

- The source-only Factory Developer Preview includes a reproducible quickstart.
  Factory remains outside the PyPI package.

## [4.22.8] - 2026-11-26

### Fixed

- `hyodo safe --json` and `hyodo policy check --json` emit ANSI-free, unwrapped
  JSON under `FORCE_COLOR=1`, `CLICOLOR_FORCE=1`, narrow terminals, and TTYs.
- Gate timeout and built-in gate failure paths retain bounded `stdout` and
  `stderr` failure evidence without letting one stream erase the other.
- `hyodo mcp stdio` binds `runtime_commit` from descriptor-pinned `root_fd`
  using `O_NOFOLLOW` and `O_NONBLOCK`, supporting standard repositories,
  detached `HEAD`, `packed-refs`, symbolic refs, and worktrees while failing
  closed on symlinks, FIFOs, embedded NUL/control bytes, traversal, and
  absolute `commondir` escapes.
- Release pipeline readback requires exact publication and installation
  readback evidence.

## [Unreleased]

## [4.22.7] - 2026-11-22

### Fixed

- Six-virtue lens receipts withhold coverage when the measuring code has
  unverified provenance, the target commit differs from the requested SHA,
  or the measurement time lacks a valid timezone. The history reader reports
  an unreadable latest receipt without substituting an older measurement.
- Public GitHub Release descriptions omit provisional release-chain receipts.

## [4.22.6] - 2026-11-21

Released exact-byte evaluation and file-inspection integrity corrections.
The signed GitHub tag, SBOM, PyPI OIDC provenance and independent installation
are measured 9/9 OBSERVED in `docs/releases/4.22.6.md`.

### Added

- `hyodo eval-compare --baseline <result.json> --candidate <result.json>` pairs two `hyodo eval` runs case by case and reports wins, losses, per-tag pass counts and an exact two-sided McNemar p-value. It refuses (`UNOBSERVED`, exit 2) when the runs observed different dataset bytes or case ids, or when either run did not complete. The verdict is evidence for review only; the exit code is 0 whenever a comparison was observed.

### Fixed

- Paired evaluation comparison now strictly rejects duplicate JSON keys,
  non-finite and overflowing numbers, malformed canonical SHA-256 strings,
  invalid case tags and invalid UTF-8 inputs. The CLI reports UNOBSERVED
  with exit code 2 rather than accepting ambiguous evidence.
- `hyodo eval` reads the dataset once and both parses and hashes that one snapshot, so `dataset_sha256` always describes the bytes that were evaluated; before, a file replaced between the parse and the hash read produced a receipt for different bytes. A dataset that is not valid UTF-8 is now `UNOBSERVED` (exit 2) instead of an uncaught `UnicodeDecodeError`, and a non-string `scoring` or custom `operator` (for example a list) is rejected as invalid input instead of crashing.
- `hyodo eval` rejects ambiguous JSON in the dataset (`UNOBSERVED`, exit 2) and in runner stdout (failed run, `runner_output_not_json`): duplicate object keys, `NaN` / `Infinity` literals, numbers that overflow to infinity, and integers beyond Python's digit limit. Runner stdout that is not valid UTF-8 is also `runner_output_not_json` instead of an uncaught `UnicodeDecodeError`.
- `hyodo eval` comparators no longer treat JSON booleans as numbers: `exact`, list `contains`, `json_path` and custom `equals` / `not_equals` / list `contains` compare `true` and `1` (or `false` and `0`) as different values, including inside nested objects and arrays, and custom `gt` / `gte` / `lt` / `lte` fail when either side is or contains a boolean. Equality is checked iteratively, so deeply nested values no longer risk a `RecursionError`. Numeric `1` and `1.0` still compare equal, and string `contains` is unchanged.
- `hyodo inspect` chunks a file only when the chunk pass re-reads exactly the bytes (full SHA-256) that the digest pass read and secret-scanned. A file that changed between passes, could not be re-read, or was swapped for a symlink to a directory or outside the tree is no longer listed in `files` with stale bytes or chunked from unscanned bytes: it moves to `unreadable` (`changed_during_inspect`, `chunk_read_error:<Error>`, `chunk_symlink_*`), lowers `coverage`, and prints a warning. Before, a failed re-read was dropped silently with full coverage, and changed bytes were chunked without a secret scan. The exit code stays 0.
- Factory example: on macOS, `killpg(pgid, 0)` answers `EPERM` for a group whose only members are unreaped zombies, so stale-lock recovery reported such a group `INVALID` and refused with `RUN_STATE_RECORD_INVALID`. A permission error now consults the `ps` scan: the group is `GONE` only when every listed member is a zombie and the scan is clean; another user's live group, an unparseable line or a failed `ps` stays `INVALID`. The `/proc`-only test is skipped on hosts without `/proc`.
- Factory example: the pre-exec gate restores the default `SIGPIPE` and `SIGXFSZ` before `execvp`, so a gated skill handles a closed pipe like a directly spawned one (`yes | head -1` ends with 141 instead of looping on `EPIPE`).
- Factory example: stale-lock checks no longer call a process gone when only its main thread is a zombie (`Threads:` > 1 in `/proc/<pid>/status`, unreadable status counts as alive), require two agreeing `/proc` scans before a group is `GONE`, and re-check `os.kill` when `/proc/<pid>` is missing (another PID namespace) instead of reporting the process gone.

### Evidence

- HyoDo #651 merged to main at a131314d4fc9421ffe056e471be7770e5aeac019.
- 56 focused eval/inspect/compare tests passed in a clean candidate worktree;
  synthetic read-race tests confirmed accurate digest and incomplete coverage.
- Signed tag, PyPI publication, provenance, and clean install are UNOBSERVED
  until measured by the existing versioned release pipeline.

## [4.22.5] - 2026-11-14

Safety scans that keep scanning past oversized files, gate-trust commands for hosts, and factory-example fixes so harness-built approvals, unenforced restrictions and fixed timestamps are never reported as authority or evidence, since 4.22.4.

### Added

- `hyodo gates trust show` (read-only view of the command set, its fingerprint and whether it is approved) and `hyodo gates trust approve --fingerprint --via` (records a host-attested approval for exactly that fingerprint, recorded as `external:<label>`; nothing is written on a mismatch), so a host can collect its operator's approval outside the terminal prompt.
- `hyodo check` with `.hyodo/gates.toml` now prints progress on stderr when stderr is a terminal: a start line after trust, `[i/N] name (pillar) ...` per gate, an elapsed-time heartbeat every 30 seconds while a gate runs, and each result. stdout, `--json` and `--quiet` output are unchanged.

### Changed

- `hyodo gates trust approve` now names the cause when the approval cannot be recorded because the state home path contains a symlink (for example macOS `/var` -> `/private/var`), instead of only saying it could not be read back. The no-follow guard on per-user state is unchanged: a symlinked state home still records nothing.

### Fixed

- `hyodo safe <dir>` no longer stops at the first file over the 200,000-byte read cap. It counts that file as unreadable, keeps scanning, and reports findings in the files after it, in both the plain and `--json` output. Coverage stays `UNOBSERVED`, the source keeps its `error:read:` prefix, and the exit code stays 2 ("Scan incomplete ... not a validation pass"). Before, one large file (for example a factory `lock.json` with about 120 or more skills) hid every finding in the files sorted after it. Other read errors, such as a path swapped mid-scan, still abort the scan.
- Factory example (`examples/factory-loop`): an approval request built by the harness is no longer treated as an approval. `AUTO_RUN` promotion and every `auto` execution now need a host-supplied `authority_verifier` that confirms who issued the receipt, and execution re-checks the stored receipt against the current `SKILL.md` hash and permission boundary. An `auto` run also refuses a skill whose `lock.json` content, boundary or source path changed between the run's start and that check, and a malformed stored receipt blocks the run instead of crashing it. Without a verifier, a skill stops at `TRUSTED` / `ASK_COMMANDER`. `approved_by` no longer has a default, and a `hyodo.serenity-approval/v1` schema is not accepted, because HyoDo does not issue approvals. A trust file without `ledger_digest` now fails the integrity check instead of passing it.
- Factory example: the approval request now also binds the module source path, a digest of every file in the skill's module tree (path, executable bit and content; only the module root's own `.git/` is left out, so nested `.git/` or `.hyodo/` directories are hashed; a symlink makes the module unbindable), the exact command the host will run, and the restrictions the host attests it enforces. `auto` execution re-checks the permission and every binding immediately before each skill's process starts (not once per wave), compares the command it is about to run, and runs the command with `CLAUDE_PLUGIN_ROOT` / `CLAUDE_SKILL_DIR` pointing at a read-only copy of the module tree checked against the approved digest, so a later edit to the original module (for example by an earlier skill in the same run) cannot change what those paths resolve to (outputs report `executed_from: MODULE_SNAPSHOT_PROVIDED` with `module_snapshot_coverage: UNOBSERVED`, because which files the process read is not observed, and `ORIGINAL_PATH_REFERENCED` when the command line visibly names the original module directory); a drift-demoted skill stays registered, reports its drift reason and can be promoted again; a changed `run.sh`, a different command or an edited `source_path` in `lock.json` now blocks the run instead of running under the old approval. A changed module tree or source path also demotes trust to `VERIFY`. The trust cache's `trust_stage`, `verifier_status` and `eval_verdict` can only block a run, never allow one.
- Factory example: approval names are host-neutral. `issue_serenity_approval_receipt` / `verify_serenity_approval_receipt` are now `issue_host_approval_request` / `verify_host_approval_receipt`, the schema `kingdom.serenity-approval/v1` is now `hyodo.factory-approval-request/v1`, `evaluate_and_promote_trust` takes `approval_receipt` / `approved_flag` instead of `serenity_receipt` / `serenity_gate_approved`, trust records carry `approval_receipt` / `approval_verified`, reasons use the `approval_` prefix, and the admission observation `source` default is `hyodo-factory.trust-ladder` instead of `kingdom.agent-loop.eros-gate`. No deprecated aliases are kept: these names never shipped in a release.
- Factory example: `boundary_enforcement` on every skill output now says what the runner actually enforces. `network_access=false`, `browser_automation=false` and declared `allowed_paths` / `allowed_tools` are reported `UNENFORCED` (dropping proxy variables stops nothing, and the allowlists are never evaluated) and `filesystem_write=false` is `PARTIAL` (workspace files only). `auto` execution is refused while a boundary relies on such a restriction unless the host passes `host_enforced_restrictions`, reported as `HOST_ATTESTED`; unknown names are rejected, and the attestation is bound into the approval request and recorded in agent events (`meta.tags`) and orchestration observations (`evidence_refs`). Each skill command runs in its own process group, which is killed when the skill exits or times out (`descendants_killed_after_exit`, and `process_group_killed_on_timeout` on a timeout); then any change under `.hyodo/factory/` (registry, lock, trust cache, host taste, including a planted symlink) is rolled back and recorded as a `factory_state_write_forbidden` violation, also when a parallel wave ends in an exception. A process that leaves the skill's process group, or any other same-user process, can still write there afterwards; that is not covered. Workspace restores unlink and recreate a changed file instead of writing or chmod-ing through it, so a symlink or hard link a skill planted to a file outside the workspace is never written to; a planted hard link is recorded as `hardlink_planted`, and a failed restore is reported as `restore_failed` instead of raising. `hosts` no longer reports `verified_live_contract: true` for hosts it never ran; every host is `live_contract: UNOBSERVED`. A write made during a parallel wave is recorded once for the wave with `attribution=UNOBSERVED` instead of being blamed on every skill in it. Validation that used `assert` (dropped under `python -O`) now raises.
- Factory example: `hyodo_factory.py run` exits `2` (UNOBSERVED) unless every routed skill executed and passed and an independent verifier ran and passed, instead of `0`; failures still exit `1`. The result carries `run_verdict`.
- Factory example: `--selective` activation is task-scoped. It no longer permanently disables every other registered skill: the previous `enabled` flags are restored after the run, also when the run raises. The run lock is taken before the activation and released only after the restore, so a concurrent run can no longer strand the registry; a failed restore is reported (`registry_state_after_run: RESTORE_FAILED`, `run_verdict` FAIL) without losing the run's result.
- Factory example: Personal Taste provenance. Gap analysis without a profile no longer silently uses `development`, and a profile's repo-shipped rules are labelled `PROFILE_DEFAULT` (`source: profile_default:<name>`) instead of `HOST_CONFIGURED`. Only rules from `.hyodo/factory/host_taste.json` or explicit feedback are `HOST_CONFIGURED` and passed to subprocesses as `HYODO_HOST_PERSONAL_TASTE_JSON`.
- Factory example: `add` / `update` record each module's origin in `lock.json` (source path, git remote URL with userinfo, query string and fragment removed, commit, dirty flag, module tree digest), and `doctor` reports `module_tree_drift` / `module_origin_drift` plus a per-module `module_provenance` state. A module whose provenance is unrecorded or unbindable, or an empty registry (`no_modules_registered`), makes `doctor` report `UNOBSERVED` with a warning (CLI exit `2`) instead of `HEALTHY`. A run lock whose owner pid no longer exists on this host is reported as `STALE_RUN_LOCK:<pid>` by the next run and as `stale_run_lock:<pid>` by `doctor`; the new `recover-stale-lock` command removes it only when what is checked holds: the owner pid is gone on this host and no group in the run's process-group record is alive (otherwise `ORPHANED_SKILL_PROCESSES`; the record can be erased by a skill that kills the harness first, so this is not proof that every skill is gone, and a lock with a live recorded group is removed only by the explicit, receipted `--discard-process-group-record` flag after inspection), restores flags a killed `--selective` run left from that run's own per-run record, and records a receipt in `.hyodo/factory/lock_recoveries.jsonl`. Recovery and taking a run lock share the lifecycle lock, and the stale lock is removed last, so a new run cannot start halfway through a recovery. The router docstring no longer states an unverified "170+" skill count; no count of external repositories or skills is verified anywhere.
- Factory example: evidence timestamps (agent events, orchestration and admission observations, verifier nameplates and attestations, `installed_at`, host promise and evaluator ingest defaults) are real UTC time instead of a fixed `2026-11-13T00:00:xxZ`. A lock row without `installed_at` reads as `UNOBSERVED`.
- Factory example: the per-run skill process-group record under `.hyodo/factory-run-state/` is protected like `.hyodo/factory/`: a skill run that changes it is rolled back and recorded as `factory_state_write_forbidden`, and the harness rewrites the record from its own in-memory list instead of reading back what is in the file. Any other same-user process, or a skill that kills the harness first, can still write it: erasing it can let recovery proceed while skills are alive, and forging it can block recovery. A recorded group id that no skill can have (`<= 1`, the checking process's own group or session, or one this user may not signal) or an unreadable record now makes the lock `UNKNOWN` (`process_group_record_invalid`; doctor `run_state_record_invalid:<pid>`) instead of `ORPHANED` forever; after inspection, `recover-stale-lock --discard-process-group-record` clears it explicitly, never automatically, and the receipt records the discarded content. Messages print an inspection command (`ps -A -o pid,pgid,command`) and never a kill command. Waiting for the lifecycle lock is bounded by `HYODO_FACTORY_LOCK_TIMEOUT_S` (default 30 s) and then fails with `LIFECYCLE_LOCK_BUSY`. Workspace restores report directories rather than restore them: a file replaced by a directory, or a directory made read-only, is reported as `restore_failed`, and a removed directory is recreated with default permissions only as far as needed to put its files back.
- Factory tests: the real-repository tests no longer pass with nothing attached when hardcoded private paths are missing. They read `HYODO_FACTORY_EXTERNAL_SKILLS_DIR` and skip explicitly when it is unset or holds no skill repositories.
- `hyodo safe` (text and `--json`) no longer reports `level: "low"` next to `coverage: "UNOBSERVED"`: when coverage is `UNOBSERVED` (nothing scanned, a missing path, or a file that could not be read) a score that would be `low` is reported as `level: "unobserved"`; findings in the files that were read can still raise it. `PARTIAL` coverage (a capped scan) still reports the level from its findings, which can be `low`. Exit codes are unchanged. `docs/SAFE_RULES.md` documents the levels and the exact exit codes.
- Factory example: skill discovery deduplicates by file identity, so on case-insensitive filesystems (macOS) `SKILL.md` and `skill.md` no longer register the same skill twice and fail with `duplicate_skill_id`. Hard-linked bodies in two skill folders still register as two skills.
- Factory example: stale-lock recovery (`_pid_alive` and `_process_group_state`) treats exited `<defunct>` zombie (`Z`/`X`) processes whose containers do not reap orphans as gone rather than blocking `recover-stale-lock`, while failing closed (`ALIVE` / `True`) when `/proc` scans hit unreadable/unparseable entries, when live and zombie processes share a group, or when the non-`/proc` `ps` fallback hits `subprocess.TimeoutExpired` (#628, #629).
- Factory example: skill subprocesses started with a start hook (`_run_skill_process`) are held behind a pre-exec `pass_fds` pipe gate (`python -I -c` trampoline) until `on_start` durably persists the child's PGID to `.hyodo/factory-run-state/<run_id>.process_groups.json`. If the parent dies (`SIGKILL`) or fails before releasing the gate byte, the child exits without executing the skill and registration failures terminate and reap the child; `recorded_process_groups` also fails closed (`None`) on symlinked or malformed records (#630).

### Evidence

- Release chain receipt: `docs/releases/4.22.5.md`.

## [4.22.4] - 2026-10-27

Fail-closed coverage, handoff evidence checking and dependency refresh since 4.22.3.

### Added

- Read-only exact-artifact handoff evidence checker with required checks by work kind, source/output pins, fresh run/time binding and receipt readback (54bfd95).
- Human-side friction events scored with re-checkable pointers (#557).
- MCP root-locked read surface with serve preflight and the reader root contract (#561).

### Changed

- Strict safety scans that are capped or unobserved now exit 2 as incomplete, including mixed high findings; oversized text is rejected instead of being reported as full coverage (54bfd95).
- Corpus listing continues after the body-read cap so late unreadable entries stay visible (#562, 54bfd95).
- Locked runtime and site dependencies moved for new advisories (filelock, GitPython, OpenTelemetry, aiohttp, certifi, virtualenv, undici, zod, fast-uri and others; #556, #558, #566, Dependabot bumps).

### Fixed

- Symlink loops are reported as unreadable on Python 3.13+, where a non-strict `Path.resolve()` no longer raises; `ruff:` skill rules run ruff from the interpreter that hosts hyodo (#577).
- Bounded regex, CORS header validation and runtime-dependency hash enforcement carried into main (54bfd95); MCP v1 pydantic-core hashes aligned (#576).

### Evidence

- Release chain receipt: `docs/releases/4.22.4.md`.

## [4.22.3] - 2026-10-09

Correctness maintenance for the two reproduced HyoDo defects in #543.

### Fixed

- Resolve a checkout-relative gate executable such as `./gate` against the
  checked target when probing its presence. This prevents a false `SKIP` when
  `hyodo check` is invoked from another directory or with `.` as the target.
- Report `written` after `connect --write` actually writes the connection
  files. Dry runs remain `would_write`; a repeat remains `up_to_date`.

### Evidence

- Source repair: #543, PR #544, merged as
  `5fd1fc8e600f3b1926fe3e281f0329c5342c52af`.
- Signed `v4.22.3` tag targets release merge
  `917d8ef01ad5b41d11cd0b056001a93aeb190529`. The GitHub Release,
  SBOM, PyPI provenance, and clean install are measured 9/9 OBSERVED in
  `docs/releases/4.22.3.md`. This does not establish live Claude Code hook
  enforcement.

## [4.22.2] - 2026-10-06

Release candidate for code-linked check evidence. Publication remains
unobserved until the release-chain receipt is measured.

### Changed

- `hyodo check --json` carries measured gate rows and timestamps with target
  provenance. History receipts preserve those fields without rewriting past
  rows (#539).
- The development lock updates `multidict` for the CI dependency audit; the
  published package runtime dependency declaration is unchanged (#539).

### Fixed

- A check made against another target no longer inherits provenance from the
  caller's current directory. A tree changed during measurement yields
  `UNOBSERVED` evidence and exit 2 rather than a trusted gate row (#539).

### Evidence

- Source: #539, merged as `7d0c021fa253f9117ded8531c0a446de612bf95f`.
- The release chain remains `UNOBSERVED` in `docs/releases/4.22.2.md` until
  tag, publication, provenance, and install readback are measured.

## [4.22.1] - 2026-10-05

Published from signed tag `v4.22.1`. The GitHub Release, SBOM, PyPI OIDC
provenance, and install smoke are measured in `docs/releases/4.22.1.md`.

### Changed

- `hyodo policy check` and `hyodo event record --policy` expose the policy
  validation detail (offending key and did-you-mean suggestion) beside the
  stable `policy_invalid` reason code, in a separate `detail` field and in
  human output (#516).
- `hyodo eval` names the rejected dataset id value, its type, and the accepted
  shape when a case id is invalid (#508).

### Fixed

- Public version wording: ROADMAP, CHANGELOG, the 4.22.0 release note, and the
  site current-state page no longer describe the published 4.22.0 as a
  candidate, so hyodo.app stops reporting 4.21.11 as the latest release (#532).

### Evidence

- No authority, reason-code, decision, or exit-code change. An invalid policy
  is still `UNOBSERVED` with exit 2; an invalid eval dataset is still
  `UNOBSERVED` with exit 2.
- The measured release chain is recorded in `docs/releases/4.22.1.md`.

## [4.22.0] - 2026-10-04

Published from signed tag `v4.22.0`. The GitHub Release, SBOM, PyPI OIDC
provenance, and install smoke are measured in `docs/releases/4.22.0.md`.

### Added

- The dashboard can display a host-supplied Promise observation without treating
  it as HyoDo execution authority (#518).

### Changed

- Site and development dependency maintenance already merged on main: Astro,
  Starlight, Python CI locks, and the scoped documentation-linter override
  (#511, #513, #519, #520, #521). These changes are not Python runtime
  dependencies of the published wheel.

### Fixed

- BYOG gate approval prompts render control characters visibly while retaining
  a fingerprint over the raw executable bytes. `hyodo gates trust revoke`
  invalidates persisted approvals, including environment-origin approvals
  (#517).
- The site lock's fast-uri, js-yaml and virtualenv advisory fixes are included
  from #521. Two later advisory findings on the Astro dependency tree remain
  under review in the release candidate; this entry does not claim they are
  cleared.

### Evidence

- Source baseline: main `83792c35a817da4d863379f520da5abdc339228b`.
  The immutable `v4.21.11` tag predates #517 and #521.
- Release-chain steps, signed tag, PyPI provenance and install smoke remain
  `UNOBSERVED` until the pipeline measures them.

## [4.21.11] - 2026-09-26

Policy configuration fail-closed maintenance release. Unknown policy keys no
longer silently weaken the operator's intended policy. No new HyoDo Core
capability is added by this release commit.

### Fixed

- `load_policy_config()` now rejects unknown root keys and unknown keys inside
  `[web]`, `[trust]`, and `[ephemeral]` with `PolicyConfigError`.
  Previously a typo such as `allowed_toolz = ["search"]` parsed cleanly as
  `allowed_tools=None`, so an unlisted tool could fall through to `ALLOW`.
  The same malformed policy now follows the existing fail-closed path:
  `policy_invalid` -> `UNOBSERVED`, exit code 2 (#505, #506).
- Unknown-key diagnostics name the offending key and add a did-you-mean hint
  for close typos. Valid `hyodo.policy/v1` files keep the same semantics; no
  schema version or policy capability is added (#506).

### Evidence

- #506 merged to main as
  `9e357c5ccb4f3663bae1592a7935c2963f3e6bd1`.
- Hostile regression before the fix: `allowed_toolz` erased the intended
  allowlist and the unlisted tool evaluated `ALLOW`. After the fix the real
  CLI reports `policy_invalid` / `UNOBSERVED`, exit 2.
- Focused policy/CLI verification: 182 passed. Full public verification: 2,141
  passed. Fresh main CI at `9e357c5` completed successfully across HyoDo CI,
  Smoke Test, Security verification, CodeQL SAST, and OpenSSF Scorecard;
  `Goodness - Serial Full Suite (main)` succeeded.
- Immutable `v4.21.10` targets
  `b3d8da5b32aefcb553da3414c69177fbad30d347` and therefore does not contain
  #506. 4.21.11 is the first release candidate that carries this fix.
- The 4.21.11 release chain is `UNOBSERVED` in
  `docs/releases/4.21.11.md` until publication is measured.

## [4.21.10] - 2026-09-25

Native hook root correctness release. An explicit `--root` is the storage and
policy root. No new HyoDo Core capability is added by this release commit.

### Fixed

- In 4.21.9, `hyodo event record --hook <host> --root A` and
  `hyodo policy check --hook <host> --root A` let the host payload `cwd`
  replace the root after mapping. A hook fired from worktree B wrote
  `B/.hyodo`, counted steps from B's ledger, and read B's policy and trust
  state. An explicit `--root` now wins for both commands and all native
  adapters (claude-code, codex, cursor). Without `--root`, the payload `cwd`
  stays the fallback root. A missing or blank `cwd` is still reported as
  malformed rather than repaired by `--root` (#501).

### Changed

- `hyodo connect claude-code` no longer writes `--root .` into the PreToolUse
  command, so both hook halves keep the payload-`cwd` fallback. Settings
  written by an older `connect` still carry `--root .`; with this release that
  pre hook resolves root from the hook process cwd. Re-running
  `hyodo connect claude-code --write` rewrites the owned entry (#501).

### Evidence

- Source commit: #501 -> `68f58cade006251d89a8ed0f9406bbc0cccdc8e7`.
- #503 -> `eb8e6844821f182aed1ab3546ce58d73f11b018d` and #504 ->
  `7d90db83421dbc1993ded783718f33a947faaa22` are release tooling only (not in
  the published package): the release pipeline judges CI checks against
  per-event expected-N/A allowlists, and requires the main-only serial suite
  to succeed on main.
- Publication is measured and sealed in `docs/releases/4.21.10.md`: 9/9
  OBSERVED (release-evidence run `36224167136`, PyPI publish/readback run
  `36224231839`, wheel sha256 prefix `643265d6bf691d2a`).

## [4.21.9] - 2026-09-25

Provenance correctness release. HyoDo no longer reports unknown as different.
No new HyoDo Core capability is added by this release commit.

### Fixed

- In 4.21.8, a source subtree that could not be read could be classified
  `SELF_OTHER_CHECKOUT` / `MISMATCH`: `Path.rglob` could hide a directory-scan
  `OSError`, so the unreadable subtree looked like missing files. Source
  traversal now surfaces that error, and an unreadable source subtree is
  `SOURCE_UNOBSERVED` / `UNOBSERVED` with `green_allowed=false` (#488).

### Evidence

- Source commits: #487 -> `ca0a2029d94ae2f37bc1b2bec466f5051b48fe8b`,
  #488 -> `1b3a0c1e417e1d136154b45308dc96c9fcb94790`.
- #487 is test-only: it makes the trust persistence golden fixture
  deterministic. It is verification evidence, not a product capability.
- Publication is measured and sealed in `docs/releases/4.21.9.md`: 9/9
  OBSERVED (release-evidence run `36158404831`, PyPI publish/readback run
  `36162825331`, wheel sha256 prefix `ee1a245993302962`).

## [4.21.8] - 2026-09-24

Publishes the already-landed evidence/judgment boundary. No new
HyoDo Core capability is added by this release commit.

### Added

- Preserve a validated `pillar` attribution on `hyodo.dashboard-evidence/v2`
  gate rows (#482).
- Emit deterministic `hyodo.lens-evidence/v1` records with explicit
  `OBSERVED` / `PARTIAL` / `UNOBSERVED` state, provenance, evidence refs, and
  `authority: UNOBSERVED` (#483).
- Preserve Eternity continuity sequence and gap reporting (#483).

### Changed

- Freeze legacy score derivation for `hyodo score --from-check` as
  compatibility only; scores, weights, aggregates, routing, and authority
  remain outside HyoDo's evidence boundary (#483).

### Evidence

- Source commits: #482 -> `d17c053744dc0fd317e99eb7169cc00cb11ff2e4`,
  #483 -> `872ecdca1ffa4c51682fd6b6ada586851cb2ec19`.
- Exact base-main CI was success before the release commit.
- Publication is measured and sealed in `docs/releases/4.21.8.md`: 9/9
  OBSERVED (release-evidence run `36063280175`, PyPI publish/readback run
  `36063407919`, wheel sha256 prefix `0dab4e34030abf53`).

## [4.21.7] - 2026-09-23

Security release. No new capability. Supersedes 4.21.6, whose PyPI
publication was withheld; its GitHub Release is left unchanged.

### Security

- Operator authority state moves out of the checkout. BYOG gate approvals,
  policy trust grants, MCP pairing records, scan-exception approvals, and
  ledger origin anchors live in per-user state (`~/.hyodo/state/`, or
  `$HYODO_STATE_HOME`), bound to the resolved workspace path. A same-named
  file inside the checkout is reported as ignored and carries no authority,
  so a repository can no longer ship its own approval.
- Policy trust grants are bound to the workspace identity, the policy file
  digest, the scope, and a 30-day expiry; any broken binding is level 0.
- Scan exceptions authored by the repository apply nothing until an
  operator approves their exact digest (`hyodo safe --approve-exceptions`)
  or automation pins it (`HYODO_SCAN_EXCEPTIONS_DIGEST`).
- A ledger that HyoDo did not append on this machine is `UNVERIFIED`: it
  cannot make continuity, the evidence report, runtime identity, or the
  legacy score look locally observed, and appending to it never launders it.

### Fixed

- `hyodo safe` reports `UNOBSERVED`, not `PASS`, when it observed no files
  (exit 2 under `--strict`).
- Sampled `hyodo check` runs report `gate_coverage` and `project_coverage`
  separately; `project_coverage: SAMPLED` means `complete: false`.

### Changed

- Release gate: a hostile-clone gauntlet attacks the built wheel in CI
  (`Goodness Gate - Safety`) and in `publish.yml` before upload.
- Upgrading: approvals are asked for once more, CI that relied on a committed
  receipt needs an explicit pre-approval, and `hyodo safe` in CI needs a
  path. See `docs/TRUST_BOUNDARY.md#upgrading-to-4217`.

### Evidence

- Publication is measured and sealed in `docs/releases/4.21.7.md`: 9/9
  OBSERVED (release-evidence run `35950299633`, PyPI publish/readback run
  `35951093300`, wheel sha256 prefix `c8237b9cf434dc5a`). The hostile-clone
  gauntlet passed 10/10 against the built wheel in that run and again against
  the wheel downloaded from PyPI.

## [4.21.6] - 2026-09-23

Maintenance release. Ships the deployed-runtime gap closed by #477 that
4.21.5 itself did not carry.

### Fixed

- Retired-reader registration GC: before a new MCP reader registers, records
  whose PID/process-start identity is provably retired (SIGTERM, SIGKILL,
  crash, reboot) are removed at startup; an unobservable identity is never
  treated as dead. Without this, 4.21.5 deployments kept collecting
  registration residue after every unclean reader exit.
- Release candidate planning accepts both coherent candidate states
  (`UNPREPARED` and `PREPARED`) instead of rejecting a fully prepared
  candidate with contradictory validations.

### Evidence

- Source: PR #477 (commit 0cd61af) merged to main as 191580419b1ae2fdc40cfa6a3a5895b7e54c1e39.
- Verified on merged source: 31/31 focused tests (test_release_plan,
  test_mcp_readers), SIGKILL/SIGTERM crash-residue pruning measured live,
  ruff/pyright clean, `scripts/verify-public.sh` PASS.

## [4.21.5] - 2026-09-23

MCP reader cutover patch. A runtime promotion is no longer complete when a
pointer moves; it is complete when every live MCP reader has converged on the
new slot, and a reader that has not converged refuses to measure.

### Added

- MCP readers register themselves (PID plus process start time, parent host,
  server and Python version, configured and resolved root, runtime commit) in
  `~/.hyodo/runtime/mcp-readers/` and remove the record on exit.
- `hyodo mcp census --expect-root PATH` joins those registrations with the
  live process table and classifies readers as `CURRENT`, `STALE`, `UNKNOWN`
  (live but unregistered, for example started before this release), or
  `RETIRED`. `PROMOTION_COMPLETE` (exit 0) only when no stale or unknown reader
  is live; otherwise `PROMOTION_INCOMPLETE` (exit 1); `UNOBSERVED` (exit 2)
  when the process table cannot be read. The census is evidence for the host's
  promotion decision, not the decision. See `docs/MCP_READER_CUTOVER.md`.
- MCP access rows record `server_pid`, `server_started_at`, `server_version`,
  and `runtime_commit`; older rows read back as `null`.

### Changed

- A reader whose pinned root no longer matches its configured root, or whose
  package code was replaced (or can no longer be read) on disk, now refuses
  measurement tools with `STALE_RUNTIME_RECONNECT_REQUIRED` (exit code 2)
  instead of answering for a retired runtime. `get_local_context` keeps
  working and reports the reader state. The public MCP tool list is unchanged.

### Fixed

- The local publication pipeline now runs the PyPI provenance/install readback
  with the same Python interpreter that launched the pipeline instead of an
  ambient `python3`. This prevents a host Python below HyoDo's supported
  range from producing a false release-block after PyPI publication succeeds.

### Evidence

- Reader-census suite (including a live stdio reader re-pointed through a
  symlink), public-package verification, and exact-head remote CI passed
  before publication.
- Publication is measured and sealed in `docs/releases/4.21.5.md`: 9/9
  OBSERVED (release-evidence run `35895473223`, PyPI publish/readback run
  `35895615574`, wheel sha256 prefix `932c3db0b97538c1`).

## [4.21.4] - 2026-09-23

Provenance identity patch. This release closes the installed-wheel false green
found in 4.21.3 and carries the zero-detection `hyodo init` documentation
correction already landed on main.

### Fixed

- Measurement provenance no longer calls a self-measurement green on the word
  of a path or of git. Against the public 4.21.3 wheel, a clean, committed
  edit to `hyodo/` still produced `SELF_SAME_CHECKOUT` / `effective=PASS`
  when the virtualenv lived inside the target. Installed copies are now
  compared by their actual `hyodo/` source content rather than by an enclosing
  repository commit.
- Different source stays `SELF_OTHER_CHECKOUT` (`MISMATCH`); unreadable source
  stays `SOURCE_UNOBSERVED`. The first differing path is shown without
  changing the receipt schema.
- Comparison skips only named tooling/cache/editor artifacts, normalizes CRLF
  only for text-like files, keeps arbitrary dotted paths and binary bytes in
  scope, and uses filesystem identity for same-directory checks.
- One verdict relaxes: a wheel outside any git repository measuring a
  byte-identical checkout is now `OBSERVED` instead of `SOURCE_UNOBSERVED`
  because equal files are the evidence the commit check could not obtain.
- `install_mode` now reports `editable` for editable installs.

### Documentation

- Clarify `hyodo init` zero-detection behavior: no live
  `.hyodo/gates.toml` is created; an inert `.hyodo/gates.toml.example`
  is written and the sampled fallback remains active.

### Evidence

- Provenance regression suite, public-package verification, exact-head remote
  CI, and isolated built-wheel adversarial replay passed before publication.
- Publication is measured and sealed in `docs/releases/4.21.4.md`: 9/9
  OBSERVED (release-evidence run `35869925959`, PyPI publish/readback run
  `35870073157`, wheel sha256 prefix `7abfc0219e51804f`).

## [4.21.3] - 2026-09-22

Republished release: the same code as 4.21.2 plus the publication-order fix
merged in #463. 4.21.2 itself remains an incomplete immutable historical
release — its GitHub Release was published before its SBOM evidence existed and
cannot be amended — so this version exists to publish that content through the
corrected pipeline. The 4.21 check status, coverage, and exit-code contracts
are unchanged.

### Added

- The release pipeline owns publication as a strictly linear state chain
  (`MERGED -> TAGGED -> DRAFT_CREATED -> EVIDENCE_BUILT -> EVIDENCE_ATTACHED ->
  DRAFT_VERIFIED -> PUBLISHED -> PYPI_PUBLISHED -> PROVENANCE_VERIFIED ->
  INSTALL_VERIFIED -> READBACK_VERIFIED`). Wrong order is refused: `PUBLISHED`
  is reachable only from `DRAFT_VERIFIED`, after the pipeline re-observes the
  draft Release and both SBOM assets, and publication requires human authority
  bound to the merged SHA. A Release that is already published blocks any
  further mutation.
- `scripts/release/pipeline.py --publication` drives the post-merge stages with
  a dry run by default. The release workflows are mapped to pipeline states;
  renaming or reordering their jobs fails a test.

### Changed

- None beyond #463. All other content is identical to 4.21.2 and is described
  in that entry.

### Fixed

- The publication sequence is owned by the release pipeline instead of manual
  operator steps, so the 4.21.2 failure mode (a Release published before its
  SBOM evidence) is refused rather than merely discouraged.

### Evidence

- Pre-release source verification is recorded in the release-preparation PR.
- Publication measured and sealed in `docs/releases/4.21.3.md`: 9/9 OBSERVED
  (release-evidence run 35796483911, PyPI publish run 35796591943).

## [4.21.2] - 2026-09-22

Not published to PyPI. The GitHub Release was published before its SBOM
evidence was attached and is immutable; see `docs/releases/4.21.2.md`.

Verification-plumbing honesty patch. The 4.21 check status, coverage, and exit-code
contracts are unchanged.

### Added

- Safety JSON includes additive `text_scannable_files`, separating text files that
  are eligible for the built-in scanner from the wider selected corpus.

### Changed

- `scripts/verify-public.sh` bootstraps a standard pipless uv project environment
  with `uv pip` before continuing through the existing locked verification path.
- Test-integrity output now says a test has no *recognized explicit assertion
  construct* instead of claiming that every such test "asserts nothing"; finding
  categories and strict-test behavior are unchanged.
- Safety output recommends `--max-files 0` only for files omitted by the file cap;
  non-text/binary files are reported separately because removing the cap cannot
  make the built-in text scanner observe them.
- `scripts/verify-public.sh` re-runs the published-description check against the
  wheel and sdist it just built, with `HYODO_REQUIRE_BUILT_ARTIFACTS=1`, and
  requires exactly one pass. Previously every automated lane skipped that check
  because no lane built artifacts before pytest. Source-only runs still report it
  as UNOBSERVED.
- The public-language test no longer allows the six virtue syllables anywhere:
  bare-syllable prose is now rejected, and a syllable passes only in the
  canonical trilingual label form (its hanja glued to it, an English name
  nearby). Research docs and test strings that the stricter gate flagged were
  corrected. A complete label mentioned inside an English sentence (for example
  `Hyo (<hanja> / <syllable>) is one of the six axes`) is label usage, which the
  policy allows, not Korean prose.
- The `public-language` CI job now judges commit messages, PR title, and PR body
  with the same function as the tracked-file test
  (`find_public_language_offenses`). It had kept its own copy of the old rule,
  so bare virtue-syllable prose still passed in commit and PR text after the
  file gate was tightened. A regression test fails if any tracked file or the
  workflow re-implements the rule.

### Fixed

- Re-running the release-chain verifier with identical states and durable evidence
  no longer rewrites only the receipt measurement timestamp and dirties the
  checkout. First measurement and changed evidence still update the receipt.

### Evidence

- Pre-release source verification: ruff/format clean, pyright 0 errors, focused
  regression 74/74, full public verify PASS with 1,883 tests passed / 1 skipped
  (the skip is the source-only UNOBSERVED artifact case), built-artifact README
  check 1 passed, package/Twine/sdist/wheel smoke PASS.
- Publication evidence remains UNOBSERVED until the 4.21.2 release chain runs.

## [4.21.1] - 2026-09-22

Public CLI identity readback patch. The 4.21 verification-honesty semantics and
machine contracts are unchanged.

### Fixed

- Top-level `hyodo --version` now uses the same canonical product identity as
  `hyodo --help`, `hyodo version`, and `hyodo start`.
- The post-publish cold-install verifier now requires the exact canonical
  `hyodo --version` line, so stale public identity wording cannot pass release
  verification merely because the version number is present.

## [4.21.0] - 2026-09-22

Honesty release for `hyodo check`. The 4.20 machine contract is unchanged:
exit codes and the existing JSON keys keep their meanings, and everything new
is additive.

### Added

- `hyodo check` reports `coverage` (`FULL` / `PARTIAL` / `NONE`), `complete`,
  and `effective` beside the legacy `status`, so a declared-but-unexecuted gate
  is visible instead of being absorbed into a pass.
- BYOG runs report `trust.via` (how the command set came to be approved) and
  `trust.persistence` (whether the approval receipt could actually be stored).

### Changed

- The human verdict line now renders `effective`. One passing gate beside one
  skipped gate prints `HYODO UNOBSERVED`, not `HYODO PASS`; the exit code and
  the JSON `status` for that run are still `0` / `PASS`.
- Measurement provenance of `MISMATCH` or `UNOBSERVED` downgrades `effective`
  to `UNOBSERVED`. The 4.20 `status` semantics for both cases are preserved.
- A refused BYOG command set now lists the exact commands it did not run and
  no longer prints the environment variable that would skip the refusal.
- `hyodo init` with nothing detected writes `.hyodo/gates.toml.example` instead
  of a live, empty `.hyodo/gates.toml`, so `hyodo check` keeps its built-in
  sampled fallback rather than reporting zero executed gates.
- Product wording across `--help`, `version`, and `start` is now
  "Local evidence verification for AI-assisted work."

### Fixed

- A trust receipt that cannot be written is reported as
  `trust.persistence: UNOBSERVED` rather than silently swallowed, and never
  rewrites a gate result.
- `hyodo init` no longer implies that the presence of a project file is itself
  a detected tool.

## [4.20.2] - 2026-09-20

Evidence-correctness patch for the post-4.20.1 source line. The immutable
4.20.1 artifacts are not replaced.

### Fixed

- Lens reconciliation no longer treats a historical tool-name compatibility
  mapping as measured lens evidence. Tool names, metadata tags, and an
  `output_digest` alone remain `SEMANTICS_UNOBSERVED`.
- A tool event is counted as `MAPPED` only when explicit lens-semantic evidence
  is present through paths, URLs, method, or a policy `rule_id`.

### Changed

- The 4.20.1 release receipt is reconciled to the already-observed signed tag,
  GitHub Release/SBOM, PyPI provenance, and install smoke without changing the
  published 4.20.1 artifacts.

### Evidence

- Frozen 9,621-event ledger remains byte-identical
  (`05b4dc6b6fddb1fda9b45ec221e4e1b21a0aeb957c8f00e37743acf9bca120c7`).
- Canonical reconciliation reports 8 `MAPPED`, 5,200
  `INSUFFICIENT_MEASUREMENT`, 4,413 `SEMANTICS_UNOBSERVED`, and 0
  `MAPPING_GAP`.
- Signed tag, GitHub Release + SBOM, PyPI provenance, and install smoke are
  recorded in `docs/releases/4.20.2.md`.

## [4.20.1] - 2026-09-20

Evidence-preserving follow-up after the 4.20.0 publication. This release
contains the post-release Codex adapter, evidence-graph, public-surface, and
release-truth reconciliations from `main`.

### Added

- Codex host events preserve the host-named model field when it is a valid
  string, and link a `tool_result` to its corresponding `tool_call` when the
  host supplies a shared tool-use identifier.
- Verification and evidence-graph views preserve participant identity,
  explicit endpoints, timestamp ordering, and intent-review provenance.

### Changed

- Public documentation and site surfaces now state the current HyoDo boundary,
  release version, privacy scope, and evidence limitations consistently.
- Secret-scan workflow scope and development dependency metadata are aligned
  with the current repository contracts.

### Fixed

- Codex adapters read the installed host's `tool_response` field instead of
  assuming `output` or `result_json`, so observed result digests are retained
  when the host actually sends them.
- Terminal outcome remains `UNOBSERVED` when the producer exposes no structured
  terminal mode; result text is not promoted into success, failure, or
  authorization evidence.

### Evidence

- Signed tag, GitHub Release + SBOM, PyPI provenance, and install smoke are
  recorded in `docs/releases/4.20.1.md`.

## [4.20.0] - 2026-09-19

### Added

- Opt-in intent reviews compare host-supplied scalar requirements and link
  previous reviews without inferring user intent or granting authority.
- Local and public file viewers show comparison evidence, missing dimensions,
  and changed requirements separately from policy rationale.

### Fixed

- Preserve distinct graph participants and explicit From/To endpoints; do not
  classify unknown participants as workers.
- Order recorded timestamps across runs and separate time navigation from
  independent continuity and virtue observations.
- Correct storefront version, privacy, first-run, and worked-example claims.

### Evidence

- Source changes landed in PR #429. Release verification and publication
  evidence are recorded separately in the release chain receipt.

## [4.19.9] - 2026-09-19

Storefront repairs from the 2026-09-19 first-visit audit. The version bump itself
carries no runtime change, but the release ships the whole delta since 4.19.8 —
see "Scope of the delta since 4.19.8" in `docs/releases/4.19.9.md` for the
measurement and for the three compatibility facts that were checked. This entry
previously claimed that the CLI contracts, exit codes and evidence semantics were
unchanged, which described the bump rather than the release; the tagged tree
still carries that sentence because release tags are not re-cut.

### Fixed

- The published project description now carries links a reader can open. Every
  relative link in `README.md` resolved under `https://pypi.org/project/hyodo/`
  and returned 404, including Quick Start, the gate syntax reference, and the
  licence. An in-tree build hook rewrites them for the published metadata only,
  pinned to this version's tag, so `README.md` stays relative for GitHub readers
  and a reader of this version sees this version's documents.
- The optional MCP extra is now installable by the reader who is told to install
  it. Six CLI call sites advised `pip install 'hyodo[mcp]'` while the documented
  install command is `pipx install hyodo`, which is isolated: the pip install
  succeeded in another environment and the SDK stayed missing. The advice now
  names the path for each installer.
- The homepage hero keeps its copy in normal flow. It was absolutely positioned
  inside a clipped full-viewport section, so the section could not grow and the
  heading was pushed off the top of small and short screens.

### Changed

- The web quickstart states its prerequisites and the working directory before
  the first command, and installs the optional extra into the environment that
  runs `hyodo`.
- `scripts/verify-public.sh` lints the same paths as the CI lane.

### Evidence

- Release chain receipt: `docs/releases/4.19.9.md`.
- Published-description readback is enforced by
  `scripts/release/verify-pypi-release.py` in the post-publish job; a relative
  link or a link pinned to another ref fails the release.

## [4.19.8] - 2026-09-17

### Added

- Adds a read-only KINGDOM/HyoDo runtime GC dry-run classifier that protects
  active, pinned, and dirty-unique runtime slots and emits machine-readable
  disposition records.

### Changed

- Converges the public package version, PATH-installed CLI, and runtime
  identity contract on HyoDo 4.19.8 without claiming publication or host-owned
  orchestration authority.

### Evidence

- Records the 4.19.8 source/runtime identity and release-preparation state;
  publication evidence remains a separate gate.

## [4.19.7] - 2026-09-15

### Added

- `hyodo skill-eval --input <file> [--json]`: an evidence-only Skill Eval v1
  oracle (`hyodo.skill-eval/v1`). It never executes anything; it reads one case
  plus the observed execution, evidence, effect readback, receipt, and
  authority envelope and returns `PASS`, `FAIL`, `HOLD`, or `UNOBSERVED`. An
  evidence gate enforces observation, freshness, producer, correlation, and
  integrity for every required evidence key before the semantic verdict runs.
  Exit codes: `0` PASS, `1` FAIL, `2` HOLD or UNOBSERVED. The contract is
  documented in `docs/SKILL_EVAL_V1.md`.

### Fixed

- The dashboard renders an explicit null `measured_at` as `Not measured`
  instead of the string `None`.

### Changed

- Dependabot groups `pydantic`, `pydantic-core`, and `pydantic-settings` in
  the MCP SDK v1 compatibility lane so the hashed lock stays resolvable.
- Release preparation accepts the current ROADMAP release-target sentence form.

### Evidence

- TODO: attach release receipt evidence.

## [4.19.6] - 2026-09-15

### Fixed

- Binds the dashboard loopback listener before initial evidence collection and
  reports explicit `starting`, `failed`, and `UNOBSERVED` states until evidence
  is measured.
- Includes pytest skip and expected-failure reasons in the test-gate message.

### Documentation

- Reframes the public product description around open, model-agnostic evidence
  and verification; the site headline asks what proves an AI completion claim.
- Clarifies that HyoDo's six reference values do not define one canonical
  score. The existing five-input geometric-mean score remains for compatibility
  while its replacement is being updated; `HYOGOOK V5` is explained as the
  internal name for that older calculation.
- Separates HyoDo's in-scope evidence decisions from an integrating host's
  action authorization, and labels release-readiness checks as gates rather
  than a computed score.

## [4.19.5] - 2026-09-13

Public artifact convergence patch. This release republishes the corrected
public sdist scope under a new immutable version; HyoDo 4.19.4 artifacts are
not overwritten.

### Fixed

- Excludes checkout tests from the public sdist while preserving the public
  package, release documents, and runtime identity schemas.
- Aligns the release chain with the canonical `main` source and its measured
  public artifact hashes.

### Evidence

- Release evidence records the exact source SHA, wheel and sdist hashes,
  sdist size and entry count, PyPI fresh-download equality, and OIDC
  provenance after publication.

## [4.19.4] - 2026-09-12

Bounded retrieval provenance maintenance patch. The 4.19.3 artifacts remain
unchanged; see the [4.19.4 release receipt](docs/releases/4.19.4.md).

### Added

- `provenance.retrieval/v1` normalization with deterministic result digests and
  projection IDs.
- Fail-closed event validation, privacy bounds, and ledger round-trip coverage
  for QMD retrieval provenance.

### Changed

- Raw retrieval receipts and QMD result bodies are rejected from the HyoDo
  ledger carrier; gate `evidence_refs` remain separate.

### Evidence

- Local focused tests and static checks are the implementation evidence.
- The signed tag, GitHub Release, SBOM, PyPI artifact, provenance, and install
  smoke are recorded in the [release receipt](docs/releases/4.19.4.md).
- KINGDOM and Neo4j downstream evidence is separate from HyoDo release status.

## [4.19.3] - 2026-09-11

Final closure release for the post-4.19.2 source line.

### Added

- Graph v2 multi-parent DAG normalization/export/viewer support with deterministic
  parent handling, Tarjan SCC validation, and preserved v1 compatibility.
- Information Flow Attestation v0 as an observer-only privacy-lineage surface;
  attestation never grants execution authority.
- Canonical runtime identity v1 schema/pin bytes in public wheel, sdist, and the
  Astro site's `/schemas/` route.

### Fixed

- MCP access-audit write/read loss is fail-visible as `UNOBSERVED` rather than
  silently looking healthy while the tool operation succeeds.
- Release-note drift has a read-only verifier; remote-unavailable evidence stays
  `UNOBSERVED` and mutation requires explicit apply plus post-write readback.
- The sdist guard validates declared package scope instead of enforcing a brittle
  compressed-byte ceiling.

### Evidence

- Signed `v4.19.3` tag targets the canonical `main` release commit.
- GitHub Release is published with CycloneDX SBOM and checksum assets.
- PyPI wheel and sdist are published through OIDC provenance and pass a neutral-cwd
  clean-install smoke.
- Wheel, sdist, source, and live `hyodo.app` runtime-identity contract bytes were
  read back as matching.

## [4.19.2] - 2026-09-10

Host adapter ledger fix: one tool call now leaves both of its canonical events.

### Fixed

- Codex and Cursor host adapters no longer collapse one tool call into a single
  ledger entry. The `tool_call` and `tool_result` derived from the same host
  `tool_use_id` now carry distinct `event_id`s, qualified as
  `{host}:{event_name}:{tool_use_id}` — the shape the specialized-hook digest
  path already used. A bare tool id made the second half an `event_id` conflict,
  so the ledger refused it and half of the observation spine was dropped in
  silence. Only the mapper was under test, and it never recorded both halves of
  one call, so every fixture passed. Note for existing ledgers: host-adapter
  `event_id`s written by 4.19.1 used the bare tool id, so replaying such a
  payload now yields a new id instead of deduplicating.

### Evidence

- `scripts/verify-public.sh` passes end to end — version sync, ruff, pyright,
  pytest (1362 passed, 1 skipped), shell syntax, wheel and sdist build, sdist
  package boundary, wheel install smoke, CLI smoke, claim regression.
- Recording both hooks of one Codex tool call against a real ledger now leaves
  two lines (`codex:PreToolUse:<id>` as `tool_call` and
  `codex:PostToolUse:<id>` as `tool_result`) where 4.19.1 left one.
- Live Cursor and Codex callback observation stays `UNOBSERVED`. This release
  makes the two-event path recordable; it does not claim an installed host
  emitted it.

## [4.19.1] - 2026-09-10

Cursor/Codex native hook normalization and release-surface provenance.

### Added

- Cursor and Codex host adapters for canonical `hyodo.agent-event/v1`
  tool-call and tool-result observation.
- Real Cursor specialized-hook payload coverage for shell, MCP, and file edit
  events.

### Changed

- Native host mapping now preserves privacy-minimized argument, output, and
  path digests while keeping lifecycle events explicitly unobserved.

### Fixed

- Cursor specialized hooks no longer lose top-level `command`, `file_path`,
  `edits`, `output`, or `result_json` fields.

### Evidence

- Adapter fixtures and clean wheel install smoke pass on the release candidate.
- Native Cursor/Codex response serialization is fixture-verified; live
  Cursor/Codex callback observation remains `UNOBSERVED` in this release.

## [Unreleased]

### Added

### Changed

### Added

- Codex events record the model the host names. `meta.model` is a v1 slot that
  read null on every live event because the adapter never looked, while the
  host sent it on both tool hooks. A non-string value is left out rather than
  coerced into a claim, and a host never observed sending the field declares
  nothing rather than having it guessed at.
- A Codex `tool_result` now names the `tool_call` it answers. Both halves
  share the host's `tool_use_id`, but nothing in the event said one caused the
  other, so a graph reader could not join them from the event alone. The
  canonical parent is derived from that same tool id under the host's call
  event name, which keeps the mapper pure -- no ledger lookup. Without a host
  tool id the event_id is a payload digest and no parent can be derived, so
  none is invented. When the call is missing, the existing v1 validator
  reports `unresolved_ref`; dropping the link instead would make a gap in the
  host's own output look like a complete record. Correlation identity, causal
  parent and evidence reference stay three separate things.

### Fixed

- The Codex host adapter reads the result the host actually sends. An
  installed `codex-cli 0.154.0` names it `tool_response`; the adapter looked
  for `output` and `result_json`, so every live tool result was dropped and
  `io.output_digest` read null. Fixtures never caught it because the Codex
  fixture sends no result field at all and no test asserted the digest.
  The field name is host vocabulary, so hosts now declare their own result
  keys rather than the shared mapper assuming one name fits all. A result
  digest is also only derived for result events: a `tool_call` carrying one
  would be a claim about something that has not happened yet.
  `exit_code` and outcome remain unmapped -- Codex sends no structured
  outcome, and inferring one from result text would not be an observation.


## [4.19.0] - 2026-09-10

Evidence review and ledger-readiness follow-up after the public 4.18.0
release and KINGDOM Measured Run #3 Evidence Pack v1.

### Added

- Evidence-root dashboard review mode for sealed ledgers, preserving explicit
  `UNOBSERVED` states for gates and safety instead of executing local checks.
- Optional non-negative `io.duration_ms` event measurements are preserved in
  report graphs without inferring missing timing.

### Changed

- Agent-event ledger reads now stream JSONL lines instead of materializing the
  entire file as an intermediate string list.

## [4.18.0] - 2026-09-09

Release readiness and measured execution preparation: sampled checks now
preserve their scope in compact output, and public verification validates
artifacts from an isolated wheel installation. The release also adds the
read-only DAG observation adapter and generic FrictionEvent v0 contract for
measuring external orchestration without moving execution authority into HyoDo.

### Added

- Regression coverage for sampled fallback output and BYOG boundaries.
- `hyodo.orchestration-observation/v1` and `hyodo.friction-event/v0` contracts
  for serial/parallel topology, joins, retries, waits, rework, intervention,
  and unresolved observations.

### Changed

- `hyodo check --json` and `--quiet` disclose bounded sampled syntax checks.
- Public verification builds into an isolated directory and tests a clean wheel environment.
- DAG observation remains a sidecar measurement surface; it does not schedule,
  authorize, or score execution.

## [4.17.0] - 2026-09-08

Instrumentation release: the CLI gains a local-only friction preview so a
real agent run can be measured under an explicit version string, and the
post-4.16.0 false-green fixes for monorepo TypeScript, capped `safe` scans,
and gate-less targets ship together with the documentation honesty pass.

### Added

- `hyodo friction` (local-only Friction Contribution v1): `status`,
  `preview`, `on --yes`, `off`, and `contract` derive a coarse
  `hyodo.friction-contribution/v1` record from the local
  `hyodo.agent-event/v1` ledger. OFF by default; `on` enables local
  preparation only and persists `network_consent: false`. There is no
  collector endpoint, uploader, or network transport in this release, and
  raw goals, ids, prompts, code, and paths are never copied into the record
  (`docs/FRICTION_CONTRIBUTION.md`, site `docs/friction-contribution`) (#216).
- Site `docs/research`: the Adaptive Collaboration Layer (ACL) working
  research note — three-question separation (Authority / Support
  allocation / Evidence Gate), the invariant that population evidence never
  grants execution authority, and an honest empirical baseline. It is a
  working note, not a claim of peer review or venue acceptance (#215).

- `docs/GATES_SYNTAX.md`: a field-by-field reference for `.hyodo/gates.toml`
  (types, required/default, and the exact validation error `hyodo check`
  prints for each malformed value), linked from `README.md` and
  `docs/README.md`.
- `examples/host-policies/`: a dual-host `allowed_tools` copy file listing
  Claude Code names (`Read`, `Bash`, …) next to Cursor/demo names
  (`read_file`, `search`, …). It is an allowlist, not a hook adapter —
  `hyodo connect cursor` / `codex` stay UNOBSERVED (#204 item 31).
- `docs/HOST_CONTRACT.md`: what the Claude Code hook mapper copies
  (`file_path` / `url` / `command` digest) versus what the host still
  owns — no `Bash(rm *)` matcher, empty `tool.paths` skip
  `blocked_path_globs`, missing URL shape is not ALLOW (#204 items 17–21, 23).
- `docs/MISREAD.md`: easy over-reads of missing policy, CI `hyodo check`,
  one Claude session, shadow mode, the starter policy, and local trust
  grants (#204 items 8–14).
- Public `/evidence-graph/` can opt in to render a local
  `hyodo.evidence-graph/v1` JSON file in the browser (no upload, no
  remote ledger). The default view stays the 14-event demo fixture.
- `docs/FULL_BODY.md`: who may enable `--full-body` /
  `--allow-full-body`, that the ledger is not rotated or redacted, and
  that MCP clients cannot self-upgrade (`hyodo mcp serve` has no
  `--allow-full-body`) (#204 item 33).
- `docs/CLAIMS.md`: what public pages do not claim — no implied
  installed base, star count, or "teams using HyoDo"; the PyPI badge is
  a version string; the Integrity Score is not social proof
  (#204 item 34).

### Changed

- The installed `hyodo` console script now resolves to
  `hyodo.cli.dispatch:app`, which wraps the unchanged `hyodo.cli.main`
  surface and registers the `friction` sub-app; every existing command and
  callback registration is intact (#216).
- `hyodo check` on a target that is neither a HyoDo checkout nor carries
  `.hyodo/gates.toml` now runs the built-in, language-agnostic general gates
  labelled "Default gates (built-in, sampled)" with an explicit
  "not a full-project BYOG validation" note, instead of exiting 2 with
  guidance only. A `gates.toml` or HyoDo checkout still bypasses the
  fallback, and a target with no supported files is still UNOBSERVED (#202).

- docs: clarify the `.hyodo/` tracking split — `policy.toml` and
  `gates.toml` are team-shared policy and should be committed, while
  everything else HyoDo writes under `.hyodo/` is per-machine runtime state
  and should be ignored; this repo's own `.gitignore` now follows that split
  (`docs/CONNECT.md` "What to commit", `README.md`, `hyodo init` output).
- Docs/CLI: stop listing Cursor and Codex as if hook wiring shipped. The
  start guide, Quick Start, demo script, and site quickstart now separate
  `hyodo connect` (Claude Code / pre-commit / GitHub Actions) from
  `hyodo mcp config` (includes Cursor). `connect cursor`/`codex` remain
  UNOBSERVED (#204 item 31 / E.5).
- Docs: fixed site/docs drift against 4.16.0 — reworded the `ANTHROPIC_PROOF.md`
  "no separate Claude-only code path" claim to scope it to the shared gate/
  policy engine, documented the `hyodo connect claude-code --write` starter
  `.hyodo/policy.toml` bootstrap on the Connect site page, added `hyodo
  safe`'s `scope`/`coverage` output fields to the site quickstart, and added
  a `hyodo score --from-check` section to the site philosophy page.
- `docs/M5_REMOTE_CONNECTOR_CONTRACT.md`: boxed "Not equivalent" —
  `hyodo mcp stdio` / loopback / Tailscale are implemented;
  `https://mcp.hyodo.app/mcp` and ChatGPT stay contract-only and
  `UNOBSERVED`. The North Star is a product direction, not a live
  ChatGPT path (#204 item 32).
- Onboarding, site quickstart, and `hyodo mcp contract`: the remote
  connector is not live and is not a shipped path next to stdio
  (dropped "not live yet").
- Site why-hyodo and the FDE example README point at `CLAIMS.md` /
  `FULL_BODY.md`.
- `docs/CODEX_HANDOFF_NEXT.md`: replace the stale 4.4.0 "next is M1"
  queue with current implementer notes. Local stdio/loopback/Tailscale,
  `schema`/`eval`/`report`, and `hyodo dashboard /graph` are shipped;
  remote ChatGPT / `mcp.hyodo.app` stay contract-only.
- `docs/M5_REMOTE_CONNECTOR_CONTRACT.md` and
  `hyodo/connector_contract.py`: drop "Until M5-B serves" /
  "intends to serve" wording. M5-B is the local bridge; remote
  availability is still never probed.
- README points at `docs/README.md` and states that
  `https://mcp.hyodo.app/mcp` is not the stdio/serve path.

### Fixed

- `hyodo check --general` looked for `tsconfig.json` only at the project
  root, so a monorepo whose TypeScript lived under `apps/*/` was never
  observed and still read PASS. Nested tsconfig files are now discovered
  (capped at 20, same walk rules as file collection), `tsc --noEmit -p` runs
  per project, `tsc` is resolved from the nearest `node_modules/.bin` before
  PATH, a project whose dependencies are not installed is SKIP, and `.ts`
  files with no tsconfig are UNSUPPORTED (#199, #202).
- `hyodo init` detects BYOG tools in nested project directories instead of
  only at the root (#201).
- `hyodo safe <dir>` with the default 40-file cap already reported
  `coverage: PARTIAL` but the verdict line still began with `HYODO PASS`.
  The decision is now set explicitly (missing/error → UNOBSERVED, strict +
  high → FAIL, capped → PARTIAL, else PASS) and the detail names how many
  files were left unscanned. Exit codes are unchanged (#200).

- `hyodo/graph_view.py`'s file-tool classification (Truth/Beauty/Hyo/
  Goodness columns) matched only placeholder names (`read_file`,
  `write_file`) that no real host sends; Claude Code's actual `Read`,
  `Write`, `Edit`, `MultiEdit`, and `NotebookEdit` events fell through to
  the unclassified gutter. Matching is now an explicit, case-insensitive
  set covering the Claude Code and Cursor/demo tool-name families
  (#204 item 26).
- `hyodo/graph_view.py`'s Hyo/Goodness file-tool split treated every
  absolute path as outside the project root, so a real Claude Code
  `Read`/`Write`/`Edit` event — which always carries an absolute
  `file_path` — was misclassified as Goodness even when the path sat
  squarely inside the checkout. It now resolves paths against the real
  project root the same way `hyodo.policy.evaluate_policy` does (shared
  `hyodo.policy.path_outside_root` helper); the root is threaded through
  from `hyodo report --format graph` and additively stamped onto the
  exported graph itself, and a node with no root to check against lands
  in the unclassified gutter instead of a silent, possibly-wrong Goodness
  (#206 judge finding).

### Evidence

- Signed verified tag `v4.17.0` (`624529b0` -> `72d1e1fe`), Release
  Evidence run `34294515940` (SBOM + SHA-256 attached while draft), Publish
  run `34298944143` (PyPI OIDC, provenance present for wheel and sdist,
  install smoke on Python 3.14.7). Full receipt: `docs/releases/4.17.0.md`.

## [4.16.0] - 2026-09-07

This cycle keeps HyoDo's decisions honest about what was actually observed.
`hyodo check` derives a Benevolence signal from real onboarding evidence
instead of leaving it `UNOBSERVED`, and `hyodo score --from-check` derives
all five pillar inputs from measured `check`/`safe`/test-integrity output.
Shadow mode's "never blocks" guarantee now holds on every early exit, a
starter policy bootstraps automatically under `hyodo connect claude-code`,
`hyodo safe` reports its scan scope and coverage explicitly, the gitleaks
and trufflehog adapters gain positive controls against silent CLI drift,
and `hyodo mcp continuity` counts hook-recorded actors as hosts so a
hook-only onboarding can reach `OBSERVED`/`READY`.

### Added

- `hyodo check` now emits three onboarding/developer-experience signals via
  a new `hyodo/dx_signals.py::collect_dx_signals`: `readme_present` (a
  non-empty `README.md`), `start_hint_present` (README/CONTRIBUTING/
  `docs/ONBOARDING.md`/`docs/GETTING_STARTED.md` mentions a recognized
  start/setup command or a "Getting started"-style heading with a code
  block), and `help_text_present` (a declared CLI entry point, verified
  in-process against HyoDo's own Typer app when the checkout is HyoDo
  itself, or a README `--help`/usage mention for other projects).
  Detection is deterministic, offline, and never shells out or executes a
  project's own binary. `hyodo check` prints these as an advisory
  Benevolence `dx-signals` row (never fails the check) and includes them
  under `dx_signals` in `--json` output; `hyodo score --from-check` now
  derives Benevolence from real evidence instead of reporting it
  `UNOBSERVED` -- see `docs/SCORE_DERIVATION.md`.
- `hyodo score --from-check [--root R] [--json]`: derives the five
  HyoDo Integrity Score pillar inputs from `hyodo check` / `hyodo safe` /
  the test-integrity scan, run in-process (no subprocess), instead of
  requiring the caller to guess five floats. `hyodo/score_derive.py` adds a
  literal `PILLAR_RULE_TABLE` (rule_id -> pillar + weight) with full
  per-pillar provenance and an `OBSERVED` / `PARTIAL` / `UNOBSERVED`
  coverage state per pillar; an `UNOBSERVED` pillar reports `None` (never a
  smuggled 0 or 100) and is excluded from the Eternity geometric-mean term
  rather than defaulted. Explicit `--truth` etc. flags still work alongside
  `--from-check` and override one derived pillar, recorded as
  `override: true` in its provenance. The HyoDo Integrity Score formula
  itself is unchanged; this only proposes its inputs, and the command still
  prints "review signal, not automatic approval." See
  `docs/SCORE_DERIVATION.md` for the rule table and a calibration run
  against the HyoDo repo, an example checkout, and an empty directory.
- `hyodo connect claude-code` now bootstraps a permissive starter
  `.hyodo/policy.toml` when none exists yet (dry run prints
  `would create: .hyodo/policy.toml`; `--write` creates it and tracks its
  digest in `connect.json` the same way it tracks `.claude/settings.json`,
  so `--status` reports drift on it too). An existing policy file — HyoDo's
  own or the operator's — is never overwritten.
- `hyodo safe` (`--json` and text) now reports `scope`
  (`diff` / `status` / `file` / `directory` / `external` / `none`) and
  `coverage` (`FULL` / `PARTIAL` / `UNOBSERVED`) alongside `source`, so a
  reader no longer has to infer what was scanned from a free-text string.
  Text mode prints `Scope: <scope> · Coverage: <coverage>
  (<scanned>/<total> files)` after the `source:` line, plus a hint to pass
  a directory when the scope is `diff` or `status`; both are suppressed in
  `--quiet` and absent from `--json`'s hint (the fields themselves remain
  in `--json`). See `docs/SECURITY_SURFACE.md`.

### Fixed

- `hyodo policy check --shadow` and `hyodo event record --shadow` no longer
  exit 2 (a blocking exit under Claude Code's hook contract) when
  `.hyodo/policy.toml` is missing or invalid, the hook payload cannot be
  mapped, or the ledger append itself fails — shadow mode's documented
  guarantee ("always exits 0, nothing is blocked") now holds on every early
  exit, not only once a policy loads. Each of those paths now prints its
  diagnostic prefixed `[SHADOW, not blocking]` and, where an event exists to
  stamp, records `policy.shadow: true` / `policy.decision: "UNOBSERVED"`
  with the reason. Separately, a missing policy file under
  `--hook claude-code` (shadow or not) is now evaluated against the same
  permissive all-defaults policy `skills ingest`/`eye capture` already fall
  back to, tagged `reason: policy_missing`, and recorded — non-shadow
  behavior for a missing policy is unchanged (still UNOBSERVED, still exit
  2), but it is now a recorded decision instead of a crash before anything
  is recorded. Previously, `hyodo connect claude-code --shadow --write` on a
  repository without a policy file blocked every tool call, the opposite of
  shadow mode's purpose.
- `hyodo mcp continuity` no longer reports `status: READY` on a workspace
  with no `.hyodo` stores at all and 0/2 hosts observed. `measure_continuity`
  only appended `reasons` for corrupt/invalid stores, so "nothing exists"
  read as READY — a semantic false-green. The `hyodo.continuity/v1` receipt
  now separates `integrity_status` (READY when every present store parses,
  CORRUPT otherwise) from `coverage_status` (OBSERVED/PARTIAL/UNOBSERVED,
  based on hosts observed and whether the required stores are present and
  readable); overall `status`/exit code stay READY/0 only when both are
  satisfied, so an empty root now correctly reports `UNOBSERVED`/exit 2.
- `hyodo safe --scan gitleaks`: adapter used the removed `--format` flag
  (gitleaks 8.x exits 126); now `--report-format json --report-path -` plus
  a `version` positive control; regression test with a fake binary.
- `hyodo safe --scan trufflehog`: added the same positive control as
  gitleaks (`trufflehog --version`, accepting either stdout or stderr,
  requiring a version-looking string). A trufflehog binary that starts and
  exits with no output was previously only caught by the generic
  no-output-plus-nonzero-exit rule; a CLI-drifted binary that still exits 0
  with unrelated output would have been silently reported as clean. Failure
  now reports a high-severity `trufflehog_failed` finding and the scan is
  not attempted; regression tests with fake binaries.

### Changed

- `hyodo mcp continuity` now counts hook-recorded actors as hosts, not only
  MCP access-ledger callers. Any `.hyodo/agent-events.jsonl` event with
  `actor: "agent"` and a non-empty `actor_id` — the shape `hyodo connect
  claude-code` produces — counts as its own distinct observed host
  (`source: "hook"`, identity `hook:<actor_id>`), even though a hook-wired
  host never touches the MCP access ledger. A shadow-stamped event
  (`policy.shadow: true`) still counts: the host was observed even though
  nothing was enforced. Each caller row now carries a `source: "mcp" |
  "hook"` field, hook rows add `calls` and `shadow`
  (`true`/`false`/`"mixed"`), and the receipt's `hosts` block adds
  `by_source: {"mcp": N, "hook": M}`. `coverage_status` reaches `OBSERVED`
  once the combined host count meets `expected_hosts` and the agent-events
  store is present and readable, and either the access ledger is present
  and readable or at least one hook host was observed — a repository
  onboarded only through Claude Code hooks (no MCP client ever connected)
  can now reach `OBSERVED` instead of being stuck at `hosts observed: 0/2`
  forever. The text CLI output prints each host's source; the JSON schema
  id (`hyodo.continuity/v1`) is unchanged. The receipt also adds an
  always-present `notes` array, separate from `reasons`: `reasons` still
  drives `status` (any entry forces `UNOBSERVED`) and, as before, stops
  listing store-absence facts once coverage reaches `OBSERVED` — a
  hook-observed root must still be able to reach `READY`. `notes` never
  drops those facts: it lists `access_ledger_absent`, `pairing_absent`,
  `policy_absent`, and `agent_events_absent` whenever that store is
  genuinely absent regardless of coverage, plus `hook_only_observation`
  when every observed host came from hooks and none from the MCP access
  ledger. When coverage is not `OBSERVED` the same fact appears in both
  `reasons` and `notes` — that duplication is intended (`reasons` explains
  the non-`READY` verdict, `notes` is the durable absence inventory). Text
  output prints a `notes:` line when non-empty. See `docs/CONNECT.md` and
  `docs/M5_REMOTE_CONNECTOR_CONTRACT.md`.

## [4.15.0] - 2026-09-07

Stage 2 of the HyoDo Agent OS design on the source line: skill lens, folder
absorption, graph export bridge with actor rings and derived roles,
ephemeral visual evidence, the optional `actor_id` field, the research-node
hand-off, and the M5-C/M5-D onboarding and continuity receipts.

### Added

- `hyodo skills ingest --from-node <file>` accepts a BYOM research node's
  `hyodo.skill-retrieval/v1` hand-off (rule text + digests + an ordinal
  rank; never a vector, never a float score), gated by the same
  `skills.ingest` policy as a path/url source
  (`skill_ingest:node:<label>`), and `hyodo skills propose` gains a
  `## Retrieved` section listing node-sourced rules that passed. See
  "Research node contract" in `docs/SKILLS.md`.
- `hyodo dashboard`'s `/graph` page now renders one grid (five virtue
  columns by actor row, oldest-to-newest within each cell, amended event
  -> virtue mapping for test runners/file ops/network fetches/the mission
  prompt) instead of two disconnected lists, with an SVG overlay drawing
  `parent_event_id` and `evidence_refs` edges anchored at each tile's own
  boundary (dangling refs as short red stubs, off-grid endpoints skipped
  and counted separately), a 9x9 pixel-grid orb pulse replacing the flat
  circle, tile labels showing the tool name or event kind (full text kept
  in the tile's `title`), short lineage-id row labels, indented
  collapsible nested rows (an `orchestrator` role requires an actual
  spawned `agent` child lane), and a fixed open question under any virtue
  column with zero events. See
  `docs/superpowers/specs/2026-09-06-hyodo-core-engine-monitor-design.md`
  and `docs/GRAPH_EXPORT.md`.
- Optional `actor_id` field on `hyodo.agent-event/v1` (additive; absent or
  `null` by default): an opaque label the harness chooses (session id, seat
  name, model alias) so two agents in one run keep separate rows instead of
  collapsing into one. `hyodo event record --actor-id <label>` fills it in
  when the event JSON lacks one; `--hook claude-code` sets it from the hook
  payload's `session_id`. Carried through `hyodo report --format graph` and
  `hyodo graph export` node output, and through the local graph viewer's
  per-actor rows (`parent_row`/`depth`/`role` now detect nesting and
  orchestration across labelled agent-to-agent rows, not just
  agent-to-hyodo). HyoDo never derives identity or authorization from it.
  See `docs/CONNECT.md`, `docs/GRAPH_EXPORT.md`.
- `hyodo eye capture|verify` (Stage 2 package 2-D, "ephemeral visual
  evidence"): capture one screen through a BYOM tool
  (`.hyodo/config.toml`'s `[eye] command`), record an exact digest and a
  pure-stdlib 64-bit perceptual hash, show it with a countdown, delete it,
  and record proof of destruction as a second ledger event -- no pixels
  ever reach the ledger. `eye.capture` is an unconditional external
  variable (softened to `ALLOW` only at trust level 3), and `eye verify`
  reports a raw Hamming distance, never a percentage. See `docs/EYE.md`.
- `hyodo inspect <path>` (Stage 2 package 2-B, field-deployment absorption):
  digest every file under a directory into `.hyodo/folder-manifest.json`
  (`hyodo.folder-manifest/v1`) and chunk it into
  `.hyodo/chunks-manifest.json` (`hyodo.chunks-manifest/v1`, byte ranges and
  digests only, never chunk text), with an honest `observed/expected`
  coverage count, secret-shaped files excluded from chunking and reported by
  digest and location only, `--ignore` globs, and an optional
  `--remote-inventory` claim recorded (never fetched) from a connector like
  a Drive MCP listing. Local, read-only, never calls `evaluate_policy`, no
  network, no new dependency. See `docs/INSPECT.md`.
- `hyodo skills ingest|lens|propose` (Stage 2 package 2-A, the "skill
  lens"): ingest a project's own Markdown skill as an external variable
  (never silently `ALLOW`, `.hyodo/skills/manifest.json`), report live
  per-pillar `observed/expected` coverage with rule-level provenance, and
  propose a tailored custom skill made of the currently-passing compiled
  rules. No model, no RAG, no fetched skill bodies by default. See
  `docs/SKILLS.md`.
- `hyodo mcp config <host>` (`claude-code`, `claude-desktop`, `cursor`,
  `vscode`, `codex`): prints, or with `--write` merges key-level, the MCP
  client configuration that registers HyoDo's local stdio adapter — no
  bearer token, no secret, ever. `chatgpt` reports `UNOBSERVED` honestly
  (the remote connector is not live). See `docs/ONBOARDING.md`.
- `hyodo start` is now the first-use onboarding flow: workspace/detected
  hosts, the existing audience question, one "connect which host now?"
  question (at most three choices, one preview, one yes/no confirm), then a
  first prompt to try. Non-interactive runs print the same four steps as
  text and ask/write nothing.
- `hyodo mcp continuity` (M5-D, `hyodo.continuity/v1`): a read-only receipt
  proving that a second MCP host (the paired loopback bridge) shares one
  local truth store with the stdio adapter — no second ledger, remote
  (ChatGPT) honestly `UNOBSERVED`. `hyodo mcp contract --json` additively
  folds the same receipt in as `"continuity"`.
- `hyodo graph export [--out .hyodo/graph.json] [--yes] [--root]` (Stage 2
  package 2-C): writes the `hyodo.graph-export/v1` bridge artifact an
  external note system can turn into permanent notes — nodes/edges
  mirroring `hyodo report --format graph`, a `backlinks` reverse index,
  and six-pillar `clusters`. `hyodo report --format graph` gains the same
  `backlinks` field, additively; its exit contract is unchanged. See
  `docs/GRAPH_EXPORT.md`.
- Actor rings (Stage 2 package 2-C, core-engine-monitor spec section 5,
  step (c)): `hyodo dashboard`'s `/graph` page now nests each actor row
  with a derived `role` (`human`/`orchestrator`/`reviewer`/`worker`) and
  lets you click a row's label to open its skills/memory/routines/tools
  rings, built from the ledger and local `.hyodo/skills/manifest.json` /
  `.hyodo/connect.json` manifests only — no network. `GET
  /api/actor?key=<row key>` serves the same rings as JSON.

### Fixed

- Test integrity (1-E) no longer flags a test as `no_assertion` when it
  delegates its assertions to a same-module helper function (checked
  transitively up to three call hops); a helper defined in another module is
  still unresolved and the test stays flagged. See `docs/TEST_INTEGRITY.md`.
- `hyodo skills lens` now reports a seventh `unclassified` row/JSON key for
  compiled rules that carry no `[pillars: ...]` tag and match no keyword, so
  every compiled rule is visible in exactly one lens row. See
  `docs/SKILLS.md`.

### Evidence

- Signed tag `v4.15.0` (object `7b40d401`, commit `4cd571c0`, GitHub
  verification valid); release evidence run `34152948925` attached the
  CycloneDX SBOM and its SHA-256; publish run `34153047735` published to
  PyPI via OIDC with provenance for the wheel and the sdist. Receipt:
  `docs/releases/4.15.0.md`.

## [4.14.0] - 2026-09-07

Phase 1 closeout: test integrity, `hyodo connect`, the local
evidence-graph viewer, audience profiles, and the M5-B local bridge
complete Phase 1 packages 1-A through 1-E.

### Fixed

- Surface trust level 2+ ledger obligations and recording outcomes in CLI receipts;
  show ASK and UNOBSERVED event decisions in yellow.

### Added

- Audience profiles (`--audience vibe|engineer|professional`, `HYODO_AUDIENCE`,
  or `[audience]` in `.hyodo/config.toml`) on `check`, `safe`, `policy check`,
  and `event record --policy`: presentation wording only — decisions, exit
  codes, `rule_id`s, evidence references, and `--json` payload content stay
  byte-identical across profiles (a `--json` payload may add one key,
  `"audience"`). See `docs/AUDIENCE.md`.
- `hyodo start` now asks one interactive question ("Who is reading these
  results?") to write `.hyodo/config.toml`'s audience profile; non-interactive
  runs ask nothing and write nothing.
- Test integrity (Phase 1-E): `hyodo check` now runs a native, model-free AST
  scan of the project's own tests (`hyodo/test_integrity.py`, reusing
  `hyodo/safe/anti_gaming.py`'s HYO-SAFE-010/011/012 rule ids) alongside its
  four existing gates, reporting how many tests assert nothing observable
  (`check --json`'s `test_integrity` object). `check --strict-tests` fails the
  Truth gate when pyright passes but vacuous tests are found. See
  `docs/TEST_INTEGRITY.md`.
- Widened credential-shaped URL detection (`hyodo/events.py`): `/.aws/`,
  `/.ssh/`, `/.netrc`, `/.kube/`, `credentials`, `id_rsa`, `.pem`, and
  `/etc/shadow` path markers; `password=`, `access_token=`, `apikey=`,
  `auth=`, and `sig=` query markers. See `docs/POLICY_TRUST.md`.
- Local evidence-graph viewer: `hyodo dashboard` now serves `GET /graph`
  (server-rendered five-column virtue layout plus the core-engine-pulse orb)
  and `GET /api/graph` (live `hyodo.evidence-graph/v1` JSON, mirroring
  `hyodo report --format graph`'s corrupt/unreadable handling). Rollout step
  (b) of the core engine monitor design shipped server-rendered; sharing the
  design's TypeScript renderer with the public site prototype is pending.
- `hyodo connect` (Phase 1-D): dry-run-by-default harness wiring for Claude
  Code hooks (`.claude/settings.json`), `pre-commit`, and GitHub Actions,
  plus `--shadow` mode (`policy check`/`event record` gain a `--shadow` flag
  and a `--hook claude-code` payload adapter) that records the real decision
  with `policy.shadow: true` while always exiting 0; `--status` reports
  drift against `.hyodo/connect.json`. `cursor`/`codex` report UNOBSERVED —
  their hook contracts are not verified against a live install.
- M5-B local bridge: an untracked `.hyodo/pairing.json` pairing lifecycle
  (`hyodo mcp pair` / `unpair` / `revoke` / `pairing show`), a `--paired`
  option on `hyodo mcp serve` that verifies the caller's bearer token against
  that pairing on every request (a revoke takes effect immediately, never a
  static token comparison), and a `bridge` object in
  `hyodo mcp contract --json` reporting the measured local pairing state —
  remote `availability` stays `UNOBSERVED` (#163).
- Measured summary verdicts and deterministic `--explain` / `--quiet`
  presentation for check, safe, and policy check.
- `hyodo check --json` receipts and verdict fields in safe and policy JSON.
- M5-A machine-readable remote connector contract via `hyodo mcp contract --json`, with explicit CONTRACT_ONLY/UNOBSERVED availability, OAuth discovery requirements, workspace pairing lifecycle, and local-execution boundaries (#163).
- Graph edges and `hyodo report --format graph` (#160).
- Anti-gaming AST visitor, not yet wired into a CLI command (#161).
- Digest-only `tool.urls`, `gate:` evidence refs, `require_mission_prompt`,
  and `unknown_edge_target` rejection reasons in the 1-B completion PR.

### Changed

- `tool.urls` no longer stores a plain-text path by default.

- Document trust ladder, grants, and ASK exit code 3 in CLI help.

## [4.13.0] - 2026-09-06

Policy ASK, score identity, and release-surface hygiene preparation.

### Added

- Policy evaluation now reports measured `ASK` decisions for unlisted web
  domains, outside-root paths, and configured discretionary tools. Operators can
  cap and explicitly grant trust with `hyodo policy trust grant|show`.
- Trust grants are stored in the untracked `.hyodo/policy-trust.json` file.
- OpenSSF Scorecard, MCP Registry, Claude Code marketplace, and funding
  distribution surfaces.

### Changed

- Version preparation now validates and updates all seven version-bearing
  sources together: VERSION, package metadata, Dockerfile, and distribution
  manifests.
- The release preparation and version-setting scripts share one update path.
- The public score label is **HyoDo Integrity Score**, using the
  **Six-Virtue Model** and **Trinity Gates** subset, with **HYOGOOK V5**
  retained as formula lineage.
- The GitHub required score check context is now **HyoDo Integrity Score**;
  the formula lineage remains visible in its workflow output.

### Fixed

- `event record --policy` now returns exit `3` for `ASK` and exit `2` for
  policy `UNOBSERVED`, instead of treating every non-DENY decision as success.
- Release preparation now rejects divergence in any extended version source,
  not only VERSION, pyproject.toml, and `hyodo/__init__.py`.
- `hyodo safe` now discloses directory-scan coverage and the interactive
  installer uses the current `--hyo` flag.

### Evidence

- Policy ASK implementation merged through PR #149.
- Public score identity merged through PR #151.
- Public GitHub score check context merged through PR #152.
- Post-merge CI and install smoke passed on the main merge commit.
- This is cycle preparation only; no tag, GitHub Release, or PyPI publication
  is performed by this change.

## [4.12.0] - 2026-09-05

Release-trust and external-consumption seal after the 4.11.0 MCP access-ledger
release.

### Added

- CI-only Hypothesis reproducibility profile that keeps local Hypothesis
  exploration and local example databases intact.
- Status-aware mutmut 3.7.0 mutation receipt parser and sealed full-core
  mutation census.
- Cosmic Ray scoring mutation automation with advisory PR feedback and
  scheduled/manual full-core execution.
- Pre-commit discoverability hooks for `hyodo check` and `hyodo safe --strict`.
- Same-ref composite GitHub Action for external consumers.
- SARIF 2.1.0 report output for measured HyoDo findings.
- Consumer smoke tests for pre-commit and the composite action.
- Verified annotated release-tag gate before PyPI publication.
- Immutable-release-safe exact-tag SBOM evidence workflow.

### Changed

- PyPI publication no longer starts from tag push alone. The primary publish
  trigger is now `release: published` after durable Release evidence is present.
- PyPI publication now requires a published GitHub Release with durable
  `sbom.cyclonedx.json` and `sbom.cyclonedx.json.sha256` assets.
- The PyPI build independently downloads and verifies the release SBOM checksum
  before building distributions.
- Mutation workflow PR triggers are narrowed to scoring-relevant surfaces so
  release/docs-only PRs do not pay the expensive advisory mutation run.

### Fixed

- Hypothesis CI reproducibility no longer disables local exploratory behavior.
- Mutation scoring no longer collapses timeout, skipped, not-checked, no-test,
  interrupted, segfault, type-check, and suspicious outcomes into a fake
  denominator.
- Release evidence publication avoids destructive `--clobber` behavior.
- Published releases missing durable evidence fail closed instead of being
  mutated after publication.

### Evidence

- mutmut 3.7.0 full-core census: 1,847 generated / 163 killed / 155 survived /
  1,529 no selected tests; tested kill rate 51.26%; all-generated kill rate
  8.83%.
- Cosmic Ray scoring-core advisory evidence: 345 total / 150 killed /
  195 survived; kill rate 43.48%; fresh automation artifact `9979111436`.

## [4.11.0] - 2026-09-03

Feature release: MCP access ledger and agent-rules opt-in (Issue #95 M4 complete).

### Added

- `hyodo mcp access-log` — audit trail of MCP tool invocations. Every tool call
  is recorded to `.hyodo/mcp-access.jsonl` (append-only, best-effort, never
  blocks the call). Supports `--root`, `--limit`, and `--json`. Fail-closed on
  missing `mcp` extra (exit 2, install hint).
- `hyodo mcp rules list` — show active agent rules from
  `.hyodo/agent-rules.toml` (or built-in defaults when absent). Supports
  `--root` and `--json`.
- `hyodo mcp rules init` — write default agent rules to
  `.hyodo/agent-rules.toml` (idempotent, preserves an existing file).
- `hyodo_agent_rules` MCP tool — returns current agent rules over the MCP
  protocol.

## [4.10.0] - 2026-09-03

Feature release: new `hyodo mcp doctor` diagnostic command.

### Added

- `hyodo mcp doctor` — read-only local MCP setup diagnostic. Reports SDK
  availability and major version, workspace root validity, port availability
  (and dashboard-reserved 8768), and Tailscale connectivity. Supports `--json`
  for machine-readable output. Always exits 0; diagnoses, never blocks.
  Fail-closed on missing `mcp` extra (exit 2, install hint).

## [4.9.0] - 2026-09-03

Compatibility release: the optional MCP adapter now runs on both MCP Python
SDK majors, and release tooling stops failing on valid distributions.

### Fixed

- The MCP adapter now runs on both MCP Python SDK majors. The SDK's v2.0.0
  removed `mcp.server.fastmcp` (renamed `FastMCP` to `MCPServer` in
  `mcp.server.mcpserver`) and moved host/port/`json_response`/
  `streamable_http_path` from the constructor into `streamable_http_app()`,
  which made the dependabot range-widening PR fail CI for a month. A new
  `hyodo._mcp_compat` resolves the installed major once per process; the CLI's
  "MCP support is not installed" probe works on both (and still fails closed
  with exit 2 on a core install without the extra); CI now exercises the v1
  line on a pinned job so widening the extra to `mcp>=1.27,<3` cannot silently
  drop it.
- `scripts/verify-public.sh` and the smoke/publish workflows now upgrade
  `twine` to `>=7` before `twine check`. twine 6.x cannot parse the
  Metadata-Version 2.5 sdists current hatchling emits and failed the local
  full verify on a valid distribution.

- Dashboard evidence now names why a safety risk score is absent. `risk_score`
  is still omitted when there is nothing to scan (an empty change set must not
  read as "score 0, therefore safe"), but a single `null` could not tell
  "the scan never ran" apart from "the scan ran and found nothing to measure".
  A consumer read it the wrong way and rendered a scan that had actually run as
  unobserved. `safety.risk_score_state` now carries `measured` or
  `no_scan_target` alongside it. Additive field — existing consumers are
  unaffected, and `safety.source` remains the reliable "did a scan run" signal.

### Changed

- The "Public language: English only" rule in `CLAUDE.md` is now enforced by a
  test instead of being a line nobody checked. Tracked `.py` and `.md` files may
  contain Korean only as the six trilingual virtue labels; everything else is
  English. Accumulated Korean comments and docstrings were translated, and a
  handoff doc that told agents the opposite was corrected.
  Commit messages and PR title/body are covered by a `public-language` CI job,
  since a test cannot read them. Attribution states the model in
  `Co-Authored-By` rather than a Korean authorship line.

## [4.8.2] - 2026-07-22

Security and observability release. An external review found fifteen ways the
tool could be told what to conclude, or could report something it never looked
at as clean. Every finding was reproduced before and after the fix.

### Security

- **Policy decisions are measured, not accepted.** A caller could put
  `{"policy": {"decision": "ALLOW"}}` in its own event and have it recorded and
  tallied. Validation now always produces an unevaluated policy block; only
  HyoDo's own evaluation stamps `evaluated_by`. The caller's assertion is kept
  under `policy.claimed` for audit rather than deleted.
- **`max_steps` counts the ledger, not the caller.** The budget was checked
  against the self-reported `step_index`, so an agent resending `step_index: 0`
  never exhausted it. An unreadable ledger is `UNOBSERVED`, never `ALLOW`.
- **Digests are recomputed from the body.** A body could arrive paired with an
  unrelated digest; digest-only mode then dropped the body and kept the lie.
- **`event_id` reuse is refused.** Same id with identical content is idempotent;
  same id with different content is a conflict.
- **Shipped `blocked_path_globs` examples now match.** `**/.env` never matched a
  repository-root `.env`, so all four patterns in the FDE example policy were
  inert.
- **Workflow input is bound through `env:`.** `inputs.tag` was interpolated into
  the release script before shell execution, ahead of its own validation.
- **A crashed secret scanner is not clean.** `gitleaks`/`trufflehog` return codes
  were ignored, so a dead scanner produced an `info`-level "no secrets found"
  that `--strict` let through.
- **Raw-body storage is operator consent.** MCP clients could set
  `full_body=True` themselves; it now requires `hyodo mcp stdio
  --allow-full-body`, and a denied request is reported, not silently downgraded.
- **BYOG command sets are fingerprinted.** A `.hyodo/gates.toml` that changes its
  commands after first use is `SKIP` (never `PASS`) non-interactively, or shown
  for approval interactively. `HYODO_GATES_TRUST_ALL=1` pre-approves for CI.

### Fixed

- **`hyodo safe` reads new files, not just their names.** Without a path argument
  the fallback corpus scanned `git status` output as text — and `git diff HEAD`
  is empty exactly when the only changes are untracked files. Untracked
  directories are expanded too.
- **An unreadable ledger no longer reports as zero events.** `read_agent_events`
  returns `None` for unreadable, and the report prints `UNOBSERVED`.
- **`hyodo eval` runs in `--root`** and records provenance (working directory,
  git HEAD, dirty flag). `git_dirty` is `None` when git could not be consulted —
  never a false "clean".
- **Unresolved `$ref` exits 2 instead of raising.** Reference resolution fails
  inside `iter_errors`, which was outside the error guard, so `--json` consumers
  received a traceback.
- **`hyodo_safe` accepts `max_files`** so an MCP client can scan past the
  directory cap.
- **Out-of-range pillar scores fail.** `-t 9` (a typo for `-t 0.9`) was clamped
  to a perfect `1.0` while the table displayed `9`.

### Changed

- `referencing` is now a declared dependency: `hyodo.schema` imports it directly.
- `CONTRIBUTING.md` describes the review process that actually runs. A security
  tool should not overstate its own governance.

## [4.8.1] - 2026-07-21

### Added

- **Auditable local scan exceptions** — optional
  `.hyodo/scan-exceptions.toml` keeps private legal or financial working
  material outside a product-code syntax boundary with a required reason.
  Safety exceptions require both an exact workspace-relative path and one
  exact finding rule; malformed policies fail closed with exit code 2.

## [4.8.0] - 2026-07-21

### Added

- **Optional local MCP connector** — `hyodo[mcp]` exposes the existing CLI
  operations (`context`, `safe`, `check`, event, and policy) to local LLM
  clients over stdio. Loopback serving is opt-in; Tailscale binding requires a
  token and never listens on public interfaces.
- **FDE evidence gates (Phases 2–4)** — `hyodo schema check` validates
  versioned JSON payloads, `hyodo eval` deterministically scores local golden
  JSONL fixtures, and `hyodo report` produces local Markdown or HTML evidence
  reports with a reproducible content hash.

### Security

- Remote MCP transports fail closed without a token. Public binding, wallet,
  Redis, Vercel execution, and runtime-interceptor claims remain out of scope.

### Notes

- M4 polish (`mcp doctor`, access ledger, and agent-rule opt-in) is deferred.
- Tailscale bind and token rejection are tested; a second-device MCP tool call
  has not been measured and is not claimed as completed.

## [4.4.0] - 2026-07-21

### Changed

- **README positioning** — lead with FDE / AI agent guardrail value
  (audit evidence, policy DENY, BYOG, fail-closed), not pre-commit
  replacement. Engineering labels first; pillar branding dual-mapped.
  Claim boundary: interceptor/PDF export not shipped.
- Package description updated to match FDE/agent-guardrail positioning.

### Added

- **FDE Evidence Spine (Phase 1 MVP)** — opt-in agent event ledger and local
  policy gate (not a runtime interceptor; callers must enforce DENY):
  - schema `hyodo.agent-event/v1` in `hyodo/events.py`
  - append-only ledger `.hyodo/agent-events.jsonl` (separate from gate
    `history.jsonl`)
  - digest-only default; `--full-body` opt-in for raw `io.*_text`
  - policy schema `hyodo.policy/v1` (`.hyodo/policy.toml`) with
    `allowed_tools`, `max_steps`, `blocked_path_globs`
  - CLI: `hyodo event validate|record`, `hyodo policy check`
  - exit contracts: validate/record `0|1|2`; policy `ALLOW=0` / `DENY=1` /
    unobserved=`2` (never silent ALLOW)
  - tests: `tests/test_agent_events.py`
  - examples: `examples/fde-evidence-spine/`

## [4.3.0] - 2026-07-21

### Added

- **BYOG shell idioms** (#89, found by the first real-world BYOG dogfood):
  `KEY=VALUE` env prefixes in a gate command are split out and passed to the
  subprocess environment (so `command[0]` is the real binary — no more false
  SKIP "not installed"), and wildcard arguments are glob-expanded before
  execution. Expansion is sandboxed to the project root: absolute patterns and
  `../` escapes are never expanded, and zero matches keep the literal argument
  (POSIX nullglob-off behavior). `shell=False` remains the only execution mode.
- **Gate-set fingerprint in history receipts** (#87): every receipt now carries
  `gate_set_fingerprint` (SHA-256/12 of the JSON-encoded sorted gate-name set —
  collision-proof against delimiter tricks), and `consecutive_all_pass_runs`
  resets at gate-set boundaries so shrinking the gate set can no longer
  silently extend a streak. Legacy receipts are compared via fingerprints
  derived from their recorded gate names; the ledger stays append-only.
  `RECEIPT_SCHEMA_VERSION` is now 2.

### Fixed

- `hyodo check` against a checkout whose canonical gates use env-prefix or
  glob shell idioms (e.g. `KINGDOM_TEST_SCOPE=unit bash scripts/run-tests.sh`,
  `shellcheck scripts/*.sh`) now actually executes those gates instead of
  reporting a misleading SKIP/FAIL.

## [4.2.0] - 2026-07-21

### Added

- **`hyodo init [PATH]`** — detects a project's existing quality tools
  (`detect_project_gates`) and writes `.hyodo/gates.toml` (Bring-Your-Own-Gates,
  schema `hyodo.gates/v1`), printing a trilingual pillar/command/source table
  for every absorbed gate. Refuses to overwrite an existing config unless
  `--force` is passed. An empty detection writes an honest starter template
  (commented-out examples) instead of guessing.
- **`hyodo check` resolves `.hyodo/gates.toml` first**: when present, `check`
  runs the absorbed user gates instead of the HyoDo-checkout-only preset
  (`--general` remains an explicit, unchanged override). A malformed
  `gates.toml` exits `2` with the parse/schema error instead of silently
  skipping the user's gates. The checkout-only guidance now points to
  `hyodo init` when neither a user config nor a HyoDo checkout is found.
- **`hyodo dashboard` measures `.hyodo/gates.toml` gates when present** —
  `evidence.gates` is built from the user's own gate names instead of the
  fixed `typecheck`/`lint_format`/`tests`/`sbom` keys; falls back to the
  built-in checkout gates otherwise. Benevolence/Hyo/Eternity stay native
  collectors, unaffected by Bring-Your-Own-Gates.
- Base dependency `tomli>=1.2.0; python_version < "3.11"` — `hyodo.gates`
  needs a TOML parser on Python 3.10 checkouts (stdlib `tomllib` is 3.11+),
  and `hyodo.cli.main` now imports `hyodo.gates` unconditionally at startup.

## [4.1.0] - 2026-07-21

### Added

- **`hyodo safe --scan gitleaks|trufflehog|all`** — external secret scanner
  integration. gitleaks runs offline regex detection; trufflehog live-verifies
  candidates (documented: candidate secrets leave the machine) and unverified
  hits report as medium severity. `--scan all` merges both; a scanner that
  fails to run is surfaced as a medium `*_unavailable` finding — never
  silently dropped. If neither runs, the scan exits `2`.
- **`hyodo safe --max-files N`** — configurable directory scan cap
  (default 40, `0` = unlimited).
- **`hyodo score --partial`** — allows missing pillars (defaulted to 0.5).
  The score band (STRONG/CAUTION/BLOCK) stays score-derived; partial input
  adds a separate `SIGNAL_CONFIDENCE_WEAK` marker instead of overwriting the
  band label.
- **`hyodo check --general`** — bounded language-agnostic syntax gates with
  auto-detection (Python `py_compile`, TS `tsc --noEmit`, JS `node --check`,
  Go `go vet`, Rust `cargo check`, Shell `bash -n`; up to 50 files per
  language, vendor directories pruned). Output states the sampling limit.
- **External scan display row** — `summarize_checks` now renders an
  "External scan" row when external findings exist, so scanner hits are
  visible in the table instead of only inflating the risk score.

### Fixed

- **Post-publish verify** (`scripts/release/verify-pypi-release.py`): provenance
  is polled with its own retry budget (version JSON + PEP 740 integrity API),
  instead of a single-shot check right after the version appears. Prevents the
  false red seen on 4.0.1 when attestation CDN lagged the package JSON.
  Publish workflow uses `--provenance-retries 30` (~5 min). Install smoke
  refreshes the wheel URL each attempt (index → wheel-url fallback retained).

## [4.0.1] - 2026-07-20

### Fixed

- **`hyodo score` no longer defaults missing pillars to 1.0.** All five
  pillars must be provided explicitly; partial input exits `2` instead of
  inventing a false `REVIEW_SIGNAL_STRONG`.
- **Legacy flag collisions are errors.** Combining `--hyo` with `--eternity`,
  or `--benevolence` with `--serenity`, exits `2` with a clear message
  (previously the legacy flag silently overrode the primary value when it
  was not exactly `1.0`).
- **`is_strong_review_signal`** rejects non-numeric `risk_score` /
  `trinity_score` (e.g. level strings like `"low"`) with `TypeError`.
- **`hyodo safe` findings** include optional `path` and `line` for file and
  per-file directory scans (JSON + text). Git-diff default corpus still has
  no path attribution.
- Empty **Production impact** row is always ✅ (no non-strict-only ⚠️ that
  looked like a finding without a finding).

### Changed

- CLI score title and onboarding: **HYOGOOK F-score (philosophy V6)** — formula
  lineage V5 remains the F math; philosophy version is V6.
- Removed dead Dependabot `/afo_core` ecosystem block (tree removed from the
  public repo on 2026-07-19).
- Dockerfile: drop placeholder maintainer email; version label `4.0.1`.

### Docs

- Quick Start pin and demo checklists updated to `4.0.1`.
- Onboarding example requires all five pillars.

## [4.0.0] - 2026-07-20

### Removed

- **Breaking:** the `loyalty=` keyword alias on `calculate_hygook_v5_score`
  and the `--loyalty` CLI flag (deprecated in 3.3.0). Use `hyo=` / `--hyo`
  (the `-c` short flag now feeds `--hyo`). Positional callers are unaffected.
- **Breaking:** `should_auto_approve()` (deprecated since 3.2.x with removal
  announced for 4.0.0). Use `is_strong_review_signal()`.

### Changed

- CI and verification scripts exercise `--hyo` directly; the legacy
  `calculate_trinity_score()` path (including its `loyalty` parameter and
  `TRINITY_WEIGHTS` keys) stays frozen for historical reproducibility.

### Note

- The 3.3.0 deprecation window was intentionally short (same-day releases);
  3.x remains on PyPI for callers that still pass `loyalty=`.

## [3.3.0] - 2026-07-20

### Added

- `hyo` is the canonical fourth pillar of the HYOGOOK score (philosophy V6):
  `calculate_hygook_v5_score(..., hyo=...)` and `hyodo score --hyo`. Positional
  callers are unaffected.
- `hyodo.__philosophy_version__` (`"V6"`) exposes the philosophy lineage
  separately from the package semver.
- `tests/test_hyo_restoration.py`: deprecation contract, signature/doc pillar
  parity, and the F-score floor (6.0) sealed as regression tests.

### Deprecated

- `loyalty=` keyword on `calculate_hygook_v5_score` and the `--loyalty` CLI
  flag: both emit `DeprecationWarning` and map to `hyo`. Passing both raises
  `TypeError`. Scheduled for removal in 4.0.0.

### Changed

- `PHILOSOPHY.md`, `README.md`, and demo docs now name the pillar Hyo —
  a reciprocal and voluntary relational discipline superseding the earlier
  one-sided Loyalty. The legacy `calculate_trinity_score()` path is frozen so
  historical scores remain reproducible.

## [3.2.1] - 2026-07-20

### Fixed

- `hyodo check` and the public verification script now pass the interpreter
  running HyoDo to Pyright. This prevents false missing-import failures when a
  virtual environment is active but a different system Python appears first on
  `PATH`.

## [3.2.0] - 2026-07-19

### Added

- `hyodo safe --json` emits a single machine-readable JSON document (findings,
  risk score, level, and a self-reported exit code) so external CI can consume
  `safe` results programmatically; exit codes are identical to text mode.
- `docs/SAFE_RULES.md` documenting every `safe` rule family (secrets, dangerous
  commands, production impact), the scoring model, and known limits and
  false-positive shapes.

### Changed

- Simplified the README, contribution guide, repository agent guidance, and
  roadmap around the supported public CLI.
- Consolidated onboarding into `QUICK_START.md`.
- Made public entry-document lint a release blocker and reduced the extended
  `afo_core` advisory lint to one non-blocking, visible snapshot.
- `hyodo check` now reports how many gates actually executed (`N/M gates ran`)
  in the pass and fail banners, so exit-code consumers can tell a full run from
  a partial one.
- README reframed around two tracks: `safe` (runs on any repository) versus
  `check` (validates a HyoDo checkout only).

### Removed

- Redundant `LICENSE.md`; `LICENSE` remains the single MIT license source.
- Redundant `QUICK_START_SIMPLE.md`.
- Stale tracked demo receipt; `scripts/demo-dry-run.sh` now produces local
  evidence that must be regenerated before use.

### Fixed

- `hyodo check` SBOM/Eternity gate no longer swallows HyoDo's own invocation
  bugs as an environment SKIP: a genuine OS/environment failure still SKIPs, but
  an unexpected exception now FAILs — closing an anti-ghost-gate gap.

## [3.1.8] - 2026-07-16

### Added

- **PyPI Trusted Publishing workflow** (`.github/workflows/publish.yml`): OIDC-only
  publish on annotated tags `vX.Y.Z`, GitHub Environment `pypi`, build +
  `pypa/gh-action-pypi-publish`, then post-publish provenance + install smoke.
- `scripts/release/verify-pypi-release.py` — public API wait, provenance check,
  cold `pip install` smoke.
- `docs/PYPI_TRUSTED_PUBLISHING.md` — one-time PyPI publisher fields and release
  flow SSOT.

### Changed

- Release checklist: PyPI path is Trusted Publishing (not long-lived API token).
- Version SSOT aligned to **3.1.8**.

### Notes

- Requires one-time PyPI Trusted Publisher registration (owner account) and
  GitHub Environment `pypi` before the first OIDC publish succeeds.
- Manual `twine upload` with API token is no longer the documented release path.

## [3.1.7] - 2026-07-16

### Fixed

- **Ruff gate runs format**: `hyodo check` Gate 2 now executes both `ruff check`
  and `ruff format --check` (with `--fix`, format write). Format-only failures
  no longer false-green.
- **`hyodo safe` scan read failure**: unreadable paths report `error:read:` and
  exit **2** (same class as missing path). OSError is no longer swallowed into
  empty corpus + exit 0.
- **Path-length-stable CLI test**: checkout path assertion tolerates Rich
  line-wrapping of long absolute paths.

### Changed

- Public regression tests cover format-fail gate and scan-error exit 2.
- Coverage floor raised from `fail_under = 0` to `fail_under = 50` for the public
  `hyodo` package.
- Version SSOT and install pins aligned to **3.1.7**.

### Notes

- Follow-up Truth Patch after 3.1.6 cross-audit (P1 only). No language-agnostic
  expansion, Trusted Publishing, or `afo_core` split in this release.

## [3.1.6] - 2026-07-16

### Fixed

- **Truth contract for `hyodo check`**: no longer reports `All gates passed` when
  zero gates ran. Unsupported trees exit 2 with `No project gates were executed`
  / `This is not a validation pass`. PASS / FAIL / SKIP / UNSUPPORTED are
  separated (SKIP is not painted as PASS).
- **`hyodo check PATH`**: gates resolve and run against the given path's HyoDo
  checkout root instead of re-probing only `Path.cwd()`.
- **`hyodo safe --strict`**: exits 1 when any high-severity finding is present
  (CI-usable). Default mode remains early-warning exit 0. Missing path exits 2.
- **Legacy `calculate_trinity_score`**: weight sum is normalized so all-ones
  inputs yield 100 (was 95 because weights summed to 0.95).
- **CI false-green**: public `tests/` pytest is a release blocker
  (`continue-on-error` removed). Markdown lint is explicitly advisory.
  Smoke expects empty-directory `hyodo check` exit 2 and `safe --strict`
  high-risk fixture exit 1.

### Changed

- Score CLI/README: review-emphasis percentages are labeled as not used in the
  F formula (`F = sum(1–10 pillars) + geometric mean`).
- `should_auto_approve()` is a deprecation warning wrapper around
  `is_strong_review_signal()` (removal planned for 4.0.0).
- Documented scan limits: directory cap 40 files; default corpus is git
  diff/status when no path is given.

### Notes

- Shipped as **3.1.6** because PyPI already had **3.1.5** when this patch landed.
- GitHub tag `v3.1.6` + PyPI `hyodo==3.1.6` published after merge (measure live if citing).
- No language-agnostic expansion, SARIF, or TruffleHog in this release.

## [3.1.5] - 2026-07-16

### Changed

- Refreshed the demo receipt with explicit pre-commit provenance and current
  public CLI output.
- Made installer headers read `VERSION` when available instead of carrying a
  stale patch number.
- Reconciled release/demo documentation with the live zero-open Dependabot
  alert readback while retaining the historical cleanup context.

## [3.1.4] - 2026-07-16

### Added

- `[tool.pyright] pythonVersion = "3.10"` in `pyproject.toml` so Pyright matches
  `requires-python >=3.10` (avoids PEP 604 false-red when tools default to 3.9).

### Changed

- Score / docs wording: "strong review signal" only — never "proceed immediately"
  or bare "candidate for approval" without human-gate language.
- `QUICK_START.md` rewritten as CLI-first pointer to `QUICK_START_SIMPLE.md`.
- `hyodo safe` action strings: low/caution use human-gate language only.
- `LICENSE.md` points at canonical `LICENSE` (same MIT).
- `PHILOSOPHY.md` rewritten as short HYOGOOK V5 public note.
- Version SSOT and public badges/demo receipts aligned to `3.1.4`.

### Removed

- Empty English-SSOT stub docs (`docs/ARCHITECTURE.md`, JS/TS stub, security-scanning stub).
- Stale tracked `artifacts/sbom` and `memory/` placeholder notes.

## [3.1.3] - 2026-07-16

### Fixed

- `hyodo check` package mode (wheel-only / empty cwd): skip type/lint when no repo checkout,
  so smoke `hyodo check` after `pip install dist/*.whl` exits 0 without dev extras.
- Missing pyright/ruff/pytest soft-skip in package mode; still hard-fail inside a repo.

## [3.1.2] - 2026-07-16

### Fixed

- `hyodo check` runs pyright/ruff/pytest via `sys.executable -m ...` so PATH
  homebrew tools cannot break the Goodness gate with a foreign interpreter.
- `hyodo check` now exits non-zero when any gate fails (demo-safe, CI-safe).

### Added

- `scripts/demo-dry-run.sh` and refreshed demo docs for the v3.1.x public path.
- Unit coverage for CLI tool invocation helpers.

## [3.1.1] - 2026-07-16

### Added

- `scripts/verify-public.sh` — local public package gate (lint, typecheck, tests, build, sdist guard, CLI).
- `scripts/release/check_version_sync.py` and `set_version.py` — VERSION / pyproject / `__init__` SSOT.
- `docs/DEMO_READY_CHECKLIST.md` for post-release demo preflight.
- Model-agnostic provider proof map (`docs/PROVIDER_PROOF.md`).
- Security surface boundary doc (`docs/SECURITY_SURFACE.md`).
- External claim audit with measured evidence (`docs/EXTERNAL_CLAIM_AUDIT.md`).
- Real early-warning safety scanner (`hyodo/safety.py`) used by `hyodo safe`.
- Unit tests for safety helpers (`tests/test_safety.py`).
- Dependabot config for public surface and grouped `afo_core` updates.
- Public API `is_strong_review_signal` (review signal only; not auto-approval).

### Changed

- Public product language is **English-only**. Locale trees (`i18n/ko|zh|ja`) removed.
- Public docs and CLI lead with model-agnostic CLI/CI; Claude Code is optional.
- Primary product framing no longer leads with "cost-aware savings".
- Badge/copy use **tiered routing (intent only)** and state no public savings benchmark.
- Removed public auto-approval language from CLI score/check outputs.
- Hatch **sdist** limited to public package surface (does not ship `afo_core`).
- Pytest/coverage default to public `hyodo` package only.
- afo_core security floors and lock SSOT (poetry.lock only; no requirements double-count).
- afo_core Python range tightened to `>=3.10,<3.14` for litellm compatibility.
- Install scripts rewritten in English; minimal install does not require Docker/Redis/Postgres.
- CI regression guard bans auto-approve phrasing on public surfaces.
- Smoke workflow: dynamic VERSION sync, sdist afo_core guard.
- Documented no-patch Dependabot dismiss policy for diskcache/torch residual.

### Removed

- Japanese, Chinese, and Korean localization trees under `i18n/`.
- Language switcher links from root docs.
- Optional `chromadb` / chroma vector store from afo_core (Qdrant SSOT).
- Optional `mem0ai`, `crewai`, `moviepy` from afo_core dependency solves.
- Repo clutter: stub improvement/migration notes, transplant verifier, kingdom-only
  memory hooks, broken ticket045/validator scripts that pointed at missing `packages/afo-core`.

## [3.1.0] - 2026-05-08

### Added

- Interactive installer and simple quick start path.
- Minimal Docker compose profile for optional extended services.
- HYOGOOK V5 public documentation for optional scoring.

### Changed

- Version alignment to `3.1.0` across package metadata and badges.
