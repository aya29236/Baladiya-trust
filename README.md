# Baladiya-Trust — Sovereign Participatory Municipal Budgeting & Geo-Verified Public Works

> **Multi-Protocol Django 6 Platform (REST · Strawberry GraphQL · gRPC · Channels WS/SSE) · Cyclic LangGraph + Groq + FastMCP · Scikit-Learn IsolationForest · Foundry Anvil Zero-Knowledge Ledger · Streamlit & n8n**

![Baladiya-Trust 6-Layer System Architecture](docs/images/architecture.svg)

---

## Why Baladiya-Trust?

Citizens in Tunisian interior and peri-urban municipalities (e.g., **Sbeitla / Kasserine**, **Gafsa**, **Kairouan**) often face low visibility into municipal budgets and stalled public infrastructure works (lighting, roads, schools). **Baladiya-Trust** (Track 4 of the ISG Tunis DS2 Capstone) solves this by combining:

1. **Multi-Protocol Django 6 Core (`baladiya-trust/backend/`)** — Uses the right protocol per workload instead of forcing everything over REST:
   - **DRF REST + Custom 4-Role SimpleJWT** (`/api/auth/login/`, `/api/v1/proposals/`, `/api/v1/darja-intent/`, `/api/v1/zk-receipts/`): Embeds `role`, `municipality_id`, `governorate`, and `wallet_address` claims (`COOP_MEMBER`, `REGIONAL_AUDITOR`, `NATIONAL_ADMIN`, `AGENT_SERVICE`).
   - **Strawberry GraphQL + Per-Request `DataLoader`** (`/graphql/`): Single-round-trip nested queries (`Municipality` → `BudgetEnvelope` / `AgentLoopExecution` → `OnChainZKReceipt`) with zero $N+1$ SQL queries.
   - **Binary `proto3` gRPC Service (`:50051`)**: High-speed client-streaming (`StreamReadings`) and urgent audit RPC (`TriggerUrgentAudit`) protected by JWT bearer verification.
   - **Django Channels ASGI WebSockets & SSE**: Real-time event broadcasting at `ws://localhost:8000/ws/baladiya/stream/` and `/api/v1/stream/events/`.
2. **ML Anomaly Detection & Forecasting (`ml_anomaly.py`)**:
   - Hybrid **Scikit-Learn `IsolationForest`** + Rolling Z-Score + Haversine GPS geo-drift + 24h linear trend lag forecasting.
   - Verified benchmark metrics: **Precision `0.8833`** · **Recall `1.0000`** · **F1-Score `0.9381`**.
3. **Stateful Cyclic LangGraph Agent + FastMCP + 3 Unit-Tested Skills**:
   - `agent/langgraph_agent.py`: Cyclic `StateGraph` with **Groq (`openai/gpt-oss-120b` ReAct `bind_tools` + `whisper-large-v3` Tunisian Darja STT)**, `PostgresSaver` checkpointing, `policy_gate` ↔ `replan_cap` self-correction loop, and human-in-the-loop approval gate.
   - `mcp_server/baladiya_mcp.py`: Custom `FastMCP` server (`BaladiyaTreasuryMCP`) exposing `@mcp.resource()`, `@mcp.tool()`, and `@mcp.prompt()`.
   - **3 Modular Skills (`BaseAgentSkill`)**: `DarjaProposalClustererSkill` (Darja/Arabizi/French TF-IDF clustering), `QuadraticFundingMathSkill` ($\left(\sum \sqrt{c_i}\right)^2 - \sum c_i$), and `ZKSoulboundResidencyVoterSkill` (anti-Sybil soulbound nullifiers + range commitments), documented in `AGENTS.md` and `agent/skills/*/SKILL.md`.
4. **Solidity Smart Contract & Zero-Knowledge Privacy (`contracts/`)**:
   - `TuniSovereignLedger.sol` (`^0.8.20`) compiled with `py-solc-x` and deployed onto **Foundry Anvil (`ChainID 31337`)** via `Web3.py`.
   - Anchors salted SHA-256 commitment hashes and anti-Sybil nullifiers **without exposing citizen identity or GPS coordinates on-chain**.
5. **Dual User Interfaces + `n8n` Boundary Automation**:
   - **Streamlit + Plotly Command Center (`:8501`)**: Governorate geo-map (`scatter_map`), `IsolationForest` anomaly plots, interactive Darja LangGraph console, and live on-chain ZK receipt verifier.
   - **Minimal Citizen & Auditor Web Portal (`http://localhost:8000/`)**: Role-scoped UI for citizens (`COOP_MEMBER`) and auditors (`REGIONAL_AUDITOR`) with automatic JWT token refresh.
   - **Self-Hosted `n8n` (`:5678`)**: Boundary workflow (`baladiya-trust-boundary-001`) handling 6-hour Open-Meteo weather sync, inbound Darja webhooks, and outbound critical auditor alerts.

---

## Live Screenshots

### Command Center Dashboard (`http://localhost:8501`)
![Baladiya-Trust Streamlit Command Center](docs/images/streamlit_command_center.png)

### Citizen & Auditor Web Portal (`http://localhost:8000/`)
![Baladiya-Trust Citizen & Auditor Portal](docs/images/citizen_portal.png)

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
    │   └── tunisovereign_core/            # 14 ORM models, JWT RBAC, REST, GraphQL DataLoader, ML, 3 Skills, Portal
    ├── agent/                             # Cyclic LangGraph orchestrator + SKILL.md specs
    ├── mcp_server/                        # FastMCP server (BaladiyaTreasuryMCP) & test
    ├── protos/ & grpc_service/            # baladiya.proto + binary gRPC server (:50051)
    ├── simulator/                         # Tunisian public-works telemetry & anomaly generator
    ├── contracts/                         # TuniSovereignLedger.sol + Web3.py ZK client
    ├── dashboard/                         # Streamlit + Plotly Command Center (:8501)
    └── workflows/                         # Auto-imported n8n boundary workflow JSON (:5678)
```

---

## Quick Start (One-Command Docker Compose)

```bash
cd baladiya-trust
cp .env.example .env   # Add your GROQ_API_KEY
docker compose up -d --build
docker compose exec backend python backend/manage.py seed_baladiya_demo
```

### Verification Commands

```bash
# 1. Django unit tests (21 tests: QuadraticFunding, DarjaClusterer, ZKSoulboundVoter)
docker compose exec backend python backend/manage.py test tunisovereign_core

# 2. FastMCP server test (Resources & Quadratic Funding Tools)
docker compose exec backend python mcp_server/test_baladiya_mcp.py

# 3. ML Anomaly Detection benchmark (Precision / Recall / F1)
docker compose exec backend python backend/tunisovereign_core/ml_anomaly.py

# 4. Stream 50 gRPC telemetry readings & trigger anomaly -> LangGraph -> Anvil ZK
docker compose exec backend python simulator/baladiya_simulator.py --http-base http://backend:8000 --grpc-target grpc:50051 --count 50
```

### Service Endpoints & Demo Credentials

| Service | Address |
|---|---|
| Citizen & Auditor Portal / REST / GraphQL / Admin | `http://localhost:8000/` · `/graphql/` · `/admin/` |
| Streamlit Command Center | `http://localhost:8501` |
| n8n Boundary Automation | `http://localhost:5678` |
| gRPC Telemetry Service | `localhost:50051` |
| Foundry Anvil EVM RPC | `http://localhost:8545` (`ChainID 31337`) |

Seeded demo accounts (password: `Baladiya2026!`):
- `citizen_ali`, `citizen_salma` (`COOP_MEMBER`) — Citizen Portal (`:8000/`)
- `auditor_sbeitla` (`REGIONAL_AUDITOR`) — Auditor Portal (`:8000/`)
- `admin_nat` (`NATIONAL_ADMIN`) — Django Admin (`:8000/admin/`) & APIs
- `agent_demo` (`AGENT_SERVICE`) — gRPC Simulator & Agent Automation

---

## UML & Architecture Diagrams

Native editable `.drawio` diagrams matching `models.py` and the runtime flow are included in `docs/uml/`:
- [Django 6 Domain Models Class Diagram](docs/uml/01_UML_Class_Diagram_Django_Models.drawio)
- [Agentic AI, Skills, ML & Solidity Class Diagram](docs/uml/02_UML_Class_Diagram_Agent_Skills_ML_Web3.drawio)
- [End-to-End Multi-Protocol Sequence Diagram](docs/uml/03_UML_Sequence_Diagram_End_to_End.drawio)
- [6-Layer System Architecture Diagram](docs/uml/04_System_Architecture_6_Layers.drawio)
- [Complete Multi-Page UML Suite](docs/uml/Baladiya-Trust-Complete-UML-Suite.drawio)
