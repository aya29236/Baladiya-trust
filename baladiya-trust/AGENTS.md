# Baladiya-Trust (Track 4) — Agent & Architecture Context

## Project Identity
- **Domain**: Participatory Municipal Budgeting, Quadratic Funding & Geo-Verified Public Works Engine (Tunisia — ISG DS2 2026–2027).
- **4 Stakeholder Roles** (`StakeholderUser.Role`):
  - `COOP_MEMBER`: Citizen submitting proposals, quadratic votes, and geo-tagged milestone inspections.
  - `REGIONAL_AUDITOR`: Municipal auditor verifying proposal deduplication, inspection reports, milestone validations, and human approval gates for their own municipality.
  - `NATIONAL_ADMIN`: Ministry/national administrator authorizing project funding plans, tranche disbursements, and human approval gates.
  - `AGENT_SERVICE`: Autonomous service account used by the gRPC telemetry simulator and LangGraph/FastMCP pipeline.

## Multi-Protocol Architecture Boundaries
- **REST (DRF + SimpleJWT)**: CRUD, auth (`/api/auth/*`), voting, milestone validation, tranche release, Darja voice/text agent trigger (`/api/v1/darja-intent/`), anomaly/commitment queries (`/api/v1/commitment-receipts/`), human decision endpoint (`/api/v1/agent-executions/<thread_id>/decision/`), and n8n boundary webhooks (`/api/v1/external-context/`).
- **GraphQL (Strawberry + DataLoader)**: `/graphql/` and `/api/graphql/` for single-round-trip nested municipal/budget/project/anomaly/commitment-receipt queries without $N+1$ SQL queries.
- **gRPC (`proto3`, Port 50051)**: `protos/baladiya.proto` (`StreamReadings`, `TriggerUrgentAudit`) for high-throughput binary telemetry ingestion (`PROGRESS_LAG`, `LOCATION_OUTLIER`). Never route high-frequency telemetry through n8n. Milestones and audits are scoped to the caller's municipality (except `NATIONAL_ADMIN` for urgent audits).
- **Django Channels (ASGI WebSockets + SSE)**: Real-time push updates for telemetry anomalies and on-chain salted-hash commitment receipts, filtered per user municipality.
- **n8n Boundary Workflows (Port 5678)**: Scheduled open-data ingestion (Open-Meteo weather/works risk) and outbound multi-channel critical alerts. Inbound webhook POSTs must present `X-N8N-Secret` matching `N8N_SHARED_SECRET` (fails closed with `503` when unconfigured).

## Progressive Skill Loading
Load only the relevant `SKILL.md` when executing a specific capability:
1. [Darja Proposal Clusterer Skill](agent/skills/darja-proposal-clusterer/SKILL.md) — `DarjaProposalClustererSkill`
2. [Quadratic Funding Math Skill](agent/skills/quadratic-funding-math/SKILL.md) — `QuadraticFundingMathSkill`
3. [Residency Commitment Skill](agent/skills/residency-commitment/SKILL.md) — `ResidencyCommitmentSkill`

## Safety & Privacy Invariants
- Never write citizen PII, CINs, or raw GPS coordinates (`latitude`, `longitude`) on-chain.
- Never describe `ResidencyCommitmentSkill` or `TuniSovereignLedger.sol` as a zero-knowledge proof system: they are salted SHA-256 hash commitments with deterministic nullifiers, and public payloads must carry `is_zero_knowledge_proof: false`.
- Always enforce `allocated_amount <= budget_cap` and `credits_used <= 100` before anchoring on `TuniSovereignLedger.sol`.
- Never execute financial tranche disbursements automatically from a preview/simulation without auditor milestone validation or policy gate verification.
- Never let a client-supplied field approve a human gate: `human_approved`/`require_human_approval` are server-controlled and only the role-restricted decision endpoint can resume an `AWAITING_APPROVAL` thread.
- The agent self-correction loop must never modify telemetry or `anomaly_report` values to make the policy gate pass; it may only reduce/freeze the disbursement action.
- Never fabricate telemetry readings, confidence scores, or ML anomaly scores when data/model is absent; report `NO_TELEMETRY`, `NULL`, or `ml_model_applied: false` honestly.
- `IsolationForest` must be fitted explicitly (training/artifact) and never refitted per inference request.
- Security-critical configuration fails closed: missing `DJANGO_SECRET_KEY`, non-test `POSTGRES_PASSWORD`, `N8N_SHARED_SECRET`, `RESIDENCY_NULLIFIER_SECRET`, or `RESIDENCY_ID_HMAC_SECRET` must abort/reject rather than silently use weak defaults. `ANVIL_PRIVATE_KEY` has no hardcoded default.
- Visibility and permissions for executions, receipts, anomalies, telemetry, and residency verification live in `policies.py` and are used by every REST, GraphQL, SSE, and WebSocket read path.
- The Streamlit command center is a local read-only operator tool disabled by default; gRPC requires TLS unless the explicit local-only insecure override is set.
