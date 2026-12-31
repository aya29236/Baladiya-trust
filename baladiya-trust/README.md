## System Architecture

- **Layer 1 — Multi-Protocol Django 6 Backend**:
  - **REST API (DRF + SimpleJWT)**: `/api/auth/register/`, `/api/auth/login/`, `/api/auth/refresh/`, `/api/auth/me/`, `/api/v1/proposals/`, `/api/v1/inspections/`, `/api/v1/proposals/<pk>/vote/`, `/api/v1/projects/<pk>/funding/`, `/api/v1/milestones/<pk>/validate/`, `/api/v1/milestones/<pk>/release-tranche/`, `/api/v1/darja-intent/`, `/api/v1/telemetry/`, `/api/v1/anomalies/`, `/api/v1/commitment-receipts/`, `/api/v1/commitment-receipts/<pk>/verify/`, `/api/v1/agent-executions/`, `/api/v1/agent-executions/<thread_id>/decision/`, `/api/v1/residency/<user_id>/verify/`, `/api/v1/external-context/`.
  - **GraphQL Gateway (Strawberry + DataLoader)**: `/graphql/` and `/api/graphql/` (nested Municipalities, Budgets, Proposals, Works Projects, Milestones, Anomalies, Agent Executions, and Commitment Receipts without $N+1$ SQL queries).
  - **gRPC Binary Service (`proto3`, Port 50051)**: `protos/baladiya.proto` (`StreamReadings` client-streaming & `TriggerUrgentAudit` unary RPC) protected by JWT authentication and municipality scoping.
  - **Django Channels (ASGI WebSockets + SSE)**: `ws://localhost:8000/ws/baladiya/stream/` and `GET /api/v1/stream/events/` (events are filtered per user municipality).
  - **Domain Models Package**: `backend/tunisovereign_core/models/` (`organization.py`, `proposals.py`, `funding.py`, `telemetry.py`) re-exported by `models/__init__.py`; migration `0013` renames the legacy receipt model/fields and adds the human decision fields, and `0014` adds residency verification/audit and stored commitment record/salt fields.
- **Layer 2 — ML Anomaly Detection & Forecasting (`backend/tunisovereign_core/ml_anomaly.py`)**:
  - `BaladiyaAnomalyEngine`: `IsolationForest` + Rolling Z-Score + 24h Progress-Lag Forecaster detecting `PROGRESS_LAG` (>20%) and `LOCATION_OUTLIER` (>5 km GPS drift) with Precision / Recall / F1 evaluation.
  - The model is fitted explicitly (`fit()` or loaded from `ML_MODEL_PATH`) and never refitted at inference. Unfitted inference uses transparent deterministic rules and reports `ml_model_applied=false`.
  - The synthetic benchmark uses a held-out train/test split.
- **Layer 3 — Cyclic LangGraph + Groq + FastMCP + 3 Modular Skills + Context Harness**:
  - `agent/langgraph_agent.py`: Cyclic `StateGraph` (`PostgresSaver` checkpointing, Groq `openai/gpt-oss-120b` ReAct tool-calling + `whisper-large-v3` Darja audio transcription, self-correction tranche capping loop that never mutates sensor data, and a server-enforced human-in-the-loop pause/resume gate). `confidence_score` is not fabricated; it is nullable and left `NULL`.
  - `mcp_server/baladiya_mcp.py`: `BaladiyaTreasuryMCP` exposing `@mcp.resource()`, `@mcp.tool()`, and `@mcp.prompt()`.
  - 3 Unit-Tested Skills (`BaseAgentSkill`): `DarjaProposalClustererSkill`, `QuadraticFundingMathSkill`, `ResidencyCommitmentSkill`.
  - Progressive Context Harness: `AGENTS.md` and `agent/skills/*/SKILL.md`.
- **Layer 4 — Solidity Smart Contract & Salted-Hash Commitment Registry (not ZK)**:
  - `contracts/TuniSovereignLedger.sol` + `contracts/web3_ledger_client.py`: Compiled with `py-solc-x` and deployed to Foundry Anvil (`ChainID 31337`), anchoring salted SHA-256 commitments and allocation bounds without leaking citizen identity or GPS coordinates.
  - There is no zero-knowledge circuit or proof in this repository. Receipts and APIs state `is_zero_knowledge_proof: false`.
  - If the EVM RPC is unreachable, no transaction is fabricated (`tx_hash` empty, `is_verified_on_chain: false`).
- **Layer 5 — Streamlit Command Center & n8n Boundary Automation**:
  - `dashboard/streamlit_command_center.py` is an unauthenticated local operator tool and is **disabled by default**; enable it explicitly with `docker compose --profile dashboard up` (bound to `127.0.0.1:8501`, requires `BALADIYA_ENABLE_LOCAL_DASHBOARD=true`). It is read-only and does not embed a second permission system.
  - `workflows/tunisovereign_n8n_boundary_workflow.json` (loopback `127.0.0.1:5678`).

## Security Configuration

The backend fails closed:
- `DJANGO_DEBUG` defaults to `False`; `DJANGO_SECRET_KEY` must be set to a non-placeholder secret.
- `POSTGRES_PASSWORD` must be set to a non-default value unless `DB_ENGINE=django.db.backends.sqlite3` is explicitly selected for local tests.
- CORS is controlled by `DJANGO_CORS_ALLOWED_ORIGINS`; `CORS_ALLOW_ALL_ORIGINS` is always `False`.
- n8n webhook POSTs require `N8N_SHARED_SECRET` (sent as `X-N8N-Secret`, compared with `hmac.compare_digest`); missing/placeholder configuration returns `503`.
- `RESIDENCY_NULLIFIER_SECRET` is required for deterministic anti-Sybil nullifiers.
- `RESIDENCY_ID_HMAC_SECRET` is required for hashing national IDs at registration; `national_id` is write-only and never persisted in clear text. New accounts start `PENDING` and must be verified by a same-municipality `REGIONAL_AUDITOR` or `NATIONAL_ADMIN` before voting or contributing.
- Human approval is recorded only through `POST /api/v1/agent-executions/<thread_id>/decision/` by a `REGIONAL_AUDITOR` for the same municipality or a `NATIONAL_ADMIN`.
- `ANVIL_PRIVATE_KEY` has no hardcoded default; provide a dedicated anchoring key in `.env` (local Anvil test key only for localhost development).
- gRPC requires TLS certificate/key files (`GRPC_TLS_CERT_FILE`, `GRPC_TLS_KEY_FILE`); plaintext transport is only allowed with an explicit `GRPC_ALLOW_INSECURE_LOCAL=true` override for local Docker development.
- The portal uses a strict `Content-Security-Policy` (`script-src 'self'`) with all JavaScript in `static/tunisovereign_core/portal.js` and DOM `textContent` rendering (no raw HTML injection). JWTs are kept in `localStorage` for this demo portal, which is readable by any script on the origin; production deployments should use `HttpOnly`/`SameSite=Strict` cookies.
- PostgreSQL and Redis are not published on the host; all published development ports bind to `127.0.0.1` and images are pinned. Containers run as a non-root user.
- Dependency versions are pinned in `requirements.txt` / `requirements.lock`; CI runs Ruff, Bandit, pip-audit, gitleaks, and the test suite on SQLite and PostgreSQL.

## One-Command Startup

```bash
cp .env.example .env   # Replace every placeholder secret and add GROQ_API_KEY
docker compose up -d --build
```

Seed Tunisian demo municipalities, proposals, quadratic votes, and milestones:

```bash
docker compose exec backend python backend/manage.py seed_baladiya_demo
```

### Verification Commands

```bash
# 1. Django unit tests (funding, API security, agent honesty, ML no-refit, commitments, settings)
docker compose exec backend python backend/manage.py test tunisovereign_core

# 2. FastMCP stdio integration test
docker compose exec backend python mcp_server/test_baladiya_mcp.py

# 3. ML Anomaly Detection held-out benchmark (Precision / Recall / F1)
docker compose exec backend python backend/tunisovereign_core/ml_anomaly.py

# 4. End-to-end LangGraph + Groq + Anvil salted-hash commitment test
docker compose exec backend python agent/langgraph_agent.py
```

### Endpoints
- **Django REST / GraphQL / Channels**: `http://localhost:8000`
- **gRPC Binary Telemetry Server**: `localhost:50051`
- **Streamlit Command Center** (disabled by default; `--profile dashboard`): `http://127.0.0.1:8501`
- **n8n Boundary Automation**: `http://127.0.0.1:5678`
- **Foundry Anvil Local EVM RPC**: `http://localhost:8545` (`ChainID: 31337`)
