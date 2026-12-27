# Baladiya-Trust (Track 4 — TuniSovereign-AI DS2 2026–2027)

> **Participatory Municipal Budgeting, Quadratic Funding & Geo-Verified Public Works Engine**  
> **Course:** *AI Engineering and Software Architecture in the Era of AI and AI Agents* (ISG Tunis, 3-BI / 3-BIS)

## System Architecture

- **Layer 1 — Multi-Protocol Django 6 Backend**:
  - **REST API (DRF + SimpleJWT)**: `/api/auth/register/`, `/api/auth/login/`, `/api/auth/refresh/`, `/api/auth/me/`, `/api/v1/proposals/`, `/api/v1/inspections/`, `/api/v1/proposals/<pk>/vote/`, `/api/v1/projects/<pk>/funding/`, `/api/v1/milestones/<pk>/validate/`, `/api/v1/milestones/<pk>/release-tranche/`, `/api/v1/darja-intent/`, `/api/v1/telemetry/`, `/api/v1/anomalies/`, `/api/v1/zk-receipts/`, `/api/v1/agent-executions/`, `/api/v1/external-context/`.
  - **GraphQL Gateway (Strawberry + DataLoader)**: `/graphql/` and `/api/graphql/` (nested Municipalities, Budgets, Proposals, Works Projects, Milestones, Anomalies, Agent Executions, and ZK Receipts without $N+1$ SQL queries).
  - **gRPC Binary Service (`proto3`, Port 50051)**: `protos/baladiya.proto` (`StreamReadings` client-streaming & `TriggerUrgentAudit` unary RPC) protected by `AGENT_SERVICE` JWT authentication.
  - **Django Channels (ASGI WebSockets + SSE)**: `ws://localhost:8000/ws/baladiya/stream/` and `GET /api/v1/stream/events/`.
- **Layer 2 — ML Anomaly Detection & Forecasting (`backend/tunisovereign_core/ml_anomaly.py`)**:
  - `BaladiyaAnomalyEngine`: `IsolationForest` + Rolling Z-Score + 24h Progress-Lag Forecaster detecting `PROGRESS_LAG` (>20%) and `LOCATION_OUTLIER` (>5 km GPS drift) with Precision / Recall / F1 evaluation.
- **Layer 3 — Cyclic LangGraph + Groq + FastMCP + 3 Modular Skills + Context Harness**:
  - `agent/langgraph_agent.py`: Cyclic `StateGraph` (`PostgresSaver` checkpointing, Groq `openai/gpt-oss-120b` ReAct tool-calling + `whisper-large-v3` Darja audio transcription, self-correction tranche capping loop, Human/Contract gate).
  - `mcp_server/baladiya_mcp.py`: `BaladiyaTreasuryMCP` exposing `@mcp.resource()`, `@mcp.tool()`, and `@mcp.prompt()`.
  - 3 Unit-Tested Skills (`BaseAgentSkill`): `DarjaProposalClustererSkill`, `QuadraticFundingMathSkill`, `ZKSoulboundResidencyVoterSkill`.
  - Progressive Context Harness: `AGENTS.md` and `agent/skills/*/SKILL.md`.
- **Layer 4 — Solidity Smart Contract & ZK Privacy Layer**:
  - `contracts/TuniSovereignLedger.sol` + `contracts/web3_zk_client.py`: Compiled with `py-solc-x` and deployed to Foundry Anvil (`ChainID 31337`), anchoring privacy-preserving salted SHA-256 commitments and anti-Sybil soulbound voter nullifiers without leaking citizen identity or GPS coordinates.
- **Layer 5 — Streamlit Command Center & n8n Boundary Automation**:
  - `dashboard/streamlit_command_center.py` (Port `8501`) + `workflows/tunisovereign_n8n_boundary_workflow.json` (Port `5678`).

## One-Command Startup

```bash
cp .env.example .env
docker compose up -d --build
```

Seed Tunisian demo municipalities, proposals, quadratic votes, and milestones:

```bash
docker compose exec backend python backend/manage.py seed_baladiya_demo
```

### Verification Commands

```bash
# 1. Django unit tests (QuadraticFunding, DarjaClusterer, ZKSoulboundVoter)
docker compose exec backend python backend/manage.py test tunisovereign_core

# 2. FastMCP stdio integration test
docker compose exec backend python mcp_server/test_baladiya_mcp.py

# 3. ML Anomaly Detection benchmark (Precision / Recall / F1)
docker compose exec backend python backend/tunisovereign_core/ml_anomaly.py

# 4. End-to-end LangGraph + Groq + Anvil ZK test
docker compose exec backend python agent/langgraph_agent.py
```

### Endpoints
- **Django REST / GraphQL / Channels**: `http://localhost:8000`
- **gRPC Binary Telemetry Server**: `localhost:50051`
- **Streamlit Command Center**: `http://localhost:8501`
- **n8n Boundary Automation**: `http://localhost:5678`
- **Foundry Anvil Local EVM RPC**: `http://localhost:8545` (`ChainID: 31337`)
