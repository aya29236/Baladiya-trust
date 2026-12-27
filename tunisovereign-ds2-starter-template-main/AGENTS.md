# Baladiya-Trust (Track 4) — Agent & Architecture Context

## Project Identity
- **Domain**: Participatory Municipal Budgeting, Quadratic Funding & Geo-Verified Public Works Engine (Tunisia — ISG DS2 2026–2027).
- **4 Stakeholder Roles** (`StakeholderUser.Role`):
  - `COOP_MEMBER`: Citizen submitting proposals, quadratic votes, and geo-tagged milestone inspections.
  - `REGIONAL_AUDITOR`: Municipal auditor verifying proposal deduplication, inspection reports, and milestone validations.
  - `NATIONAL_ADMIN`: Ministry/national administrator authorizing project funding plans and tranche disbursements.
  - `AGENT_SERVICE`: Autonomous service account used by the gRPC telemetry simulator and LangGraph/FastMCP pipeline.

## Multi-Protocol Architecture Boundaries
- **REST (DRF + SimpleJWT)**: CRUD, auth (`/api/auth/*`), voting, milestone validation, tranche release, Darja voice/text agent trigger (`/api/v1/darja-intent/`), anomaly/ZK queries, and n8n boundary webhooks (`/api/v1/external-context/`).
- **GraphQL (Strawberry + DataLoader)**: `/graphql/` and `/api/graphql/` for single-round-trip nested municipal/budget/project/anomaly/ZK receipt queries without $N+1$ SQL queries.
- **gRPC (`proto3`, Port 50051)**: `protos/baladiya.proto` (`StreamReadings`, `TriggerUrgentAudit`) for high-throughput binary telemetry ingestion (`PROGRESS_LAG`, `LOCATION_OUTLIER`). Never route high-frequency telemetry through n8n.
- **Django Channels (ASGI WebSockets + SSE)**: Real-time push updates for telemetry anomalies and on-chain ZK receipts.
- **n8n Boundary Workflows (Port 5678)**: Scheduled open-data ingestion (Open-Meteo weather/works risk) and outbound multi-channel critical alerts.

## Progressive Skill Loading
Load only the relevant `SKILL.md` when executing a specific capability:
1. [Darja Proposal Clusterer Skill](agent/skills/darja-proposal-clusterer/SKILL.md) — `DarjaProposalClustererSkill`
2. [Quadratic Funding Math Skill](agent/skills/quadratic-funding-math/SKILL.md) — `QuadraticFundingMathSkill`
3. [ZK Soulbound Residency Voter Skill](agent/skills/zk-soulbound-residency-voter/SKILL.md) — `ZKSoulboundResidencyVoterSkill`

## Safety & Privacy Invariants
- Never write citizen PII, CINs, or raw GPS coordinates (`latitude`, `longitude`) on-chain.
- Always enforce `allocated_amount <= budget_cap` and `credits_used <= 100` before anchoring on `TuniSovereignLedger.sol`.
- Never execute financial tranche disbursements automatically from a preview/simulation without auditor milestone validation or policy gate verification.
