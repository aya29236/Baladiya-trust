# ADR 003 — Read-Only Citizen Questions vs Milestone Audit Flow (F1/F2/F9/F10/F11)

## Context
A single agent path treated every Darja message as an audit that could pause for
human approval and anchor commitments, trusted LLM-returned municipality/IDs,
exposed all executions/receipts to every authenticated user, fabricated sample
proposal candidates (`101/102`, `municipality_id=1`), and silently fell back to
an in-memory LangGraph checkpointer in production.

## Decision
- **Flow split:** only requests bound to a real `milestone_id` or supplied
  server-side telemetry enter the audit path (`ml_audit` → `policy_gate` →
  human gate → anchor). All other citizen messages follow a read-only question
  path to `synthesize_report` with status `ANSWERED`, `approved_amount_tnd=0`,
  no ledger write and no human-approval pause.
- **LLM output allowlist:** `ParsedIntent` (Pydantic, `extra="ignore"`) accepts
  only dialect/category/intent/urgency/title. Municipality, governorate,
  identity and IDs come from authenticated server state. Invalid model output
  falls back to the heuristic parser with a logged warning.
- **Server-bound tools:** MCP tool calls from ReAct choose only *which* tool to
  call; arguments (`municipality_code`, `year`, `proposal_id`) are bound from
  server state, and `proposal_id` must belong to the server-bound municipality.
  Candidate proposals are loaded from the real database for that municipality.
- **Persistence owner:** `AgentLoopExecution.requested_by` records the
  authenticated requester (server route and gRPC set it); legacy rows stay
  hidden from citizens.
- **Unified visibility policies:** `policies.py` is the single source of truth
  used by REST lists/verify endpoints, SSE streams, GraphQL top-level queries
  and per-request user-scoped DataLoaders, and WebSocket payload filtering.
  Citizens see only their own executions/receipts, auditors see their
  municipality, national admins see all.
- **Checkpointer fail-closed:** production (non-SQLite, `DJANGO_DEBUG` false)
  refuses to fall back to `MemorySaver` if PostgreSQL is unavailable or not
  configured; an explicit `ALLOW_IN_MEMORY_CHECKPOINTER=true` opt-in is needed
  for local demos without Postgres.
- **Anomaly POST role gate:** only `REGIONAL_AUDITOR`, `NATIONAL_ADMIN`, and
  `AGENT_SERVICE` may trigger scoring/benchmarks; citizens receive 403.
