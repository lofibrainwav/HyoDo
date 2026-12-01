# HyoDo Release readiness checklist

This checklist blocks a public release until the package, CLI, and workflow path are verified.

## Current target

- Target version: see `VERSION` (SSOT; do not hardcode)
- Public package path only — the sdist ships only the `hyodo` package
- Truth contracts (v3.1.7+): `check` zero-gates → exit 2; `safe --strict` high → exit 1
- Supply-chain (v3.1.8+): PyPI via Trusted Publishing only — see `docs/PYPI_TRUSTED_PUBLISHING.md`
- Release-tag trust: new public releases require an annotated tag that GitHub reports as verified

## Pre-release gates (local)

```bash
uv lock                 # the lock records the project version; CI installs --locked
bash scripts/verify-public.sh
python scripts/release/check_version_sync.py
```

Expected: exit 0, version synchronized, sdist limited to the public package, CLI smoke green
(including empty-tree `check` exit 2 and `safe --strict` high-fixture exit 1).

### Documentation

- [ ] `README.md` leads with open, model-agnostic evidence and verification;
      identifies delivered CLI capabilities and boundaries
- [ ] `CHANGELOG.md` has a section for the target version
- [ ] Score mentions are advisory. Explain the legacy five-input geometric mean
      in plain language; do not frame its internal name as current direction
- [ ] `SECURITY.md` + `docs/SECURITY_SURFACE.md` document the public package security surface
- [ ] No public claim language that implies automatic merge/write authority
- [ ] Exit-code contracts for `check` / `safe` documented in README or quick start
- [ ] PyPI badge only if live index matches the release claim

### Runtime and package

- [ ] Wheel installs and imports `hyodo`
- [ ] `hyodo --version` matches `VERSION`
- [ ] `hyodo score` emits a review signal (not approval); label its current
      calculation as compatibility behavior
- [ ] `hyodo safe` flags secret fixtures; `--strict` exits 1 on high findings
- [ ] Empty/no-executable-gates `hyodo check` exits 2 (not false green)
- [ ] Outside a HyoDo checkout, `check` uses `.hyodo/gates.toml` (BYOG) when present;
      otherwise it falls back to the same bounded sampled syntax gates as `--general`
- [ ] Sampled checks preserve scope and limitations in normal, `--json`, and `--quiet`
      output; failed gates exit 1, executed gates all passing exit 0, and neither
      outcome claims full-project validation
- [ ] Sdist ships only the public `hyodo` package

### CI and smoke (GitHub Actions)

- [ ] `.github/workflows/ci.yml` public gates (Truth / Goodness / Beauty)
- [ ] Public `tests/` pytest is a **release blocker** (not `continue-on-error`)
- [ ] `.github/workflows/smoke.yml` build + twine + wheel + CLI + empty-check exit 2
- [ ] Latest `main` CI run is green (measure before tag)
- [ ] Latest `main` smoke run is green (measure before tag)

## Release steps (after green CI + smoke on main)

1. Confirm Actions are enabled and latest main runs are green.

2. Create and locally verify the synchronized release tag. New release tags are
   immutable, annotated, and signed; do not retag an existing version:

   ```bash
   VERSION="$(tr -d '[:space:]' < VERSION)"
   git tag -s "v$VERSION" -m "HyoDo v$VERSION"
   git tag -v "v$VERSION"
   git push origin "v$VERSION"
   ```

   The signing identity must be associated with the GitHub account so GitHub
   displays the annotated tag as **Verified**. The publish workflow independently
   checks the GitHub tag object and refuses lightweight, unsigned, invalid, nested,
   or unexpectedly-targeted tags. Tag push alone does not publish to PyPI.

3. Create GitHub Release `v$VERSION` as a **draft** and add reviewed notes from
   the matching `CHANGELOG.md` section. Do not publish the draft yet.

4. Run **HyoDo Release Evidence** for `v$VERSION`.

   - The workflow re-verifies the exact signed tag before generating evidence.
   - It generates the CycloneDX SBOM plus portable SHA-256 receipt from that tag.
   - It attaches assets only while the release is still a draft; existing complete
     assets are verified without replacement, and partial evidence fails closed.
   - It downloads the durable assets and verifies byte equality plus the checksum.
   - A successful run intentionally leaves the release in draft state.

   This draft-first sequence remains compatible with GitHub immutable releases,
   which do not allow assets to be added or replaced after publication.

5. **Publish the draft GitHub Release manually** after the evidence run is green.
   The human publication event is intentional: Actions performed with the repository
   `GITHUB_TOKEN` do not recursively trigger ordinary downstream workflows.

6. The `release: published` event starts **PyPI Trusted Publishing** automatically.

   - The build job re-verifies the signed tag and main ancestry.
   - It requires the published GitHub Release to contain both durable SBOM assets.
   - It downloads the assets and checks the SHA-256 receipt before building.
   - PyPI publication uses OIDC only; no long-lived token is stored.
   - The post-publish job verifies provenance and an install smoke test.
   - Manual `workflow_dispatch` is recovery-only and enforces the same Release gate.

7. Demo recording uses `docs/DEMO_READY_CHECKLIST.md` **after** this checklist is green.

## Write the receipt down

The chain above is not finished until the release note says what was measured.

```bash
python -m scripts.release.verify_release_chain <version>          # write it
python -m scripts.release.verify_release_chain <version> --check  # drift only
```

This reads each step back off git, GitHub and PyPI and rewrites
`docs/releases/<version>.md`'s receipt with the identifier behind every
`OBSERVED` line. A step it cannot tie to this version stays `UNOBSERVED`
rather than borrowing another release's run id.

This step is the one that was missing. Six releases were reconciled by hand
and two were not, which is how 4.19.1 shipped a receipt claiming that none of
a chain it had fully completed had happened.

## Keep published baseline and release target separate

`ROADMAP.md` carries two different truths: the latest version users can actually
install, and the version the source tree is preparing. A release candidate must
not rewrite the first fact before the tag, Release, PyPI provenance, and install
receipt exist.

```bash
python -m scripts.release.check_roadmap_sync
```

During release preparation:

- keep `Current public baseline` at the latest actually published version;
- update `Current release target` to match `VERSION`;
- add a `### <version>` candidate entry for that target.

After publication is measured, advance `Current public baseline` in the receipt
reconciliation change. The check fails closed if either required sentence is
missing, if the release target differs from `VERSION`, if its release entry is
missing, or if the public baseline is somehow newer than the target.

It also fails closed when `ROADMAP.md` calls a version published while
`docs/releases/<version>.md` does not record `Release published` and
`PyPI publish` as `OBSERVED` with evidence. Those lines are written by
`scripts.release.verify_release_chain`. `plan_release` reports the same gap as
`roadmap_publication_evidence`. The check reads exactly two phrasings, case
insensitively:

- every `<version> is the latest published release` sentence; and
- the `<version> is the current release target` sentence, up to its first
  period in the same paragraph (`e.g.` and `i.e.` do not end it), when it
  contains the word `published`. Only `not published`, `not yet published`,
  `has not (yet) been published`, `never published` and `isn't published` are
  read as negatives. A target sentence with no period in its paragraph fails.

Other ways of saying "published" are not detected, and `README.md`,
`CHANGELOG.md`, `docs/CURRENT_STATE.md` and the site pages are not checked.
`prepare_release` writes the target as `not yet published` and re-wraps it to
80 columns, the markdownlint line length CI applies to `ROADMAP.md`.

## Decision log

| Date | Version | Decision |
|------|---------|----------|
| 2026-05 | 3.1.0 | Tag/Release existed; later main advanced past that snapshot |
| 2026-07-16 | 3.1.4 | GitHub release published; PyPI intentionally separate at the time |
| 2026-07-16 | 3.1.5 | Pre-demo surface polish; later PyPI 3.1.5 published |
| 2026-07-16 | 3.1.6 | Truth Patch on GitHub + tag `v3.1.6` + PyPI 3.1.6 (false-green gates removed) |
| 2026-07-16 | 3.1.7 | format gate + safe scan exit 2 + path-stable tests; tag/PyPI 3.1.7 |
| 2026-07-16 | 3.1.8 | Supply-chain seal: Trusted Publishing workflow + provenance verify path |
| 2026-07-19 | 3.2.0 | safe --json + check honesty hardening; SBOM exception split |
| 2026-07-20 | 3.2.1 | Pyright interpreter pin for venv import stability |
| 2026-07-20 | 3.3.0 | Philosophy V6: `hyo` restored; `loyalty` deprecated until 4.0.0 |
| 2026-07-20 | 4.0.0 | Philosophy V6 complete: legacy approval surfaces removed |
| 2026-07-20 | 4.0.1 | Score honesty: required pillars, flag conflicts, safe path/line |
| 2026-09-03 | 4.11.0 | MCP access ledger + agent-rules opt-in (M4 complete, Issue #95) |
| 2026-09-03 | 4.10.0 | `hyodo mcp doctor` diagnostic command (M4 slice 1) |
| 2026-09-03 | 4.9.0 | MCP v1/v2 dual-major compatibility + v1 CI gate; twine>=7 fix |

Release readiness is **measured green when**: local verification passes, main CI and smoke are green,
the verified tag has durable release SBOM evidence, the GitHub Release is published, and any PyPI
claim has Trusted Publishing success with non-null provenance.
