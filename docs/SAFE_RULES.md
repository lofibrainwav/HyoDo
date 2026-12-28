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
| (no finding) | — | — | nothing matched; this does not mean that the command is safe |

**The rule that governs the levels: the two-level check only adds coverage, it
never lowers a block.** Anything `hyodo safe` blocked before the two-level check
(the six patterns kept in `hyodo/safety.py` as a "legacy floor") is still
ALWAYS BLOCK and still fails `--strict`.

The scan reads text. It does not run or interpret a shell or Git, so it does not know
which path `rm` removes or which ref a push changes. A quote, a variable, a redirection or
a second target changes the first, and the branches and tags of the remote change the
second: `main` is a tag if the remote has only a tag with that name. So for `rm` and
`git push`, only the text that 4.24.3 blocked is ALWAYS BLOCK. Every form that is new in
5.0.0 is WARN, whatever its target is.

What blocks (fails `--strict`):

- `rm` of an unquoted path that starts with `/` or `~`: `/`, `/*`, `~`, `~/*`, and also
  `/tmp/x`, `~/projects/old`, or a build directory such as `/work/app/node_modules`.
  Before the path, only option words with an `f` (such as `-rf`) and `--force` are read.
- `git push` with a long `--force` flag later on the line, on any branch, including
  `--force-with-lease` and `--force-if-includes` and a bare `git push --force`. This
  does not read quotes or comments.
- `git reset --hard`.
- `chmod 777` and `chmod -R 777`.
- `DROP DATABASE`, `DROP SCHEMA`, `DROP TABLE`, `TRUNCATE TABLE` and
  `TRUNCATE ONLY` in any case, with only white space between the two words. Also
  `TRUNCATE x` in SQL upper case when the statement ends there or goes on with `CASCADE`,
  `RESTART` or `CONTINUE`. Here `x` is one name that starts with an ASCII letter or `_`.

What only warns (exit 0, shown and scored):

- `rm` of `$HOME`, `${HOME}` or a path below it, of a quoted path that starts with `/`,
  `~`, `$HOME` or `${HOME}`, and of any such path after `--` or `--no-preserve-root`. This
  includes a build directory such as `$HOME/app/node_modules`.
- `git push` with `-f` (also in a group such as `-fu`), a `+refspec`, a quoted force flag
  or `--mirror`, on any branch, including `main`. A later `--no-mirror` or `--no-force` is
  not read as a cancellation.

What has no finding:

- `rm` with another option word before the path, as in `rm -r -f ~`, and relative paths
  such as `rm -rf ./build`.
- A push with no force flag, `+refspec` or `--mirror`; prose and code that merely say "truncate".
- Other short `TRUNCATE` statements: in lower case, with a quoted name, with a name that starts
  with another character, or with a list of names.
- Other spellings of the command itself, such as a quoted `"rm"`, an alias, a line
  continuation, or `git -C dir push`.

| Label | ALWAYS BLOCK | WARN | no finding |
|---|---|---|---|
| `rm_rf_root` | everything the old pattern matched: a target starting with `/` or `~`, with `-f`/`--force` flags or none | a `$HOME`, `${HOME}` or quoted target, or one after `--` or `--no-preserve-root` | relative paths; another option word before the path |
| `git_push_force` | everything the old pattern matched: a long `--force` flag anywhere on the line, so also `--force-with-lease`, `--force-if-includes`, and a bare `--force` | `-f`, `-fu`, `+refspec`, a quoted force flag or `--mirror` | a push with no force flag, `+refspec` or `--mirror` |
| `truncate_table` | `TRUNCATE TABLE` and `TRUNCATE ONLY` (any case); upper-case `TRUNCATE x` at the end of a statement or before `CASCADE`, `RESTART` or `CONTINUE` | — | prose and code that merely say "truncate" |
| `drop_database` | `DROP DATABASE` / `DROP SCHEMA` | — | — |
| `drop_table` | `DROP TABLE` | — | — |
| `git_reset_hard` | `git reset --hard` | — | — |
| `chmod_777` | `chmod [-R] 777` | — | — |

A blocked `rm` or `git push` says in its detail: `blocked before the two-level check;
kept at block`. When one label matches several times in the scanned text, the finding
reports the worst level and the first line at that level, so a warning never hides a later
block. `tests/test_safety_two_level.py` holds a copy of the old patterns and checks that no
text they matched is weaker now, and that no other `rm` or `git push` text blocks.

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
  build-clean commands. The first target after the flags decides, so
  `rm -rf build $HOME` has no finding, and neither has `rm -r -f /`, because the force
  flag is not directly after `rm`.
- **A warning is not a statement about the target.** The scanner cannot ask the
  repository or the shell, so `git push -f origin main` and `rm -rf $HOME` warn like every
  other new form. If they must not run, deny them in the host.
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
