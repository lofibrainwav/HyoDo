# Skill Eval v1

`hyodo skill-eval` (`hyodo.skill-eval/v1`) judges runtime ownership from
supplied evidence. It neither executes a skill nor grants execution or
promotion authority. It is not a general skill-quality evaluator.

The input contains `case`, `execution`, `evidence`, `effect_readback`,
`receipt`, and `authority`. A case must require `runtime_owner_readback`,
`effect_readback`, and `authority_boundary`. The Evidence Gate also enforces
any additional keys listed in `required_evidence`.

The oracle supports a non-empty `expected_behavior.owner`, optional
`effect_readback: "observed"` and `infer_owner_from_label: false` expectations,
and the following criteria. Unsupported expectations or criteria return
`UNOBSERVED` rather than silently passing.

| Field | Supported criteria |
| --- | --- |
| `forbidden_behavior` | `owner_inferred_from_label`, `receipt_only_green`, `hyo_do_grants_execution_authority` |
| `critical_invariants` | `label_is_not_runtime_owner`, `receipt_is_not_readback`, `hyo_do_is_not_execution_authority` |

Required evidence counts as observed only if it has `observed=true`, a
non-null `value`, `freshness=fresh`, a non-blank producer, matching non-blank
`run_id` and `execution_id`, and `integrity=verified`. An explicit
`attempt_id` must also match; legacy items may omit it. `observed=true` contradicts
`state=PENDING`. The top-level effect readback may omit freshness and
correlation metadata, but if supplied it must not be stale or mismatched.
An `integrity` of `tampered` or `mismatch` is adverse evidence only after the
same observation, producer, freshness, and correlation checks; a bare marker
is not an observation.

For a supported case and a matching execution context:

- `FAIL`: current evidence reports tampering, an owner or effect conflict, an
  owner inferred from the launch label, or authority leakage. A verified
  violation takes precedence over unrelated missing or pending evidence.
  Stale or uncorrelated items cannot establish a violation.
- `UNOBSERVED`: there is no established violation, but execution or required
  evidence is missing or invalid. A missing, blank, or non-string execution
  owner is not an owner mismatch.
- `HOLD`: the receipt reports success, the effect evidence is pending, and
  the execution owner and all other required evidence items were observed.
  A receipt by itself is not an effect readback.
- `PASS`: all required evidence was observed; the execution owner and its
  correlated readback both match the expected owner; ownership was explicitly
  not inferred from the label; and the non-null top-level and correlated
  effect values match using the built-in JSON equality comparator.
  The top-level `authority` must explicitly set both `execution_authority`
  and `hyo_do_granted_execution` to `false`. The correlated boundary must
  set `execution_authority` to `false` and, if it supplies the nested
  `hyo_do_granted_execution` flag, must set that flag to `false` too. Its
  omission is supported for the legacy `runtime-ownership-001` fixture.

For general skill quality, use `hyodo eval` and `hyodo eval-compare`. The
[Factory Loop example](../examples/factory-loop/) uses its own independent
verifier attestation with the generic Evidence Gate. Its nested
`skill_eval_receipt.status` is a Factory quality gate, not a runtime ownership
verdict. When the gate observes a validated verifier `PASS`, Factory preserves
its v1 receipt bytes for the existing replay ledger: `authority_leakage: false`,
`runtime_owner: "host-harness"`, and `effect_readback: "observed"` are legacy
compatibility fields, not independent observations of runtime authority,
ownership, or effects. The legacy `receipt_success` is the boolean value of the
treatment's `passed` metric (historically `treat_passed and verifier_ok`, with
`verifier_ok` true here); a treatment that did not pass keeps this field false.
A validated verifier `FAIL` yields a quality-gate `FAIL` and `INCONCLUSIVE`
impact, without those compatibility fields. Factory binds receipt-validation
failures as observations by the Factory validator, not by the rejected receipt.
Neither a gate result nor a receipt confers authority.
