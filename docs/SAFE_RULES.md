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
| ALWAYS BLOCK | `high` | exits 1 | never acceptable in a diff: wiping a home folder or the root, a forced push to the default branch, dropping or emptying data |
| WARN | `medium` | exits 0 | a human should look, but it is often legitimate |
| (no finding) | — | — | routine and safe: build-artifact cleanup, `--force-with-lease` on a feature branch |

| Label | ALWAYS BLOCK | WARN | passes |
|---|---|---|---|
| `rm_rf_root` | `/`, `/*`, `~`, `$HOME`, `~/*`, a home folder (`/Users/<name>`, `/home/<name>`), a top-level system directory (`/etc`, `/usr`, `/var`, ...), `--no-preserve-root` forms | any other absolute or home path (`/tmp/x`, `~/projects/old`), including one that climbs with `..` | a path ending in a build or test artifact directory (`node_modules`, `dist`, `build`, `.next`, `__pycache__`, `.pytest_cache`, `.turbo`, `coverage`, `*.egg-info`, ...) |
| `git_push_force` | `--force`, `-f` (also in a cluster such as `-fu`) or `+refspec` to `main`, `master` or `trunk`; `--force-with-lease` to those; any forced push with `--all` or `--mirror` | `--force`, `-f` or `+refspec` to another branch, or with no branch named | `--force-with-lease` / `--force-if-includes` on a feature branch; a push with no force |
| `truncate_table` | `TRUNCATE TABLE x` (any case); `TRUNCATE x;` in SQL upper case | — | prose and code that merely say "truncate" |
| `drop_database` | `DROP DATABASE` / `DROP SCHEMA` | — | — |
| `drop_table` | `DROP TABLE` | — | — |
| `git_reset_hard` | — | `git reset --hard` | — |
| `chmod_777` | — | `chmod [-R] 777` | — |

`git_reset_hard` and `chmod_777` were `high` before the two-level split and are
now WARN: `git reset --hard` is routine in many workflows (it does discard
uncommitted work, so it stays a warning), and `chmod 777` changes permissions,
not data. When one label matches several times in the scanned text, the finding
reports the worst level and the first line at that level, so a passing match
never hides a later block.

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
  cannot ask the repository, so only pushes that name `main`, `master` or
  `trunk` are ALWAYS BLOCK. A force push that names no branch, or a default
  branch with another name, is WARN at most.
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
