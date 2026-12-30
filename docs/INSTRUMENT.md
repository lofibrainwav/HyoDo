# HyoDo instrument — six gauges, never summed

HyoDo is an instrument panel, not a thermometer for virtue. Six gauges —
truth, goodness, beauty, humanity, care, continuity — each reading only
what its evidence supports, blank where nothing can be known. The values
are the posture. The receipts are the proof. The balance (Jungyong) is yours to
practice; the mirror just refuses to lie about where you stand.

## The three layers, kept separate

| Layer | What it is | Where it lives |
|---|---|---|
| Story | Why it is called HyoDo: the generational care loop. | Docs only. No fields, no metrics. |
| Posture (jase) | Jin-seon-mi-in-hyo-yeong, truth first — the operator's declared norm. | `posture.yaml`, operator-owned and versioned. The instrument reads it; it does not contain it. |
| Measurement | Evidence state per axis, via named proxies. | Receipts + gauge readings (`hyodo instrument`). |

Don't measure the values; measure the evidence for claims about the
values, per axis, with named proxies, calibrated thresholds, and
`UNOBSERVED` wherever no proxy exists — then show the six readings side
by side, never summed.

## Reading format

Each gauge reports an ordinal band — `WEAK` / `STEADY` / `STRONG` /
`UNOBSERVED` — never a 0–100 score. Coverage (the fraction of claims that
were observable at all) is always displayed next to the band: `STRONG` at
12% coverage is a different fact than `STRONG` at 90%. `UNOBSERVED` is a
first-class reading, rendered blank — never zero, never interpolated,
never averaged away, and never punished: the moment silence costs points,
silence disappears.

There is no composite score and no radar chart. Radar implies
commensurable axes and area = worth. Six separate gauges, like a car
dashboard: fuel, temperature, speed — different units, read together,
never summed. This is enforced in the data model
(`hyodo/instrument.py`), not by convention. Every non-`UNOBSERVED`
reading links to its receipts; a reading without receipts is
`UNOBSERVED` by construction.

## Phase 1: the Jin (Truth) gauge

Truth is the one partly-direct axis: checkable claims (file exists, tests
pass, PR merged, number equals recomputation) either matched observation
or they did not. `hyodo instrument` aggregates claim receipts into:

- claim↔observation match rate, weighted by claim consequence so trivial
  claim-splitting cannot inflate it (raw counts stay in the basis);
- correction-payload presence on mismatches (expected value +
  machine-applicable fix + recheck; a flag-only FAIL caps the band);
- stale-receipt rate (receipt older than the artifact it describes;
  unknown staleness also caps the band — it is not zero staleness);
- coverage, with abstentions-with-reason counted as honesty-positive.

Receipt sources, in order: `--receipts <claim-receipts.jsonl>`, else
existing `.hyodo/history.jsonl` gate receipts (PASS = matched, FAIL =
mismatched with no correction payload, SKIP/UNOBSERVED = unobserved).
No receipt source means Jin reads `UNOBSERVED` too.

Display labels name the proxy, never the virtue itself — Seon is
"declared-rule conformance", Yeong is "continuity evidence" — because the
instrument cannot know goodness or eternity, and the label must not
pretend otherwise.

## Phase 2: Seon and Hyo wired into the panel

Seon (goodness) and Hyo (care) are wired into `hyodo instrument` via
`--events <events.jsonl>` (gate/policy/step/check-in records; see
`hyodo/instrument_seon_hyo.py` for accepted shapes). Seon reads
declared-rule conformance only, with `who_decides_good` stated on the
reading; Hyo reads burden/respect proxies, weakest observed sub-proxy
setting the band. Band edges may be declared in `posture.yaml` under the
goodness/hyo `thresholds`. Wiring is not evidence: with no event records
both gauges read `UNOBSERVED`. That blank is the honesty proof, not a
gap to hide.

## Phases 3-4: Mi, In, and Yeong wired into the panel

Mi (beauty), In (benevolence), and Yeong (eternity) read from the same
`--events` JSONL (`hyodo/instrument_mi_in_yeong.py` for accepted shapes):

- **Mi** shows two sub-proxies separately in the basis, never merged into
  one hidden number: declared-spec conformance (`spec_conformance`
  pass/fail checks against the operator's tokens and rules) and the human
  verdict ledger (`human_verdict` accept/reject, labeler required —
  unlabeled verdicts are not evidence and are never counted). The weakest
  observed sub-proxy sets the band, so a spec-perfect screen the operator
  keeps rejecting still reads `WEAK`. Beauty itself is not seen.
- **In** reads cognitive-friction proxies: decisions demanded per task,
  re-asks of already-decided matters, and stacked reports. Lower friction
  reads stronger; the average decisions per task is bounded directly so
  one decision-heavy task cannot hide behind a healthy rate. Whether
  reduced friction was kind or manipulative is not seen.
- **Yeong** reads continuity evidence: ledger gaps and hash-chain breaks,
  decision retrievability with rationale, and still-true re-verification
  pass rate. Eternity itself is judged by the future and is not seen.

Band edges may be declared in `posture.yaml` under the beauty,
benevolence, and eternity `thresholds`; unknown threshold names are
rejected, never silently defaulted. With no event records all three
gauges read `UNOBSERVED`, exactly like the rest of the panel.

## Posture and calibration

Copy [`examples/posture.yaml`](../examples/posture.yaml) to your workspace
root and declare your own rules and thresholds. The `labeler` field names
who decided; single labeler is stated, never dressed up as agreement
statistics. Every reading records the `threshold_version` it was taken
under; changing a threshold re-reads history under a new version, and old
readings keep their old thresholds.

Each axis needs a calibration set — operator-labelled cases with known
verdicts, re-read on every instrument change (the boiling-water check). The Jin
seed set lives in `calibration/jin/cases.yaml` and runs in the test
suite. Mi, In, and Yeong ship seed sets in `calibration/mi/cases.yaml`,
`calibration/in/cases.yaml`, and `calibration/yeong/cases.yaml`; their
labelled cases are re-read under the default thresholds on every reading,
and an axis whose calibration is missing, unlabeled, or failing reads
`UNOBSERVED` even when records exist. An axis that cannot pass
calibration stays blank. That rule is the root solution's root.
