# Independent Verifier v0.1

`hyodo.independent-verifier/v1` is a read-only attestation about one exact
artifact. It is evidence, not authority. It cannot push, merge, approve, or
authorize.

The verifier receives the canonical checkout, an exact artifact SHA, a
harness-assigned verifier nameplate, and raw verification evidence. It does
not receive a builder verdict or builder confidence. This is the blind first
pass boundary.

## Existing contract and compatibility

The outer v1 schema and its pin are unchanged. Existing callers, including
the Factory companion, may continue to supply opaque evidence such as a diff
observation or a separately checked process receipt. For these callers:

- `PASS` means the exact SHA, clean checkout, verifier identity/session, and
  nonempty evidence satisfied the existing contract.
- `BLOCK` means a contradiction or forbidden authority/builder input was observed.
- `UNOBSERVED` means a required identity, checkout, or evidence fact could not
  be observed.

An opaque evidence object does not establish successful checks. Its existing
contents are preserved, and `verification_observations_unobserved` records this
limit. In particular, a legacy `checks` field or caller-provided boolean does
not become an execution claim.

`isolation_scope` remains `CONTRACT_LEVEL` for every result. Nameplates and
matching hashes do not prove separate operating system processes, sessions,
credentials, or authenticated authorship. The
`process_credential_isolation_unproven` residual remains present.

## Opt in to original check artifacts

A host can supply `evidence.verification` to require the existing
`verify_exact_candidate()` caller to consume original check results. The
optional keyword argument `artifact_root` is selected by the host. Evidence
documents cannot select or override it.

The input is
[`hyodo.verification-observations/v1`](../schemas/verification-observations-v1.schema.json):

```json
{
  "schema_version": "hyodo.verification-observations/v1",
  "exact_artifact_sha": "<full candidate SHA>",
  "checks": [
    {
      "check_id": "unit",
      "source": {
        "path": "unit.json",
        "sha256": "<full SHA-256 of the original unit.json bytes>"
      }
    }
  ]
}
```

The angle-bracket values illustrate fields; a real call must supply complete
lowercase hexadecimal digests. The host owns the required check inventory.
This contract cannot determine whether the host omitted a required check.

Each source file uses
[`hyodo.check-observation/v1`](../schemas/check-observation-v1.schema.json):

| Field | Meaning |
| --- | --- |
| `schema_version` | Exactly `hyodo.check-observation/v1`. |
| `check_id` | Matches its manifest entry; IDs are unique within the manifest. |
| `exact_artifact_sha` | Matches the candidate SHA and evaluator nameplate. |
| `evaluator_nameplate` | Existing agent nameplate with a verifier role; actor, session, host, and repository match the current verifier. Its observation time includes an offset. |
| `provenance.authorship` | Explicit host-reported `HUMAN`, `AI`, `MIXED`, or `UNOBSERVED`. Absence from a modified-file list never implies human authorship. |
| `provenance.baseline` | Relative `path` and full `sha256` of the baseline artifact used by the host, or `UNOBSERVED`. |
| `result.command` | Nonempty argument list identifying the reported check command. HyoDo does not execute it. |
| `result.exit_code` | Integer process result from the host. A boolean or a string is invalid. |
| `result.passed`, `result.failed`, `result.skipped` | Nonnegative integer counts of actual check outcomes reported by the host. Do not invent a passed count from the presence of a file or an exit code. |

The baseline may be a test source file or a host-defined source bundle. The
host records the baseline actually used; HyoDo checks its original bytes
against the supplied hash. Matching a copied baseline does not prove which
code a process executed, that a test is independent, or who authored it.

The host writes original observations only after collecting the relevant
results, retains those originals and baseline artifacts, and hashes the exact
bytes. The verifier reads both artifacts and checks those hashes. This does
not introduce a second runner, approval authority, or operating ledger.

A host calls the existing verifier as follows:

```python
from hyodo.independent_verifier import verify_exact_candidate

attestation = verify_exact_candidate(
    root=candidate_checkout,
    expected_artifact_sha=candidate_sha,
    verifier_nameplate=verifier_nameplate,
    evidence={"verification": observation_manifest},
    artifact_root=host_selected_artifact_directory,
)
```

Choose a dedicated artifact directory containing only the intended evidence.
Do not derive this argument from untrusted report content. Artifact paths must
be relative and cannot contain parent traversal, empty components, control
characters, or backslashes. Reads pin the root descriptor, reject symlinks
including links within the root, accept regular files only, and stop at 1 MiB
per artifact. A manifest contains at most 100 checks. Filesystem support for
descriptor-relative, no-follow reads is required; unavailable safe reads do
not become a pass.

Runtime file and semantic checks go beyond the JSON schemas. In
particular, Python booleans and floating-point representations such as
`0.0` are not accepted as integer outcomes. Duplicate JSON members and
non-finite numbers are rejected.

## Result semantics

A computed `evidence.verification_summary` records per-check digests, reported
authorship, evaluator, host, observation time, verdict, and reasons. Its
scope is always `HOST_REPORTED`. The original `verification` input is
preserved. `verification_summary` is reserved for output; supplying one as
input blocks the attestation without replacing the supplied evidence.
Store complete attestations as receipts; re-evaluate their original
`verification` inputs instead of feeding computed summaries back as input.

| Observed condition | Typed verification result |
| --- | --- |
| Valid matching artifacts, known reported provenance, nonempty successful checks | `PASS` within `HOST_REPORTED`. |
| Nonzero exit code or one or more failed checks | `BLOCK`, including when provenance is also unknown. |
| Empty manifest, no passed checks, or all checks skipped | `UNOBSERVED`. |
| Unknown authorship or baseline, missing artifact, or no host-selected artifact root | `UNOBSERVED`. |
| Wrong field type, malformed JSON, unsupported version, duplicated ID, unsafe path, or mismatched digest/identity/SHA | `BLOCK`. |
| Candidate HEAD changed or checkout is dirty | Existing exact-candidate block remains in force. |

The supplied typed observations can restrict the outer verdict; they cannot
erase an existing candidate or identity failure. A failed check cannot be
downgraded to a request for more information merely because its provenance is
unknown or another check passes.

A typed `PASS` means the supplied host reports have valid structure, match
their source and baseline bytes, bind to this candidate, and report
successful nonempty checks. It does not establish process execution,
authenticated authorship, independent review, required-check completeness,
host enforcement, or deployment. These limits remain visible as
`reported_process_execution_unproven`, `reported_authorship_unproven`,
`required_check_set_host_owned`, and the existing credential-isolation
residual. Human authority remains outside this contract and is recorded by
the host through its existing approval path.


### Read-only Git observation boundary

Candidate observation disables optional Git writes and repository fsmonitor
programs. It reads filter configuration names and tracked attributes without
running conversions. If an executable clean/process filter applies to a tracked
file, or the index contains a gitlink, and nothing is staged, worktree state remains
`UNOBSERVED` rather
than running repository programs or entering a submodule. An unused global
filter does not block an unrelated checkout. A staged change, including the
removal of a submodule, makes the checkout dirty even if a submodule or an active
filter remains. Failed or timed-out metadata reads
also remain unobserved. This is a read-only observation contract, not process
isolation from another actor concurrently changing Git configuration.
