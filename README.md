# Baladiya-Trust — Sovereign Participatory Municipal Budgeting & Geo-Verified Public Works

> **Multi-Protocol Django 6 Platform (REST · Strawberry GraphQL · gRPC · Channels WS/SSE) · Cyclic LangGraph + Groq + FastMCP · Scikit-Learn IsolationForest · Foundry Anvil Salted-Hash Commitment Registry · Streamlit & n8n**

![Baladiya-Trust 6-Layer System Architecture](docs/images/architecture.svg)

---

## Why Baladiya-Trust?

Citizens in Tunisian interior and peri-urban municipalities (e.g., **Sbeitla / Kasserine**, **Gafsa**, **Kairouan**) often face low visibility into municipal budgets and stalled public infrastructure works (lighting, roads, schools). **Baladiya-Trust** (Track 4 of the ISG Tunis DS2 Capstone) solves this by combining:

1. **Multi-Protocol Django 6 Core (`baladiya-trust/backend/`)** — Uses the right protocol per workload instead of forcing everything over REST:
   - **DRF REST + Custom 4-Role SimpleJWT** (`/api/auth/login/`, `/api/v1/proposals/`, `/api/v1/darja-intent/`, `/api/v1/commitment-receipts/`, `/api/v1/agent-executions/<thread_id>/decision/`): Embeds `role`, `municipality_id`, `governorate`, and `wallet_address` claims (`COOP_MEMBER`, `REGIONAL_AUDITOR`, `NATIONAL_ADMIN`, `AGENT_SERVICE`).
   - **Strawberry GraphQL + Per-Request `DataLoader`** (`/graphql/`): Single-round-trip nested queries (`Municipality` → `BudgetEnvelope` / `AgentLoopExecution` → `OnChainCommitmentReceipt`) with zero $N+1$ SQL queries.
   - **Binary `proto3` gRPC Service (`:50051`)**: High-speed client-streaming (`StreamReadings`) and urgent audit RPC (`TriggerUrgentAudit`) protected by JWT bearer verification and municipality scoping.
   - **Django Channels ASGI WebSockets & SSE**: Real-time event broadcasting at `ws://localhost:8000/ws/baladiya/stream/` and `/api/v1/stream/events/` (events are filtered per user municipality; national admins see all).
2. **ML Anomaly Detection & Forecasting (`ml_anomaly.py`)**:
   - Hybrid **Scikit-Learn `IsolationForest`** + Rolling Z-Score + Haversine GPS geo-drift + 24h linear trend lag forecasting.
   - The `IsolationForest` is fitted **explicitly** (`fit()`, or loaded from `ML_MODEL_PATH`) on training/baseline data and is **never refitted per request**. Inference (`analyze_readings()`) only calls `predict()`/`decision_function()`.
   - When no fitted model is available, the engine falls back to transparent deterministic rules and reports `ml_model_applied=false` / `model_status="untrained_rules_only"` instead of pretending an ML score exists.
   - The synthetic benchmark performs a **held-out train/test split**; run `python backend/tunisovereign_core/ml_anomaly.py` to print the current metrics.
3. **Stateful Cyclic LangGraph Agent + FastMCP + 3 Unit-Tested Skills**:
   - `agent/langgraph_agent.py`: Cyclic `StateGraph` with **Groq (`openai/gpt-oss-120b` ReAct `bind_tools` + `whisper-large-v3` Tunisian Darja STT)**, `PostgresSaver` checkpointing, `policy_gate` ↔ `replan_cap` self-correction loop, and a **server-enforced human-in-the-loop pause/resume gate**.
   - Self-correction only adjusts the disbursement action (cap/freeze); it never mutates telemetry or anomaly reports to pass the policy gate.
   - No telemetry → explicit `NO_TELEMETRY` report and policy block; no fabricated sensor values and no hardcoded confidence score (`AgentLoopExecution.confidence_score` is nullable and left `NULL`).
   - `mcp_server/baladiya_mcp.py`: Custom `FastMCP` server (`BaladiyaTreasuryMCP`) exposing `@mcp.resource()`, `@mcp.tool()`, and `@mcp.prompt()`.
   - **3 Modular Skills (`BaseAgentSkill`)**: `DarjaProposalClustererSkill` (Darja/Arabizi/French TF-IDF clustering), `QuadraticFundingMathSkill` ($\left(\sum \sqrt{c_i}\right)^2 - \sum c_i$), and `ResidencyCommitmentSkill` (deterministic anti-Sybil nullifier + salted SHA-256 commitment — **not** a zero-knowledge proof), documented in `AGENTS.md` and `agent/skills/*/SKILL.md`.
4. **Solidity Smart Contract & Commitment Registry (`contracts/`)**:
   - `TuniSovereignLedger.sol` (`^0.8.20`) compiled with `py-solc-x` and deployed onto **Foundry Anvil (`ChainID 31337`)** via `Web3.py`.
   - Anchors salted SHA-256 commitment hashes and allocation bounds **without exposing citizen identity or GPS coordinates on-chain**. This is a salted hash commitment registry, **not** a zero-knowledge verifier: no ZK circuit or proof exists in this codebase, and API/GraphQL responses state `is_zero_knowledge_proof: false`.
   - If the EVM RPC is unreachable, no transaction is fabricated: `tx_hash` is empty and `is_verified_on_chain` is `false`.
5. **Dual User Interfaces + `n8n` Boundary Automation**:
   - **Streamlit + Plotly Command Center (disabled by default; local `--profile dashboard` on `127.0.0.1:8501`)**: Read-only local operator view with governorate geo-map (`scatter_map`), anomaly plots, a read-only Darja question console, and on-chain commitment receipt verification. It is disabled unless `BALADIYA_ENABLE_LOCAL_DASHBOARD=true` is explicitly set.
   - **Minimal Citizen & Auditor Web Portal (`http://localhost:8000/`)**: Role-scoped UI for citizens (`COOP_MEMBER`) and auditors (`REGIONAL_AUDITOR`), served with a strict CSP, static JavaScript (`portal.js`) and DOM `textContent` rendering (no raw HTML injection). The demo portal stores JWTs in `localStorage`; production deployments should prefer `HttpOnly`/`SameSite=Strict` cookies.
   - **Self-Hosted `n8n` (`:5678`)**: Boundary workflow (`baladiya-trust-boundary-001`) handling 6-hour Open-Meteo weather sync, inbound Darja webhooks, and outbound critical auditor alerts. Inbound n8n webhook POSTs to Django must include the shared `X-N8N-Secret` header; the endpoint fails closed (`503`) if `N8N_SHARED_SECRET` is unset or a placeholder.

---

## Honest Security & Correctness Notes

- **No fake zero-knowledge claims**: `ResidencyCommitmentSkill` computes a deterministic SHA-256 nullifier and a salted SHA-256 commitment. Public payloads include `commitment_scheme: "SHA-256 salted hash commitment"` and `is_zero_knowledge_proof: false`.
- **Human approval is server-side and role-restricted**: the Darja request cannot set `human_approved` or `require_human_approval`. The graph always pauses at `AWAITING_APPROVAL`; only `REGIONAL_AUDITOR` (same municipality) or `NATIONAL_ADMIN` can call `POST /api/v1/agent-executions/<thread_id>/decision/` with `{"decision": "APPROVE" | "REJECT", "note": "..."}`.
- **No silent sensor falsification**: `replan_cap_node` never touches `anomaly_report`; unresolved anomalies keep blocking the policy gate and the tranche is frozen.
- **No silent exception swallowing in agent/auth critical paths**: failures are logged with context and produce explicit error/blocked states.
- **Fail-closed settings**: `DJANGO_DEBUG` defaults to `False`; `DJANGO_SECRET_KEY` and a non-default `POSTGRES_PASSWORD` are required (except explicit `DB_ENGINE=django.db.backends.sqlite3` for local tests); CORS uses the explicit `DJANGO_CORS_ALLOWED_ORIGINS` allowlist (`CORS_ALLOW_ALL_ORIGINS` is always `False`).
- **External context webhook**: `GET` requires authentication and is scoped to the user's municipality; `POST` requires a configured `N8N_SHARED_SECRET` compared with `hmac.compare_digest`.
- **Residency and identity**: registration accepts a write-only `national_id`, stores only a keyed HMAC (`RESIDENCY_ID_HMAC_SECRET`, fail-closed) and rejects duplicates. Accounts start `PENDING` and can vote/contribute only after a same-municipality `REGIONAL_AUDITOR` or `NATIONAL_ADMIN` verifies them (`POST /api/v1/residency/<user_id>/verify/`), with an audit trail.
- **Visibility policies**: REST lists, receipt verification, SSE, GraphQL user-bound loaders, and WebSocket delivery all use `policies.py`; citizens see only their own executions/receipts, auditors see their municipality, national admins see all. Citizens cannot POST anomaly records (`403`).
- **On-chain access control and verification**: `TuniSovereignLedger.sol` restricts `anchorSettlement` to `ANCHOR_ROLE` (`DEFAULT_ADMIN_ROLE` manages roles) and rejects duplicate anchors. `ANVIL_PRIVATE_KEY` has no hardcoded default. Commitments use one versioned salted SHA-256 implementation with stored off-chain salt/record and a recomputation verify endpoint.
- **Infrastructure hardening**: PostgreSQL/Redis ports are internal-only; remaining dev ports bind to `127.0.0.1`; images are pinned; containers run non-root; Streamlit is behind an opt-in compose profile; gRPC requires TLS unless an explicit local-only insecure override is set.
- **Domain models are split by bounded context** under `backend/tunisovereign_core/models/` (`organization.py`, `proposals.py`, `funding.py`, `telemetry.py`) and re-exported from `models/__init__.py`; migrations `0001`–`0014` apply cleanly.
- **Design decisions** are recorded in `baladiya-trust/docs/adr/` (residency, commitments, agent flow separation).

---

## Repository Layout

```text
├── README.md                              # Project overview & quickstart
├── docs/
│   ├── images/                            # Architecture SVG & live UI screenshots
│   └── uml/                               # Editable Draw.io UML Class, Sequence & Architecture diagrams
└── baladiya-trust/                        # Full Docker Compose & Django 6 application
    ├── AGENTS.md                          # Progressive agent context harness
    ├── docker-compose.yml                 # 7-service stack (db, redis, anvil, backend, grpc, dashboard, n8n)
    ├── backend/
    │   ├── config/                        # Django 6 settings, ASGI Channels routing, URLs
    │   └── tunisovereign_core/            # Domain models package, JWT RBAC, REST, GraphQL, ML, 3 Skills, Portal
    ├── agent/                             # Cyclic LangGraph orchestrator + SKILL.md specs
    ├── mcp_server/                        # FastMCP server (BaladiyaTreasuryMCP) & test
    ├── protos/ & grpc_service/            # baladiya.proto + binary gRPC server (:50051)
    ├── simulator/                         # Tunisian public-works telemetry & anomaly generator
    ├── contracts/                         # TuniSovereignLedger.sol + Web3.py ledger client
    ├── dashboard/                         # Streamlit + Plotly Command Center (:8501)
    └── workflows/                         # Auto-imported n8n boundary workflow JSON (:5678)
```

---

## Quick Start (One-Command Docker Compose)

```bash
cd baladiya-trust
cp .env.example .env   # Replace every placeholder secret and add your GROQ_API_KEY
docker compose up -d --build
docker compose exec backend python backend/manage.py seed_baladiya_demo
```

Required secrets in `.env` (the backend refuses to start with missing/placeholder values):
`DJANGO_SECRET_KEY`, `POSTGRES_PASSWORD`, `N8N_SHARED_SECRET`, `RESIDENCY_NULLIFIER_SECRET`, `RESIDENCY_ID_HMAC_SECRET`, `ANVIL_PRIVATE_KEY`.
`ANVIL_PRIVATE_KEY` has no hardcoded default; for local Anvil development use a local test key and never reuse it on a real network.

### Verification Commands

```bash
# 1. Django unit tests (funding, security, residency, policies, agent honesty, ML no-refit, commitments, settings, infra)
docker compose exec backend python backend/manage.py test tunisovereign_core

# 2. FastMCP server test (Resources & Quadratic Funding Tools)
docker compose exec backend python mcp_server/test_baladiya_mcp.py

# 3. ML Anomaly Detection held-out benchmark (Precision / Recall / F1)
docker compose exec backend python backend/tunisovereign_core/ml_anomaly.py

# 4. Stream 50 gRPC telemetry readings & trigger anomaly -> LangGraph -> Anvil salted-hash commitment
docker compose exec backend python simulator/baladiya_simulator.py --http-base http://backend:8000 --grpc-target grpc:50051 --count 50
```

### Service Endpoints & Demo Credentials

| Service | Address |
|---|---|
| Citizen & Auditor Portal / REST / GraphQL / Admin | `http://localhost:8000/` · `/graphql/` · `/admin/` |
| Streamlit Command Center (opt-in `--profile dashboard`, local only) | `http://127.0.0.1:8501` |
| n8n Boundary Automation | `http://127.0.0.1:5678` |
| gRPC Telemetry Service (TLS required outside explicit local override) | `localhost:50051` |
| Foundry Anvil EVM RPC | `http://localhost:8545` (`ChainID 31337`) |

Seeded demo accounts (password: `Baladiya2026!`, local demo data only):
- `citizen_ali`, `citizen_salma` (`COOP_MEMBER`) — Citizen Portal (`:8000/`)
- `auditor_sbeitla` (`REGIONAL_AUDITOR`) — Auditor Portal (`:8000/`)
- `admin_nat` (`NATIONAL_ADMIN`) — Django Admin (`:8000/admin/`) & APIs
- `agent_demo` (`AGENT_SERVICE`) — gRPC Simulator & Agent Automation

---

## UML & Architecture Diagrams

Native editable `.drawio` diagrams matching the `models/` package and runtime flow are included in `docs/uml/`:
- [Django 6 Domain Models Class Diagram](docs/uml/01_UML_Class_Diagram_Django_Models.drawio)
- [Agentic AI, Skills, ML & Solidity Class Diagram](docs/uml/02_UML_Class_Diagram_Agent_Skills_ML_Web3.drawio)
- [End-to-End Multi-Protocol Sequence Diagram](docs/uml/03_UML_Sequence_Diagram_End_to_End.drawio)
- [6-Layer System Architecture Diagram](docs/uml/04_System_Architecture_6_Layers.drawio)
- [Complete Multi-Page UML Suite](docs/uml/Baladiya-Trust-Complete-UML-Suite.drawio)
