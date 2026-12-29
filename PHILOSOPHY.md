# HyoDo philosophy (short)

HyoDo turns AI-assisted changes into an inspectable quality loop. Public
language is English. Scores are **review signals**, not automatic approval.

Philosophy branding is intentional. Every public label pairs with a
**technical meaning** so operators never re-translate under pressure.

## The name: hyodo, a loop of care

hyodo is often translated as "filial devotion," but the closer word is
care — maeum-sseum, looking after someone. My father spent his life
serving our family. Now that he is older and weaker, it is my turn to
call, to check in, to look after him — the way I watched him look after
my grandfather. My son sees that, and one day he will do the same. That
is the loop: care received, care returned, across generations.

HyoDo is the hope that an agent can enter that loop too — truly
understanding what a person intends, and caring for them that way. For that,
truth has to come first. Without truth, goodness, beauty, humanity, care,
and continuity all collapse; an agent that says "done" when it is not done
cannot be trusted with anyone.

Jin-seon-mi-in-hyo-yeong — truth, goodness, beauty, humanity, care,
eternity — is a posture I built for that purpose: a mirror an agent can
check itself against, how it stands and how it knows itself. It is not a
moral judge. It is how the agent keeps its word.

That also bounds what HyoDo itself claims. It is closer to a flight
recorder than a thermometer: it does not measure goodness, beauty, or
eternity directly, and it does not directly measure an agent's weak spots
either. It records the state of the evidence, the proxies it discloses, and,
honestly, what remains `UNOBSERVED`. The posture — the mirror — is a
separate layer from the receipts. Jungyong, the mean, is practiced, not scored.

## Philosophy version

- **Philosophy:** V6 (Hyo supersedes one-sided Loyalty).
- **Legacy CLI display name:** HyoDo Integrity Score.
- **Legacy command labels:** Six-Virtue Model; Trinity Gates subset.
- **Current implementation status:** the score command retains an older
  five-input geometric-mean method for compatibility. The replacement
  per-axis evaluator is not yet implemented as a general public API.
- The older five-input method is retained only for compatibility; it is not a
  separate philosophy or HyoDo's current score direction.

The `loyalty=` alias was removed in 4.0.0. Legacy
`calculate_trinity_score()` stays frozen for historical reproducibility.

The canonical six-virtue contract is defined in
[`hyodo/virtues.py`](./hyodo/virtues.py). The six virtues are independent
measurement axes; a computed aggregate is not a virtue.

The canonical continuous-improvement path, including Goal formation, six-axis
observation, closure, and Lesson Candidate → Muscle Memory promotion, is
defined in [`docs/CORE_LOOP.md`](./docs/CORE_LOOP.md). HyoDo is the whole loop;
孝 is one of its six evidence lenses.

## Pillar map

| Pillar | KO / Hanja | Technical meaning | Evidence |
| --- | --- | --- | --- |
| Truth | 진 / 眞 | Technical correctness | Tests, typing, static checks |
| Goodness | 선 / 善 | Safety and stability | Safety findings and coverage |
| Beauty | 미 / 美 | Clarity | Lint and format |
| Benevolence | 인 / 仁 | Public usability | API and onboarding |
| Hyo | 효 / 孝 | Consent + context + privacy | Policy + host/access ledger |
| Eternity / Yeong | 영 / 永 | Continuity and persistence | History ledger |

The philosophical scope of Benevolence (仁) includes other-awareness,
relationship awareness, and sensitivity to participants, roles, and context.
Its current measurable proxy is narrower: public usability, API/onboarding
clarity, and user-facing failure visibility. Public usability is one proxy for
仁, not 仁 itself.

Hyo (孝) expresses a practical human-centered principle: technology should
carry its share of the burden, respect choice and consent, and preserve
protective friction when it prevents harm. Current proxies include consent,
context alignment, privacy/data protection, and observed friction or
intervention signals. These proxies do not measure total human cost, and HyoDo
does not define a calibrated friction score.

```text
MeasuredProxy_仁 ⊂ Scope_仁
MeasuredProxy_孝 ⊂ Scope_孝
```

Neither proxy is authority. Both remain review signals with explicit
`OBSERVED` / `PARTIAL` / `UNOBSERVED` state.

### Two measurement kinds

1. **Command gates (Truth / Goodness / Beauty)** — tools the project
   already owns. With 4.2+, `hyodo init` absorbs them into
   `.hyodo/gates.toml` (Bring-Your-Own-Gates).
2. **Native collectors (Benevolence / Hyo / Yeong)** — never replaced by
   a shell command. Unavailable → `Not measured`.

AST (Benevolence / Hyo) covers public docstrings, CLI help, message-less
`raise`, mutating flags defaulting off, outbound imports, and non-loopback
binds. Yeong uses append-only `.hyodo/history.jsonl` and counts all-PASS
on **executed** gates only (skips never fake green).

## Evaluation and legacy compatibility

HyoDo does not turn its six reference virtues directly into one canonical
score. The reference model keeps an evaluation's value, confidence, evidence,
context, and observation state distinct; the current public package does not
yet implement a general per-axis evaluator. Missing evidence remains
`UNOBSERVED`; it is not converted into a numeric zero or one. That means there
is not enough evidence to say whether a check passed or failed; it is neither a
pass nor a failure.

The current command still accepts five inputs and combines them with a
geometric mean. It floors a zero input for historical compatibility and
scales the result to its legacy score range. This older calculation is kept
only for compatibility; its `S_eternity` is not the
`Eternity` virtue.

The older formula uses a **geometric mean**:

- A geometric mean makes all five inputs matter; a low input pulls the result
  down more than an arithmetic mean would.
- This legacy calculation floors a zero input to `1` on its `1–10` scale, so
  its historical score does not represent an observed zero faithfully.

Those mechanics describe only the legacy five-input method. They do not define
HyoDo's current evaluation model.

`--partial` allows missing pillars and adds `SIGNAL_CONFIDENCE_WEAK`. It
does not invent `REVIEW_SIGNAL_STRONG` via silent 1.0 fill-in (4.0.1).

## Operating boundaries

1. Human approval remains required for merge/write authority.
2. Public package is `hyodo/` (Python package + CLI).
3. Tiered model routing is design intent only — no cost guarantee.
4. Prefer CLI + CI proof over vendor-locked demos.
5. Keep philosophy names; always pair with technical meaning in UI/docs.

HyoDo is a public, host-neutral evidence and policy lens. The integrating host
or harness owns orchestration, memory, retrieval, runtime, execution, and final
authority. HyoDo receipts and scores never grant execution authority.

## See also

- [README.md](./README.md)
- [docs/PROVIDER_PROOF.md](./docs/PROVIDER_PROOF.md)
- [docs/EXTERNAL_CLAIM_AUDIT.md](./docs/EXTERNAL_CLAIM_AUDIT.md)
