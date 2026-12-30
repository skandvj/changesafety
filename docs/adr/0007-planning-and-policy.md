# ADR 0007: Planning, approval, and verdicts

**Problem.** A manifest inside the repository can weaken its own requirements.

**Decision.** Authority lives in an approval file outside the repository. It
binds the repository's root commits, exact check-definition digests, the full
suite, retirements, and no-check rules. The plan ID is the SHA-256 of the
canonical plan. `verify` rebuilds the plan and refuses if the ID changed.

Specific rules:
- Any change to a required check other than its label, added prerequisites, or
  becoming required needs approval.
- Removed declared dependencies and changes to global sections, policy, or the
  full suite need approval by digest.
- Prerequisites of a required check are required.
- Paths named in executor arguments count as inputs.
- Only `component_without_checks` can be discharged by fallback, and only when
  the full suite shows passing cases under each covering check's paths. There
  is no general gap waiver.
- Shadow is the default. `selected` mode must be set in the approval file.

**Alternatives.** Per-commit approval (too much friction). Storing approvals
in the repository (self-approval). Trusting a stored plan (revocation ignored).

**Trade-offs.** Rebuilding doubles analysis cost. Strict downgrade rules make
routine manifest edits need sign-off.

**Failure modes.** Root commits identify a lineage, so a fork shares them.
`protected_ref` trusts local refs.

**Validation.** `tests/e2e/test_verification_acceptance.py` and an exhaustive pairwise
precedence test.
