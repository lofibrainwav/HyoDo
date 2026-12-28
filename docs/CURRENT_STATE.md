# HyoDo current state

Public release readback: 2026-12-27 UTC (PyPI JSON `info.version`, GitHub Release).
Runtime capability matrix below: measured 2026-09-13 PT, before 4.19.6.

This file separates shipped product capability from live/runtime observation. Exact
revision identity belongs in the signed release, CI receipt, or runtime identity
receipt rather than in this self-referential page.

- Canonical source branch: `main`
- Latest public package on PyPI: HyoDo `5.0.0` (verified 2026-12-27 UTC).
- Recorded closed release chain: HyoDo `5.0.0` (9/9 observed).
- Public release chain: CLOSED — signed tag, GitHub Release + SBOM, PyPI
  attestations present, and install smoke observed in
  [`releases/5.0.0.md`](./releases/5.0.0.md). The attestation signatures were
  checked separately; the same page records that check.
- Phase 0: CLOSED; Evidence Pack v1 remains sealed with named residuals.
- HyoDo product status: the recorded 5.0.0 release is closed. Feature development is frozen. Research and
  integration have separate evidence and promotion criteria; they do not
  silently reopen the sealed public artifact. Live-host and orchestration
  experiments remain downstream integration/research work.

The public-product/consumer ownership and status-separation contract is in
[`PRODUCT_BOUNDARY.md`](./PRODUCT_BOUNDARY.md). Consumer processes, tests,
branches, approval services, and worktrees do not become HyoDo product
status. HyoDo does not approve a consumer's merges or deployments.

## 4.22.x to 5.0.x releases

Each line points to the repository release note, which owns the receipt.

| Release | Summary | Release-chain receipt |
| --- | --- | --- |
| 5.0.0 | Cursor native responses exit 0, so that Cursor reads the decision; wider dangerous-command warnings that keep every existing block; a new backup before each change to a host configuration file. Host enforcement was not checked on a running Cursor or Codex | 9/9 OBSERVED, [release receipt](./releases/5.0.0.md) |
| 4.24.3 | Skill Eval v1 runtime-ownership evidence checks and Factory receipt compatibility | 9/9 OBSERVED, [release receipt](./releases/4.24.3.md) |
| 4.24.2 | Maintenance patch: CodeQL CORS taint fix and advisory link, linear-time `tarjan_scc`, Factory single-term routing precision floor, and `filelock` 30-CVE lockfile upgrade | 9/9 OBSERVED, [release receipt](./releases/4.24.2.md) |
| 4.24.1 | Claude legacy hook warning and Codex native input error diagnostics | 9/9 OBSERVED, [release receipt](./releases/4.24.1.md) |
| 4.24.0 | Codex native hook response exits 0 so a deny blocks; `connect claude-code` writes `onFailure: "block"` (existing installs must re-run it); gate timeout is `UNOBSERVED`; checks observe without writing to or running the target; host enforcement limits documented | 9/9 OBSERVED, [`releases/4.24.0.md`](./releases/4.24.0.md) |
| 4.23.0 | `friction score --receipt` binds a human-friction reading to its land receipt; `connect claude-code` states the hook is a signal, not a sandbox; dependency refresh | 9/9 OBSERVED, [`releases/4.23.0.md`](./releases/4.23.0.md) |
| 4.22.10 | Factory quickstart link pinned to the release tag in package metadata; description-link check on both built archives before upload. No runtime change from 4.22.9 | 9/9 OBSERVED, [`releases/4.22.10.md`](./releases/4.22.10.md) |
| 4.22.9 | Eternity receipt bound to the JSONL row of the current run | Published; post-publish readback FAILED, chain not closed, [`releases/4.22.9.md`](./releases/4.22.9.md) |
| 4.22.8 | ANSI-free `--json`, bounded gate failure evidence, descriptor-pinned MCP `runtime_commit` | 9/9 OBSERVED, [`releases/4.22.8.md`](./releases/4.22.8.md) |
| 4.22.7 | Lens evidence instrument, target and time binding | 9/9 OBSERVED, [`releases/4.22.7.md`](./releases/4.22.7.md) |
| 4.22.6 | Exact-byte eval evidence, fail-closed changing-file inspect and paired eval comparison | 9/9 OBSERVED, [`releases/4.22.6.md`](./releases/4.22.6.md) |
| 4.22.5 | Oversized-file scan coverage, host gate trust commands, factory-example evidence/authority corrections | 9/9 OBSERVED, [`releases/4.22.5.md`](./releases/4.22.5.md) |
| 4.22.4 | Fail-closed safety coverage, read-only handoff evidence checker, human-side friction scoring, MCP reader root contract, dependency refresh | 9/9 OBSERVED, [`releases/4.22.4.md`](./releases/4.22.4.md) |
| 4.22.3 | Checkout-relative gate executables probed under the target root (#543, #544) | 9/9 OBSERVED, [`releases/4.22.3.md`](./releases/4.22.3.md) |
| 4.22.2 | Code-linked `hyodo check` evidence; a tree changed during measurement returns `UNOBSERVED` (#539) | UNOBSERVED in the repository note, [`releases/4.22.2.md`](./releases/4.22.2.md) |
| 4.22.1 | Actionable error surfaces and version wording, no machine-semantics change (#516, #508, #532) | 9/9 OBSERVED, [`releases/4.22.1.md`](./releases/4.22.1.md) |
| 4.22.0 | BYOG prompt-control sanitization, approval revocation, host-supplied dashboard Promise observation (#517, #518) | 9/9 OBSERVED, [`releases/4.22.0.md`](./releases/4.22.0.md) |

## 4.21.11 release

4.21.11 carries #506 at immutable tag target
`230bf26ecbf542e60754457a69e1733317651ced`: unknown `policy.toml` keys now fail
closed through the existing `policy_invalid` / `UNOBSERVED` path instead of
being ignored. Valid `hyodo.policy/v1` files keep the same semantics. Its
release chain is measured 9/9 OBSERVED in
[`releases/4.21.11.md`](./releases/4.21.11.md), including PyPI OIDC provenance
and install smoke.

## 4.21.10 release

4.21.10 carries the native hook root fix from #501 at immutable tag target
`b3d8da5b32aefcb553da3414c69177fbad30d347`. Its release chain is measured
9/9 OBSERVED in [`releases/4.21.10.md`](./releases/4.21.10.md), including
PyPI OIDC provenance and install smoke. #506 merged later and is not part of
4.21.10.

## 4.21.9 release

4.21.9 publishes the provenance classification fix from #488: an unreadable
source subtree is `SOURCE_UNOBSERVED` / `UNOBSERVED` with `green_allowed=false`,
not `SELF_OTHER_CHECKOUT` / `MISMATCH`. #487 is test-only fixture hardening; it
adds no new HyoDo Core capability. Its release chain is measured 9/9 OBSERVED in
[`releases/4.21.9.md`](./releases/4.21.9.md).

## 4.21.8 release

4.21.8 publishes the evidence/judgment boundary: gate-to-virtue attribution
stays inside `hyodo.dashboard-evidence/v2`, `hyodo.lens-evidence/v1` reports
lens state with `authority: UNOBSERVED`, and legacy score derivation is
compatibility only. It adds no new HyoDo Core capability. Its release chain is
measured 9/9 OBSERVED in [`releases/4.21.8.md`](./releases/4.21.8.md).

## 4.21.7 security release

4.21.7 is security-only: no new capability. Operator authority state -- BYOG
gate approvals, policy trust grants, MCP pairing records, scan-exception
approvals, and ledger origin anchors -- moves out of the checkout into
per-user state bound to the workspace path. Same-named files inside a
checkout carry no authority. `hyodo safe` no longer reports `PASS` when it
observed no files, and a sampled `hyodo check` reports
`project_coverage: SAMPLED` with `complete: false`. A hostile-clone gauntlet
against the built wheel is a required release gate. See
[`SECURITY.md`](../SECURITY.md#authority-state-lives-outside-the-checkout).
Its release chain is measured 9/9 OBSERVED in
[`releases/4.21.7.md`](./releases/4.21.7.md).

4.21.6 is an immutable GitHub Release whose PyPI publication was stopped at
the environment-approval step. It is left in place as a superseded release;
it is not hidden, retagged, or rewritten.

## 4.21.3 release update

HyoDo 4.21.3 publishes the 4.21.2 verification-plumbing honesty patch together
with the publication-order fix from #463 through the corrected release pipeline.
The pipeline now owns publication as a strictly linear state chain and refuses
wrong-order publication before SBOM evidence. The measured 9-step release chain
is OBSERVED in [`releases/4.21.3.md`](./releases/4.21.3.md). HyoDo 4.21.2 remains
an incomplete immutable historical release and is not republished or retagged.

## 4.20.2 release update

HyoDo 4.20.2 publishes the lens-reconciliation correctness fix from #441:
tool names, metadata tags, and an `output_digest` alone are not treated as
measured lens semantics. The frozen 9,621-event reconciliation therefore keeps
unsupported semantics visible rather than promoting compatibility placement to
evidence. The measured release chain is recorded in
[`releases/4.20.2.md`](./releases/4.20.2.md), and the reconciliation receipt is
[`reconciliation receipt`](research/EVIDENCE_RECONCILIATION_2026-09-20.md).

Graph v2, bounded host-supplied requirement comparison, and the prior release
capabilities remain available. Natural-language intent extraction and
separately stored occurrence, observation, and recording timestamps are not
implemented. Fresh Codex or Cursor host observations remain deployment-specific;
the matrix below is historical.

## Runtime capability snapshot (2026-09-13 PT)

| Capability | Public 4.19.5 at snapshot | Main / measured state at snapshot |
| --- | --- | --- |
| gates, policy, event ledger | SHIPPED | SHIPPED |
| local Friction Contribution | SHIPPED | SHIPPED; no collector/uploader |
| MCP stdio, loopback, private Tailscale | SHIPPED | SHIPPED |
| canonical runtime identity v1 | SHIPPED | SHIPPED; `/api/identity` + receipt contract, reference-host consumer merged |
| MCP access-audit readback | SHIPPED | SHIPPED; operation outcome and `audit.state` are separate, audit loss is fail-visible |
| release-note drift verifier | SHIPPED | SHIPPED; repository notes are canonical, remote-unavailable is UNOBSERVED, mutation is explicit + readback verified |
| Codex host adapter | SHIPPED | SHIPPED; fresh canonical live canary remains UNOBSERVED |
| Codex output digest / causal parent / model provenance | SHIPPED | SHIPPED; historically observed, fresh canonical host receipt remains separate evidence |
| Cursor host adapter | SHIPPED | SHIPPED; fresh live callback remains UNOBSERVED |
| orchestration observation ingest | SHIPPED | SHIPPED |
| Graph v2 multi-parent runtime | SHIPPED | SHIPPED; deterministic multi-parent read/normalize/export/viewer + Tarjan SCC with v1 compatibility |
| Information Flow Attestation v0 | SHIPPED | SHIPPED observer-only; privacy lineage stays separate and non-authoritative |
| Adaptive support-allocation experiments | RESEARCH | Downstream research / shadow only |
| public remote MCP | CONTRACT ONLY | CONTRACT ONLY / UNOBSERVED |
| friction collector/uploader | NOT BUILT | NOT BUILT |

## Ownership invariant

- The integrating host executes and orchestrates.
- Host authorization policy owns execution authority.
- Evidence Gate judges completion evidence.
- Downstream research may make non-authoritative shadow recommendations.
- HyoDo observes, records, validates, attests and measures.

Capability existence is not run usage. Missing evidence is not green. Research is not shipped capability evidence.

## Maintenance boundary

The runtime matrix above compares public 4.19.5 with the source state measured
on 2026-09-13; it is a historical snapshot, not a fresh runtime readback for
4.22.5 or any later release. Release-chain receipts are recorded separately above. Do not
infer runtime identity from this page alone; use the signed release, CI receipt,
or runtime identity receipt. Fresh
Codex/Cursor host observations,
QMD/Neo4j closed-loop memory, and matched support-allocation/host shadow experiments are
downstream integration/research work and must not silently reopen HyoDo product
authority or rewrite sealed release evidence.
