# Bounded check inputs and history persistence

## Git-backed BYOG input identity

For BYOG `hyodo check` targets with an observed Git commit and valid
measurement provenance, HyoDo compares
bounded pre/post content digests in addition to the existing commit/dirty
comparison. This detects changes between two already-dirty input states.

The additive `input_snapshot` JSON object names its scope, observation state,
and before/after digests. It includes Git-tracked and unignored files plus
`.hyodo/gates.toml`, even when that configuration is ignored. Generated
`.hyodo/history.jsonl` is excluded. File names, content, executable bits, and
symlink destinations participate in the digest; external symlink targets do
not. The current bounds are 20,000 files and 128 MiB of content per snapshot.

Untracked CPython bytecode caches -- `.pyc` files directly inside a
`__pycache__/` directory -- are excluded from this digest and from the
commit/status/content comparison (scope `.../v2`). A first `pytest` run in a
checkout without a `.gitignore` writes them, and they previously made the
first approved run `UNOBSERVED` on their own (issue #687). CPython reads such a file only for a
module whose source sits beside the cache directory, and that source is still
compared. Tracked caches, a sourceless `.pyc` anywhere else, and any other
file inside `__pycache__/` remain input. Known limit: a gate that rewrites an
untracked cache file mid-run is not detected. Other tool output that is not
ignored (for example `.coverage`) is still a change; the verdict names the
changed paths (JSON `target_changes`) so it can be added to `.gitignore`.

A changed snapshot withholds JSON gate rows and changes a successful check to
`UNOBSERVED`, with process exit code 2. An unreadable or over-budget snapshot
also withholds rows and changes a successful check to `UNOBSERVED`/exit 2.
A real gate failure remains a failure rather than being hidden by a snapshot
problem. Existing terminal gate details remain observations of commands that
ran; the final verdict and exit code describe whether they can be attributed.

This is not an atomic filesystem snapshot. It cannot establish that an input
was never changed and restored between observations. It does not cover ignored
dependencies, runtime state, remote services, or inputs outside the target.
Non-Git BYOG checks retain their existing contract and do not emit
`input_snapshot`. Built-in and sampled checks do not gain this BYOG-specific
content-identity guarantee.

## History append observation

Dashboard evidence adds `history_receipt.persistence`:

- `OBSERVED`: this collection's history row was written and read back from
  the regular ledger under the checkout pinned before measurement, without
  following ledger path links. Readback verifies the exact JSON bytes at a
  line boundary and the terminating LF. The sibling `entry_digest` is the
  `sha256:` digest of those UTF-8 JSON bytes, excluding the line ending.
- `UNOBSERVED`: the append could not be confirmed, including on platforms
  without descriptor-relative no-follow I/O. The existing warning is emitted.

This records append success separately from the actual gate results. A failed
append does not rewrite a passing command into a failed command. Nor may a
passing gate be used as proof that its receipt was stored. Append success is
not a guarantee of disk durability, independent attestation, host consumption,
or execution authority. Historical rows and the pinned history schema are
unchanged.

The Eternity lens export can cite this single row as `local:history-append`
(with a numeric suffix if a user gate has the same name). The row binds each
gate's explicit pillar (`null` for an unattributed gate) and execution marker.
At least one `PASS` or `FAIL` must come from a process that actually started;
configuration diagnostics, launch errors, and missing markers do not qualify.
The dashboard samples target revision and dirty state before and after running
gates. It checks that the requested path still names the original checkout
before the append and when finalizing the evidence. Stable path aliases are
accepted. History writes and metrics require a matching descriptor acquired
before the gates ran; an unavailable descriptor does not prevent independently
binding gate evidence to a stable checkout. If checkout identity cannot be
confirmed, the dashboard withholds target binding and historical metrics, even
if a replacement has the same commit and dirty state. A changed revision or
dirty state also withholds the revision binding. These checks are not an atomic
snapshot and cannot rule out changes restored between checks or changes after
certification. The exporter checks the dashboard schema version, canonical gate
statuses and pillars, measurement timestamp, clean target binding, gate
execution, and digest consistency from the envelope. It reads no ledger and
makes no claim about other rows or the trustworthiness of an unsigned envelope.

## MCP reader roots and runtime aliases

MCP readers start on concrete directories, not symlink roots. A host may select
a slot through its own runtime alias and pass the concrete slot path. The
census can observe that host alias moving to another slot without making the
alias an accepted server root or an execution authority.

Reader diagnostics and protected tools share the descriptor-pinned inode
identity check. Replacing a directory at the same pathname is stale even when
its resolved path string is unchanged (`root_identity_changed`). Replacing it
with a symlink also reports `root_moved`. A diagnostic still names its original
pin, but does not query Git through a pathname already observed as stale.
Protected tools refuse with `STALE_RUNTIME_RECONNECT_REQUIRED` and exit 2.
These are per-call observations, not atomic filesystem snapshots or a claim
that every possible concurrent mutation is covered.

Tests keep startup-link rejection and all protected-tool refusal assertions.
Registry/census tests with injected process observations are deterministic
mechanical coverage, not proof of OS process identity. Real subprocess
registration and startup-GC tests require an observable OS process start time;
when it is unavailable they are explicitly skipped, not counted as passing.
The runtime likewise leaves an unobservable reader unregistered rather than
inventing a start time.

## Closing an environment-only verification gap

A runner that cannot observe OS process identity must report the affected real
process checks as unobserved, not as passed. When the operator authorizes the
same bounded checks on a host-owned terminal, keep their original assertions
and capture actual subprocess identity, registry/census readback, exit cleanup,
and startup dead-record cleanup. Require test counts, zero skips, exit status,
source preservation, and residual test-process inspection. A terminal launch
receipt alone is not completion.

Record the authorized host run separately from the restricted-runner result.
Do not rewrite an earlier skipped test into a pass or present two runs as one
full-suite execution. This procedure does not authorize permission bypass,
production restarts, release, or deployment.
