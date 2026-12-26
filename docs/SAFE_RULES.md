# `hyodo safe` rules

`hyodo safe` is an early-warning pattern scan, not a full SAST / secret-scan /
dependency audit. This document lists every rule it currently checks
(`hyodo/safety.py`) and its known limits. If a rule is not listed here, `safe`
does not check for it.

## Rule families

### Secrets exposure — `high` (`SECRET_PATTERNS`, `hyodo/safety.py:16-27`)

| Label | Matches |
|---|---|
| `aws_access_key` | `AKIA` + 16 uppercase/digit chars |
| `github_token` | `gh[pousr]_...` (20+ chars) |
| `slack_token` | `xox[baprs]-...` |
| `private_key_block` | `-----BEGIN [RSA/EC/OPENSSH] PRIVATE KEY-----` |
| `generic_api_key_assignment` | `api_key` / `secret_key` / `access_token` / `password` assigned a quoted string of 8+ chars (`key = "..."` or `key: "..."`), except for a small set of conventional placeholders |

### Dangerous commands — two levels (`DANGEROUS_COMMAND_PATTERNS`, `hyodo/safety.py`)

Every dangerous-command finding is one of two levels. The level is the first
words of the finding's detail and rides on the existing severity, so the exit
codes below do not change:

| Level | Severity | `--strict` | Meaning |
|---|---|---|---|
| ALWAYS BLOCK | `high` | exits 1 | never acceptable in a diff |
| WARN | `medium` | exits 0 | a human should look, but it is often legitimate |
| (no finding) | — | — | routine and safe |

**The rule that governs the levels: the two-level check only adds coverage, it
never lowers a block.** Anything `hyodo safe` blocked before the two-level check
(the six patterns below, kept in `hyodo/safety.py` as a "legacy floor") is still
ALWAYS BLOCK and still fails `--strict`. WARN and "no finding" exist only for
command forms the old patterns did not match at all.

The scan reads text and does not run a shell. The lists below mean a command
written out plainly on one line. They describe the spellings that the scanner
recognizes, not every command with the same effect. In `git push` options and names and in an `rm`
target, quotes are read as a shell reads them: `"$HOME"/"my dir"` is one path and
`main"tain"` is the branch `maintain`. What a shell does not expand is a plain name:
`'$HOME'`, `"~"` and the `*` in `"$HOME/*"`. A comma is a part of the name too, so
`main,` is not `main`. A `]` or `}` directly after `$HOME` is read as text around the
command. A quote that was open before the command on its line, as in
`run("rm -rf $HOME")`, ends the command. In a double-quoted string, `'$HOME'` only
warns: a shell expands it there, but Python does not. Other spellings
that a shell would treat as the same command, such as a quoted `"rm"` or
`r"m"`, a quoted `rm` option, `"--hard"`, `"777"`, a backslash, a variable, an
alias, a line continuation, or `git -C dir push`, can pass with no finding.

What blocks (fails `--strict`):

- `rm` of an unquoted path that starts with `/` or `~`: `/`, `/*`, `~`, `~/*`, a home
  folder, a system directory, and also `/tmp/x`, `~/projects/old`, or a build
  directory such as `/work/app/node_modules`. Also `$HOME`, `${HOME}`, `"$HOME"`
  when it is the whole home folder or its contents (`"$HOME"/x` and
  `"$HOME"/"x"` are read as one path, and `$HOMEWORK` is another variable), and the `--no-preserve-root`
  forms of `/`. After `--`, as in `rm -rf -- /x`, only the root, a home folder, its
  contents and a system directory block. Before the path, only option words with an
  `f` (such as `-rf`), `--force`, `--no-preserve-root` and `--` are read. With any
  other option word, as in `rm -r -f ~` or `rm -r "$HOME"`, there is no finding.
- `git push` with a long `--force` flag on any branch, including
  `--force-with-lease` and `--force-if-includes` and a bare `git push --force`.
  Also `-f`, `-fu` or `+refspec` aimed at `main`, `master` or `trunk`, and any
  forced push with `--all`, `--branches`, `--mirror`, a `*` refspec or a bare `:`.
- `git reset --hard`.
- `chmod 777` and `chmod -R 777`.
- `DROP DATABASE`, `DROP SCHEMA`, `DROP TABLE`, `TRUNCATE TABLE` and
  `TRUNCATE ONLY` in any case. Also `TRUNCATE x` in SQL upper case when the
  statement ends there or goes on with `CASCADE`, `RESTART` or `CONTINUE`.

What only warns (exit 0, shown and scored):

- `git push -f`, `-fu` or `+refspec` to a branch other than `main`, `master`
  or `trunk`, or with no branch named, when no long `--force` flag is present.
  A tag is not a branch, so `tag main` and `refs/tags/main` only warn too, and so
  does another ref such as `refs/main`. `heads/main` counts as `main`, because Git
  reads it as that branch when the remote has it.
- `git push --mirror` without another force flag. Git itself overwrites and
  deletes remote refs in a mirror push. A later `--no-mirror` cancels it. A later
  `--no-force` is not read, so an earlier `-f` still counts.
- `rm` of a `$HOME`, `${HOME}`, quoted or `--no-preserve-root` target that is
  not the home folder itself or a build directory.

What passes with no finding:

- `rm` of a build or test directory under `$HOME` (`node_modules`, `dist`,
  `build`, `.next`, `__pycache__`, `.pytest_cache`, `.turbo`, `coverage`,
  `*.egg-info`, ...), and relative paths such as `rm -rf ./build`.
- A push with no force flag, `+refspec` or `--mirror`; prose and code that merely say "truncate".

| Label | ALWAYS BLOCK | WARN | passes |
|---|---|---|---|
| `rm_rf_root` | everything the old pattern matched (a target starting with `/` or `~`, with `-f`/`--force` flags or none); `$HOME`, `${HOME}` and `--no-preserve-root` forms that are the root, the home folder, its contents or a system directory | any other `$HOME`, quoted or `--no-preserve-root` target | a build or test directory under `$HOME`; relative paths |
| `git_push_force` | everything the old pattern matched (a long `--force` flag anywhere on the line, so also `--force-with-lease`, `--force-if-includes`, and a bare `--force`); `-f` / `-fu` / `+refspec` to `main`, `master` or `trunk`; any forced push with `--all`, `--branches`, `--mirror`, a `*` refspec or a bare `:` | `-f`, `-fu` or `+refspec` to another branch or with no branch named; `--mirror` alone | a push with no force flag, `+refspec` or `--mirror` |
| `truncate_table` | `TRUNCATE TABLE` and `TRUNCATE ONLY` (any case); upper-case `TRUNCATE x` at the end of a statement or before `CASCADE`, `RESTART` or `CONTINUE` | — | prose and code that merely say "truncate" |
| `drop_database` | `DROP DATABASE` / `DROP SCHEMA` | — | — |
| `drop_table` | `DROP TABLE` | — | — |
| `git_reset_hard` | `git reset --hard` | — | — |
| `chmod_777` | `chmod [-R] 777` | — | — |

A finding kept at block only because the old pattern matched it says so in its
detail: `blocked before the two-level check; kept at block`. When one label
matches several times in the scanned text, the finding reports the worst level
and the first line at that level, so a passing match never hides a later block.
`tests/test_safety_two_level.py` holds a copy of the old patterns and checks that
no text they matched is weaker now.

### Production impact — `medium` (`PRODUCTION_IMPACT_PATTERNS`, `hyodo/safety.py:43-51`)

| Label | Matches |
|---|---|
| `migration` | `alembic`, `django.db.migrations`, `flyway`, `liquibase` |
| `production_env` | `NODE_ENV` / `ENV` / `ENVIRONMENT` set to `prod`/`production` |
| `deploy_keyword` | `kubectl apply`, `terraform apply`, `helm upgrade` |
| `schema_change` | `ALTER TABLE`, `CREATE TABLE`, `DROP COLUMN` |

A fourth signal, **rollback hint** (`info` if present, `low` if absent), notes
whether the scanned text mentions `alembic`, `migration(s)`, `rollback`, or
`revert` — it is informational only and never raises risk by itself.

## Scoring

Each `high` finding adds 40 to the risk score, each `medium` adds 15, each
`low` adds 5, capped at 100. `risk_score >= 31` is `high` (review required),
`>= 11` is `caution`, otherwise `low`. See `hyodo/safety.py:219-292`.

The level depends on coverage as well as the score:

- Coverage `UNOBSERVED` (nothing scanned, a missing path, or a scan that could
  not read every file): a score that would be `low` is reported as level
  `unobserved` instead, because the absence of findings in content that was not
  read is not low risk. Findings in the files that were read can still raise
  the level to `caution` or `high`.
- Coverage `PARTIAL` (a capped scan): the level comes from the score as usual,
  so it can be `low`. That `low` covers only the observed files; the verdict
  line reports `PARTIAL`, not `PASS`.
- Coverage `FULL`: the level comes from the score.

The level never changes the exit code. The exit codes are:

- `2` when the target is missing, or when any selected file could not be read
  (including a file over the size cap), in every mode: the scan is incomplete.
  Findings in the files that were read are still shown.
- Otherwise, default mode exits `0` whatever the findings (early warning),
  including a `PARTIAL` or empty (`UNOBSERVED`) corpus.
- Otherwise, `--strict` exits `2` when coverage is not `FULL` (even with `high`
  findings), else `1` on a `high` finding, else `0`.

## Honest limits

- **Directory scans cap at 40 files** (`hyodo/safety.py:97-123`, override with
  `--max-files`), read in sorted path order; files beyond the cap are not
  scanned. Files under `.git` and common binary/asset suffixes (`.png`,
  `.jpg`, `.jpeg`, `.gif`, `.webp`, `.pdf`, `.zip`, `.gz`, `.whl`, `.so`,
  `.dylib`) are skipped. `hyodo safe` discloses coverage, not just the
  configured cap: it reports how many scannable files were actually read
  against how many exist (e.g. `scanned 40 of 45 files`), so partial
  coverage is never silent.
- **Default corpus (no `PATH` argument)** is `git diff HEAD`; if that is empty,
  it falls back to `git status --porcelain` text. It is never the full working
  tree contents (`hyodo/safety.py:126-151`).
- **Relative destructive paths are not matched.** `rm -rf ./build` or
  `rm -rf build/` is intentionally *not* flagged — only targets rooted at `/`,
  `~` or `$HOME` match `rm_rf_root`, to limit false positives on ordinary
  build-clean commands. Only the first target after the flags is read, and
  `rm -r -f /` (the force flag not directly after `rm`) is still not matched.
- **"Default branch" is a name list, not a lookup.** The scanner reads text and
  cannot ask the repository, so a short `-f` or `+refspec` push is ALWAYS BLOCK
  only when it names `main`, `master` or `trunk`; otherwise it is WARN. A long
  `--force` flag is ALWAYS BLOCK on any branch, as it was before the two-level
  check. Quotes inside a branch name are read (`ma"i"n`), but backslashes,
  variables, aliases and command substitutions are not expanded, so a branch
  written that way is not recognized.
- **Pushes that delete are not all covered.** `git push --delete`, `--prune` and
  `:branch` have no finding, and shortened option names that Git accepts, such as
  `--forc` or `--mirr`, are not read as the full option.
- **Generic assignment matching can false-positive on fixtures.** An
  `api_key = "........"`-shaped literal (8+ chars) generally trips
  `generic_api_key_assignment`, including test fixtures and mocks. The scanner
  suppresses only conventional values that are unambiguously placeholders:
  selected forms beginning with `example`, `placeholder`, or `dummy` and a
  known field suffix, plus `changeme`, `replace_me`, and `your_<name>_here`.
  Values such as `test-token-1234` remain findings because a synthetic-looking
  value can still be usable in a real environment. This is still a pattern
  match, not a validity check.
- This is a lightweight, narrow-by-design pattern scan. It does not replace a
  secret scanner, SAST, dependency audit, or human security review.
