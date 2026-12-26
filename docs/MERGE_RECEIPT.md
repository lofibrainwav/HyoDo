# Merge receipts and the parallel-merge planner

`hyodo merge-receipt` records that a pull request, or a batch of them, was
checked at one exact commit against one exact base commit, and answers one
read-only question afterwards: may these requests merge in parallel, as one
checked batch, or only one at a time?

It is a sidecar, like the orchestration observation ledger
(`hyodo observation record`): the
receipt lives in `.hyodo/merge-receipts.jsonl`, never inside
`hyodo.agent-event/v1`, so a merge claim cannot be mistaken for an agent step.
Existing event, observation and gate records are unchanged.

## What HyoDo does and does not do

- It validates receipt shape strictly and refuses unknown fields.
- It compares declared touched paths and base commit ids and answers
  `parallel`, `batch-check` or `serial` with a reason. Any doubt is `serial`.
- It does **not** run checks, classify a request as `notes` or `code`, or
  merge anything. `lane` is declared by the caller (the repository's own
  classifier). A receipt written by the account that merges is a record, not an
  authenticated attestation. The merging bot must still read the live head
  commit and compare it with the receipt's `head_sha` before it merges;
  `hyodo merge-receipt verify` does that comparison (see below).

## Single receipt: `hyodo.merge-receipt/v1`

```json
{
  "schema": "hyodo.merge-receipt/v1",
  "receipt_kind": "single",
  "repo": "lofibrainwav/bb",
  "request": 1331,
  "head_sha": "<40 lowercase hex: the exact commit that was checked and will merge>",
  "base_sha": "<40 lowercase hex: main commit the checks ran against>",
  "lane": "notes",
  "paths": ["memory/shared/index.jsonl", "docs/note.md"],
  "checks": [
    {"name": "ci / test", "run_id": 1234567890, "conclusion": "success"},
    {"name": "shellcheck", "run_id": 1234567891, "conclusion": "success"}
  ],
  "ts": "2026-12-07T19:30:00Z",
  "actor": "agent",
  "actor_id": "keeper"
}
```

| Field | Rule |
| --- | --- |
| `request` | integer ≥ 1 |
| `head_sha`, `base_sha` | 40 lowercase hex |
| `lane` | `notes` or `code`, declared by the caller |
| `paths` | repo-relative POSIX paths; use the exact names, as [shown below](#listing-the-paths), so both sides of a rename appear. `.`/`..` segments, absolute paths, backslashes and control characters are refused |
| `paths_digest` | optional `sha256:<hex>` over the sorted unique paths joined by LF; recomputed when `paths` is present. Give `paths_digest` alone only when the list is too large to store — the planner treats a digest-only receipt as unlistable, so the answer is `serial` |
| `checks` | at least one; `name` unique, `run_id` integer ≥ 1, `conclusion` one of GitHub's check-run conclusions (`success`, `failure`, `neutral`, `cancelled`, `skipped`, `timed_out`, `action_required`, `stale`, `startup_failure`) |
| `ts` | ISO-8601 with a timezone |
| `actor` | `agent`, `human` or `hyodo` (same set as the event ledger); `actor_id` is an optional opaque label |
| `receipt_id` | computed from content (`mr-` + 32 hex); optional on input, rejected if wrong |

Only `success` counts as passed. A receipt with a failed check is still a valid
record (so a red run is kept), but `all_checks_passed` is false and the planner
refuses to merge on it.

### Listing the paths

Plain `git diff --name-only` quotes some names, for example one with a double
quote. Use `-z` and let a JSON writer do the escaping:

```bash
git diff -z --name-only --no-renames <base>...<head> |
  python3 -c 'import json, sys; print(json.dumps([p for p in sys.stdin.read().split("\0") if p]))'
```

## Batch receipt

For a combined check of several code requests: one receipt for the combined
commit id.

```json
{
  "schema": "hyodo.merge-receipt/v1",
  "receipt_kind": "batch",
  "members": [
    {"request": 1, "head_sha": "<40 hex>", "paths": ["a.py"]},
    {"request": 2, "head_sha": "<40 hex>", "paths": ["b.py"]}
  ],
  "combined_sha": "<40 hex: the merged-together commit that was checked>",
  "base_sha": "<40 hex>",
  "lane": "code",
  "checks": [{"name": "ci / test", "run_id": 1234567892, "conclusion": "success"}],
  "ts": "2026-12-07T19:31:00Z",
  "actor": "agent",
  "actor_id": "keeper"
}
```

At least two members; request numbers and head commits unique; batch receipts
are `code` lane only (notes never get a batch check).

## Commands

```bash
hyodo merge-receipt validate --file receipt.json [--json]   # 0 valid · 1 invalid · 2 unreadable
hyodo merge-receipt record   --file receipt.json --root . [--json]   # append, idempotent; 0 recorded · 2 refused
hyodo merge-receipt plan --file candidates.json [--main <sha>] [--json]
hyodo merge-receipt plan --requests 1331,1326 --root . [--main <sha>] [--json]
#   plan exit: 0 parallel or batch-check · 1 serial · 2 unreadable input
hyodo merge-receipt verify --file receipt.json --head <latest PR commit> [--json]
hyodo merge-receipt verify --request 1331 --root . --head <latest PR commit> [--json]
hyodo merge-receipt verify --file batch.json --head 1331=<sha> --head 1326=<sha>
#   verify exit: 0 match · 1 stale or invalid receipt · 2 unobserved head or unreadable input
```

`validate` and `plan` never write. `record` refuses a receipt that does not
validate and stores the normalized form with mode `0600`. Replaying the same
receipt is a no-op; a damaged ledger blocks a write instead of guessing. Reads and writes use the
same check: each row must be a valid receipt with its `receipt_id`.
`plan --requests` uses each request's latest single receipt (by `ts`) in the
ledger; a request with no valid receipt gives `serial` / `no_receipt`. If any row
cannot be read, the latest receipt is unknown: `plan --requests` gives `serial` /
`ledger_unobserved`, and `verify --request` exits 2.

`plan --file` takes a JSON list. Each item is either a full single receipt or a
candidate with `request`, `head_sha`, `lane`, `paths`, (for code, required)
`base_sha` and optionally `repo`. An item with a `schema` must be a valid v1
receipt. A candidate with any other field, such as `checks`, gives `serial`:
a candidate carries no check result, so record checks in a receipt.

Pull request numbers belong to one repository. If a ledger holds one number for
more than one `repo`, `plan --requests` gives `serial` / `repo_differs` and
`verify --request` exits 2; use `--file` for that request. The same applies when
different receipts of one request share the newest `ts` (`latest_receipt_tied`):
the order of the rows does not say which one is newer.

The ledger must be a regular file inside `--root` with one name. A link that leads
outside it, a second hard link, or a pipe is refused. `record`, `plan --requests`
and `verify --request` need POSIX file functions that Python does not offer on
Windows, so there they refuse (exit 2, or `serial` / `ledger_unobserved`). The
commands that read only `--file` or `--stdin` do not use the ledger.

## Planner rules

| Situation | Verdict |
| --- | --- |
| all `notes`, no shared path | `parallel` — no re-check |
| all `code`, no shared path, same base | `batch-check` — one combined check, one batch receipt for the combined commit id; on failure split the members in half (`failure_split`) to find the cause |
| any shared path (exact, case/Unicode-folded, or a directory and something under it) | `serial` |
| code requests on different bases, or not on `--main` when given | `serial` — update, re-check, ask again |
| different `repo` values, or `repo` given for only some requests | `serial` |
| notes and code mixed, duplicate request or head, a non-success check, missing or unsafe paths, fewer than two requests, bad input | `serial` |

Disjoint files do not prove that code is independent, so code is never
`parallel`: it always gets the batch check. Notes are exempt from the base rule
because they are exempt from the up-to-date rule.

Example answer:

```json
{
  "schema": "hyodo.merge-plan/v1",
  "verdict": "batch-check",
  "reason": "code_disjoint",
  "requests": [1, 2, 3],
  "recheck": true,
  "on_failure": "split_in_half",
  "failure_split": [[1, 2], [3]],
  "shared_paths": []
}
```

## Head check: receipt commit == the pull request's latest commit

A receipt says "checked at commit X". If a commit is pushed to the pull request
afterwards, X is no longer what would merge, and the old receipt (and any
"tests passed" claim built on it) describes a different change. `verify` is the
one comparison that catches this. A checker or merger runs it immediately
before relying on a receipt.

HyoDo makes no network call, so **you** read the pull request's latest commit
(for example with `gh pr view <n> --json headRefOid`) and pass it in `--head`.

| Result | Meaning | Exit |
| --- | --- | --- |
| `match` | every receipted head equals the observed head | 0 |
| `stale` | at least one differs: a commit was added after the receipt, so re-check | 1 |
| `invalid` | the receipt itself does not validate | 1 |
| `unobserved` | an observed head is missing, or is not a full 40-hex commit id | 2 |

- An abbreviated commit id never matches, and a missing observation is never a
  match. `stale` wins over `unobserved` in a batch.
- A bare `--head <sha>` applies to a single receipt only. A batch needs one
  `--head REQUEST=<sha>` per member. A request named twice, or one that the
  receipt does not have, exits 2.
- Checks and heads are separate facts: a failed check does not change the head
  verdict (`all_checks_passed` in the JSON reports it), and a `match` is not
  approval, only proof the record is about the commit in front of you.
- `verify` writes nothing.

Example (`--json`, stale):

```json
{
  "schema": "hyodo.merge-head-check/v1",
  "verdict": "stale",
  "reasons": ["head_mismatch:1331"],
  "members": [
    {"request": 1331, "receipt_head": "<sha at receipt>", "pr_head": "<sha now>", "verdict": "stale"}
  ],
  "all_checks_passed": true,
  "exit_code": 1
}
```
