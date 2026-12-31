# ADR 001 — Residency Verification Workflow (F5)

## Context
Citizens must be residents of the municipality whose budget they vote on and
contribute to. Previously any self-registered `COOP_MEMBER` could vote simply
by choosing a municipality at registration, with no identity or residency
check and no audit trail.

## Decision
- Self-registration requires a `national_id` field that is **write-only** and
  is never persisted in clear text. The server normalises the value and stores
  only an HMAC-SHA256 (`RESIDENCY_ID_HMAC_SECRET`, fail-closed if missing or a
  placeholder) in `StakeholderUser.national_id_hmac` (unique).
- New accounts start with `residency_status = PENDING`.
- Only a `REGIONAL_AUDITOR` of the **same municipality** or a `NATIONAL_ADMIN`
  may transition residency (`POST /api/v1/residency/<user_id>/verify/`),
  enforced by `policies.can_verify_residency`. Self-verification is refused.
- Every transition appends a `ResidencyVerificationAudit` row (`from_status`,
  `to_status`, `actor`, `reason`, `created_at`).
- Voting (`api_voting.proposal_vote` and `QuadraticVote.clean`) and
  `Contribution.clean` require `residency_status == VERIFIED`; `PENDING` or
  `REJECTED` citizens receive HTTP 403 / validation errors.
- Sensitive endpoints are rate limited (`throttles.py`: login, registration,
  agent, audio upload). Voice uploads enforce extension, MIME allowlist and a
  5 MiB size cap.
- The explicit demo seed command marks demo citizens `VERIFIED` so sample
  flows remain usable; real self-registrations are not pre-verified.

## Consequences
- Duplicate identities are rejected by a unique HMAC constraint, including
  concurrent registration races (IntegrityError handled as validation error).
- Losing `RESIDENCY_ID_HMAC_SECRET` prevents new registrations/duplicate checks
  until restored; existing rows remain as opaque hashes.
- Auditor-level residency checks are still human attestations; this ADR does
  not claim integration with a government identity registry.
