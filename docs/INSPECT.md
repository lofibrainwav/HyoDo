# Field-deployment absorption (`hyodo inspect`)

`hyodo inspect <path>` absorbs a whole directory the way a field-deployment
engineer would: a documents folder, a repository, or any subtree HyoDo is
pointed at. The result is an inventory whose analysis is complete by
definition — either coverage `observed/expected` is `N/N`, or every
unobserved region is explicitly enumerated under `unreadable`, apart from the
folders and names that are never walked (see "Evaluation order"). Every
conclusion cites a file digest, a chunk id, or a byte range; nothing is ever
silently treated as "checked and clean".

`hyodo inspect` is a local report generator. It writes only its two manifest files under
`.hyodo/`, and each run writes them again in place, so their access rules stay. It never
reads them as input, also if they are inside the inspected directory, or if the disk has
another name for them, in other case or another Unicode form. A link is judged by the
folder that it reaches, not by how its text names that folder. If `.hyodo` or one of the
two is a symbolic link, or one of the two is not a regular file or has a second name (a
hard link), nothing is written and the exit is 2. This check does not protect against
another process that changes `.hyodo` at the same time. A `--remote-inventory` file that
is one of the two is refused. It never calls `evaluate_policy` and never makes a network
call — absorbing a directory the operator explicitly pointed HyoDo at is not itself an
external variable the way fetching a skill from an unlisted source is (see
`docs/SKILLS.md`).

## CLI surface

```text
hyodo inspect <path> [--ignore <glob>]... [--remote-inventory <json-file>]...
              [--report md|json] [--root <dir>]
```

- `<path>`: the directory to absorb. Must exist and be a directory.
- `--ignore <glob>` (repeatable): an `fnmatch` glob tested against both the
  file's path (relative to `--root`) and its bare basename. A matching file
  is still listed in `files` with `ignored: true` and an `ignore_reason`,
  but it is excluded from `chunks-manifest.json` and from `coverage`'s
  `expected` count. `.gitignore` is never read — an explicit `--ignore` is
  the operator's decision, not an inherited one, so it cannot silently hide
  security-relevant files from `inspect`.
- `--remote-inventory <json-file>` (repeatable): see "Remote inventory"
  below.
- `--report md` (default) or `--report json`: which report renders to
  stdout. Both formats always write both manifest files.
- `--root <dir>` (default: current working directory): the base that every
  reported `path` is relative to, POSIX separators.

## Data model

`.hyodo/folder-manifest.json`, schema `hyodo.folder-manifest/v1`:

```json
{
  "schema": "hyodo.folder-manifest/v1",
  "root": "examples/fde-evidence-spine",
  "generated_at": "2026-09-06T12:00:00+00:00",
  "files": [
    {
      "path": "examples/fde-evidence-spine/README.md",
      "digest": "a1b2c3d4e5f6",
      "size": 1834,
      "mtime": "2026-09-06T11:00:00+00:00",
      "ignored": false,
      "ignore_reason": null,
      "secret_shaped": false,
      "symlink_target": null
    }
  ],
  "unreadable": [],
  "coverage": [3, 3]
}
```

`digest` is `content_digest` (12 hex chars, `hyodo/events.py`) over the
whole file's bytes. `mtime` is ISO-8601 UTC with a `+00:00` offset. `path`
is always the entry's own lexical location relative to `--root` — a
symlink is reported under its own name, never silently under whatever it
points at. `symlink_target` is `null` for a regular file; for a same-root
symlink to a file it is the `path` of that target's own entry, so
a symlink and the file it points at appear as two distinct `files` entries
sharing one digest rather than one entry hiding the other.

Two optional top-level keys appear only when relevant:

- `changed_during_inspect`: `[{path, digest_before, digest_after}]` — a file
  whose bytes changed between the digest pass and the chunk pass. The file is
  not chunked, is listed under `unreadable` with reason `changed_during_inspect`
  instead of under `files`, and lowers `coverage`. The run still exits 0; one
  warning line is printed per changed file.
- `remote`: declared connector inventories (see below).

`.hyodo/chunks-manifest.json`, schema `hyodo.chunks-manifest/v1` — chunk id,
file digest, byte range, chunk digest, **never chunk text**:

```json
{
  "schema": "hyodo.chunks-manifest/v1",
  "chunks": [
    {
      "chunk_id": "c-0001",
      "file_digest": "a1b2c3d4e5f6",
      "byte_range": [0, 1834],
      "chunk_digest": "f6e5d4c3b2a1"
    }
  ]
}
```

Chunks are fixed 4096-byte windows over a file's bytes (`byte_range` is
`[start, end)`, the last chunk shorter). `chunk_id` is `c-%04d`, assigned
sequentially over files sorted by relative path and then by offset (past
9999 chunks the number keeps widening rather than wrapping). Embedding a
chunk is an external BYOM node's job; HyoDo emits only ids, digests, and
byte ranges, never the vectors and never the text.

## Evaluation order

1. Walk the tree, skipping the same build/vendor directories `hyodo safe`
   already skips (`_SKIPPED_DIR_NAMES`: `.venv`, `node_modules`,
   `__pycache__`, `dist`, `build`, and the tool caches), the two manifests that
   this run writes, and every entry whose name
   starts with `.git`, such as `.github` and `.gitignore` — never walked, never
   listed.
2. Digest each readable file's whole bytes into `folder-manifest.json`.
3. Run `hyodo safe`'s `scan_text` over each readable, non-ignored file
   before anything is chunked. A file with any `category == "secret"`
   finding is `secret_shaped: true`, excluded from chunking, and reported by
   digest and location only — never by value. It still counts as observed
   (it was digested).
4. Chunk every remaining readable, non-ignored, non-secret-shaped file into
   `chunks-manifest.json`.

## Coverage

`coverage` is `[observed, expected]`:

- `expected` — every non-ignored entry found that is not a folder, including
  unreadable ones, plus one for each folder that could not be read.
- `observed` — those actually digested (`expected` minus `unreadable`).

The human (`--report md`) report always prints `<observed>/<expected> files
digested`, plus `unreadable: N (UNOBSERVED)` and `secret-shaped (not chunked): N` when
either is non-zero. Never a percentage — "unobserved" must stay visible as a
count, not get rounded away.

## Unreadable files and symlinks

An unreadable file (permission error, or any `OSError` on read) is always an
`unreadable` entry — never a silent skip. A folder that cannot be listed is one
entry with reason `directory_read_error:<Error>`, because the files in it are
unknown. A named pipe, a socket or a device is not opened and has the reason
`not_a_regular_file`. Binary files are **not**
unreadable: they are digested as bytes and chunked as byte ranges like any
other file, since chunks never depend on text decoding.

Symlinks:

- A symlink whose resolved target lies outside the resolved `<path>` is
  never followed. It is excluded from both manifests and listed under
  `unreadable` with reason `symlink_outside_root`, at the symlink's **own**
  path — never the outside target's path.
- A symlink to a directory is never recursed into. It is listed under
  `unreadable` with reason `symlink_dir_skipped` (no directory symlink
  recursion), again at the symlink's own path.
- A symlink to one of the two manifests that this run writes is not followed. It is
  listed under `unreadable` with reason `symlink_to_manifest`. The same applies to a link
  that leads nowhere and names one of them in other case.
- A symlink to a regular file inside `<path>` is followed once, like a
  normal file: it gets its own `files` entry, at its own path, carrying the
  target's digest and a `symlink_target` pointing at the target's own
  entry. The target file itself still appears as a second, separate `files`
  entry. Two entries sharing one digest is the honest report of what a
  symlink actually is — never one entry silently standing in for the other.

## Digest mismatch between passes

The chunk pass re-reads each file's bytes and chunks them only when their full
SHA-256 equals that of the bytes the digest pass read and secret-scanned (the
12-hex manifest digest is too short to prove that). Otherwise the entry is not
a complete observation: it is removed from `files`, listed under `unreadable`,
lowers `coverage`, gets no chunks, and prints one warning. The reasons are
`changed_during_inspect` (also recorded under `changed_during_inspect` with
both short digests), `chunk_read_error:<Error>` (the re-read failed), and
`chunk_symlink_outside_root` / `chunk_symlink_dir_skipped` (the entry was
swapped for such a symlink since the first pass). Every chunk's `file_digest`
therefore matches a `files[].digest`. The run still exits 0 — exit 0 means the
manifests were written, not that the tree was stable; check `coverage` and
`unreadable`. `inspect` does not take an atomic snapshot of the whole tree.

## Remote inventory (Drive-shaped, no network)

`--remote-inventory <json-file>` accepts a `hyodo.remote-inventory/v1`
document — a listing the operator already obtained from a connector (for
example, a Drive MCP tool call), never fetched by HyoDo itself:

```json
{
  "schema": "hyodo.remote-inventory/v1",
  "source": "drive:Finance-2026",
  "items": [
    {
      "id": "abc123",
      "name": "Q3 report.pdf",
      "mime_type": "application/pdf",
      "modified_at": "2026-08-01T00:00:00+00:00",
      "declared_digest": null,
      "revision": "7",
      "shared_outside": true
    }
  ]
}
```

HyoDo copies this into `folder-manifest.json` under `remote: [{source,
items_listed, items_with_declared_digest, items_shared_outside, items}]`.
**These are declarations, never observations**: remote-inventory items never
enter `coverage` and never produce chunks. A malformed file, or one with the
wrong or missing schema, exits 1 with a clear message before any manifest is
written — the same "fail closed before writing" posture the exit contract
below uses for a missing `<path>`.

A remote inventory is a claim by the connector that produced it. HyoDo never
fetches the referenced content to verify it; the claim is recorded exactly
as given, alongside its source label, so a later reviewer can see what was
declared without HyoDo pretending it observed content it never touched.

## Exit contract

| Outcome | Exit |
| --- | --- |
| Manifests written, also when `coverage` is not `N/N` | 0 |
| `<path>` does not exist or is not a directory | 1 |
| A `--remote-inventory` file cannot be read, is malformed, has the wrong schema, or is one of the two manifests | 1 |
| The `--report` value is not `md` or `json` | 1 |
| Manifest write failure (`OSError`, e.g. `.hyodo` cannot be created, or a manifest is a link or cannot be written) | 2 |

There is no `ASK`/exit-3 case: `hyodo inspect` never calls `evaluate_policy`.

## Determinism

Two runs with the same options over an unchanged tree produce identical manifests except
`generated_at`. The two manifests that the runs write do not count as a change.
On a disk such as exFAT, macOS can add `._` files beside the manifests. These are other
files, so they count as a change. The first run also creates `.hyodo`, so a link that leads to
or through that folder can have another result in the next run.

## Backward compatibility

`hyodo inspect` exists since 4.15.0. It writes only `.hyodo/folder-manifest.json` and
`.hyodo/chunks-manifest.json`; a checkout that has never run `inspect` is unaffected.
5.0.0 keeps the options and both schema names. It changes which entries are listed, and
it exits 1 or 2 in cases where 4.24.3 replaced an input file or wrote through a link. See
the [5.0.0 release notes](./releases/5.0.0.md).
