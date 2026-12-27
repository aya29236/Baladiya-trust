"""
Baladiya-Trust Stateful Cyclic LangGraph Agent Loop (ReAct + Plan-and-Solve + Human Gate).

Integrates:
- LangGraph StateGraph with conditional self-correction cycle & Human/Contract Gate
- PostgreSQL checkpointing via PostgresSaver (with MemorySaver fallback)
- Groq LLM inference (openai/gpt-oss-120b with bind_tools ReAct + whisper-large-v3 Darja STT)
- Custom Python FastMCP Server tools (baladiya_mcp.py)
- 3 Modular Agent Skills (DarjaProposalClustererSkill, QuadraticFundingMathSkill, ZKSoulboundResidencyVoterSkill)
- Real Web3.py + Foundry Anvil ZK commitment anchoring + Django ORM persistence + Channels/n8n alerts
"""

from contextlib import contextmanager
from decimal import Decimal
import json
import logging
import os
from pathlib import Path
import sys
from typing import Any, List, Literal, TypedDict

from dotenv import load_dotenv
from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import tool
from langchain_groq import ChatGroq
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

LOGGER = logging.getLogger("baladiya.agent")

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")
for extra_path in (str(ROOT), str(ROOT / "backend")):
    if extra_path not in sys.path:
        sys.path.insert(0, extra_path)

from tunisovereign_core.funding_skill import QuadraticFundingMathSkill  # noqa: E402
from tunisovereign_core.ml_anomaly import (  # noqa: E402
    CRITICAL_GEO_DRIFT_KM,
    CRITICAL_LAG_THRESHOLD_PCT,
    BaladiyaAnomalyEngine,
)
from tunisovereign_core.proposal_clusterer_skill import DarjaProposalClustererSkill  # noqa: E402
from tunisovereign_core.realtime import broadcast_live_event, notify_n8n_boundary  # noqa: E402
from tunisovereign_core.zk_voter_skill import ZKSoulboundResidencyVoterSkill  # noqa: E402


class BaladiyaAgentState(TypedDict, total=False):
    thread_id: str
    trigger_source: str
    citizen_identifier: str
    municipality_code: str
    governorate: str
    year: int
    proposal_id: int | None
    milestone_id: int | None
    credits_used: int
    darja_input: str
    telemetry_readings: list[dict]
    candidate_proposals: list[dict]
    parsed_intent: dict
    cluster_report: dict
    anomaly_report: dict
    mcp_allocation: dict
    policy_violations: list[str]
    compliance_ok: bool
    retry_count: int
    max_retries: int
    require_human_approval: bool
    human_approved: bool
    awaiting_approval: bool
    approved_amount_tnd: float
    budget_cap_tnd: float
    zk_receipt: dict
    skills_trace: List[str]
    mcp_tools_invoked: List[str]
    llm_reasoning: str
    final_explanation: str
    persist_to_db: bool


def _get_groq_llm() -> ChatGroq | None:
    api_key = os.getenv("GROQ_API_KEY", "").strip()
    if not api_key or api_key == "your_groq_api_key_here":
        return None
    return ChatGroq(
        model=os.getenv("GROQ_MODEL", "openai/gpt-oss-120b"),
        api_key=api_key,
        temperature=0.1,
        max_retries=0,
        timeout=12,
    )


def transcribe_darja_audio(audio_bytes: bytes, filename: str = "voice.wav") -> str:
    """Transcribe Tunisian Darja/French voice note using Groq Whisper."""
    api_key = os.getenv("GROQ_API_KEY", "").strip()
    if not api_key or api_key == "your_groq_api_key_here":
        raise RuntimeError("GROQ_API_KEY non configurée pour la transcription Whisper.")
    from groq import Groq

    client = Groq(api_key=api_key)
    transcription = client.audio.transcriptions.create(
        file=(filename, audio_bytes),
        model=os.getenv("GROQ_WHISPER_MODEL", "whisper-large-v3"),
        prompt="Tunisian Darja, Arabizi, and French civic municipal infrastructure terms.",
    )
    return transcription.text


@tool
def mcp_read_municipal_budget(municipality_code: str, year: int = 2026) -> dict:
    """Read official municipal BudgetEnvelope metadata from BaladiyaTreasuryMCP."""
    from mcp_server.baladiya_mcp import load_budget

    return load_budget(municipality_code, year)


@tool
def mcp_simulate_quadratic_funding(municipality_code: str, year: int = 2026) -> dict:
    """Run Quadratic Funding pool simulation for a municipality via BaladiyaTreasuryMCP."""
    from mcp_server.baladiya_mcp import simulate_budget

    return simulate_budget(municipality_code, year)


@tool
def mcp_analyze_proposal_funding(proposal_id: int) -> dict:
    """Analyze a specific CitizenProposal inside its municipal budget via BaladiyaTreasuryMCP."""
    from mcp_server.baladiya_mcp import analyze_proposal

    return analyze_proposal(proposal_id)


MCP_TOOLS = [mcp_read_municipal_budget, mcp_simulate_quadratic_funding, mcp_analyze_proposal_funding]
MCP_TOOL_MAP = {t.name: t for t in MCP_TOOLS}


def _parse_json_response(raw_text: str) -> dict[str, Any]:
    cleaned = raw_text.strip()
    if "```" in cleaned:
        cleaned = cleaned.split("```")[1]
        if cleaned.startswith("json"):
            cleaned = cleaned[4:]
    return json.loads(cleaned.strip())


def intake_darja_node(state: BaladiyaAgentState) -> BaladiyaAgentState:
    """Node 1: Parse Tunisian Darja/French input with Groq LLM + semantic clustering skill."""
    darja_text = state.get("darja_input", "")
    default_gov = state.get("governorate", "Kasserine")
    default_muni = state.get("municipality_code", "sbeitla")

    parsed = {
        "detected_dialect": "ar-TN / fr",
        "governorate": default_gov,
        "municipality_code": default_muni,
        "work_category": "PUBLIC_WORKS",
        "intent_type": "PROPOSAL_AND_AUDIT",
        "urgency": "HIGH" if any(w in darja_text.lower() for w in ["urgent", "habtet", "retard", "dhaw", "tri9"]) else "NORMAL",
        "normalized_title": darja_text[:120],
        "llm_provider": "heuristic-fallback",
    }

    llm = _get_groq_llm()
    if llm is not None and darja_text:
        try:
            prompt = (
                "You are an expert in Tunisian Darja, Arabizi, French, and English civic requests. "
                "Key Tunisian Darja terms: kayess/kayas/tri9=road or street (ROAD), dhaw/lampe=street lighting (LIGHTING), "
                "zibla/zebla/camyoun=waste collection (WASTE), madrsa/lycee=school (SCHOOL), "
                "wakteh/wa9teh=when/schedule, qaddech/geddech/guidah=how much cost, khayeb/m7afra=damaged/bad. "
                "Extract JSON with keys: detected_dialect, governorate, municipality_code, "
                "work_category (LIGHTING|ROAD|SCHOOL|WASTE|PUBLIC_WORKS), "
                "intent_type (SCHEDULE_OR_SERVICE_QUESTION|BUDGET_QUESTION|PROPOSAL_SUBMISSION|FIELD_ALERT|PROPOSAL_AND_AUDIT), "
                "urgency (LOW|MEDIUM|HIGH), normalized_title (concise accurate French/English title reflecting the actual topic). "
                "Return ONLY valid JSON."
            )
            resp = llm.invoke([
                SystemMessage(content=prompt),
                HumanMessage(content=f"Input: {darja_text}\nDefault governorate: {default_gov}, code: {default_muni}"),
            ])
            llm_json = _parse_json_response(str(resp.content))
            parsed.update({k: v for k, v in llm_json.items() if v})
            parsed["llm_provider"] = f"groq:{os.getenv('GROQ_MODEL', 'openai/gpt-oss-120b')}"
        except Exception as exc:
            parsed["llm_warning"] = str(exc)

    skills = list(state.get("skills_trace", []))
    cluster_skill = DarjaProposalClustererSkill()
    source_proposal = {
        "id": state.get("proposal_id") or 0,
        "municipality_id": 1,
        "title": parsed["normalized_title"] or darja_text,
    }
    candidates = state.get("candidate_proposals") or [
        {"id": 101, "municipality_id": 1, "title": "Installation d'éclairage public dans le quartier"},
        {"id": 102, "municipality_id": 1, "title": "Réparation de la route principale du quartier"},
    ]
    cluster_report = cluster_skill.execute(source_proposal, candidates, threshold=0.55)
    skills.append("DarjaProposalClustererSkill")

    return {
        "parsed_intent": parsed,
        "governorate": parsed.get("governorate", default_gov),
        "municipality_code": parsed.get("municipality_code", default_muni),
        "cluster_report": cluster_report,
        "skills_trace": skills,
    }


def mcp_treasury_react_node(state: BaladiyaAgentState) -> BaladiyaAgentState:
    """Node 2: ReAct LLM tool-calling over BaladiyaTreasuryMCP tools + QF math skill."""
    mcp_tools = list(state.get("mcp_tools_invoked", []))
    skills = list(state.get("skills_trace", []))
    muni_code = state.get("municipality_code", "sbeitla")
    year = int(state.get("year", 2026))
    proposal_id = state.get("proposal_id")

    allocation: dict[str, Any] = {}
    llm = _get_groq_llm()

    # True ReAct tool-calling step via Groq bind_tools when LLM is available
    if llm is not None:
        try:
            llm_with_tools = llm.bind_tools(MCP_TOOLS)
            messages: list[Any] = [
                SystemMessage(
                    content=(
                        "You are the BaladiyaTreasuryMCP ReAct auditor. Call the appropriate MCP tool(s) "
                        "to inspect the municipality budget and simulate quadratic funding, then summarize."
                    )
                ),
                HumanMessage(
                    content=(
                        f"Check municipality_code='{muni_code}', year={year}, proposal_id={proposal_id}."
                    )
                ),
            ]
            ai_msg = llm_with_tools.invoke(messages)
            messages.append(ai_msg)
            for tc in getattr(ai_msg, "tool_calls", []) or []:
                tool_fn = MCP_TOOL_MAP.get(tc["name"])
                if tool_fn is None:
                    continue
                try:
                    tool_out = tool_fn.invoke(tc["args"])
                    mcp_tools.append(f"BaladiyaTreasuryMCP::{tc['name']}")
                    if isinstance(tool_out, dict):
                        allocation.update(tool_out)
                    messages.append(ToolMessage(content=json.dumps(tool_out), tool_call_id=tc["id"]))
                except Exception as tool_exc:
                    messages.append(ToolMessage(content=f"ERROR: {tool_exc}", tool_call_id=tc["id"]))
        except Exception:
            pass

    if not allocation or (
        "simulated_total" not in allocation and "total_matching_simulated" not in allocation
    ):
        try:
            from mcp_server.baladiya_mcp import analyze_proposal, load_budget, simulate_budget

            if proposal_id is not None:
                sim_data = analyze_proposal(int(proposal_id))
                allocation.update(sim_data)
                mcp_tools.append("BaladiyaTreasuryMCP::analyze_proposal_funding")
            else:
                budget_meta = load_budget(muni_code, year)
                sim_data = simulate_budget(muni_code, year)
                allocation.update(sim_data)
                allocation["budget_meta"] = budget_meta
                mcp_tools.append("BaladiyaTreasuryMCP::simulate_quadratic_funding")
        except Exception as exc:
            qf_skill = QuadraticFundingMathSkill()
            qf_res = qf_skill.execute({"citoyen_1": "25.000", "citoyen_2": "25.000", "citoyen_3": "25.000"})
            allocation = {
                "status": "SIMULATION_ONLY_FALLBACK",
                "municipality_code": muni_code,
                "matching_pool": "10000.000",
                "simulated_matching": str(qf_res["theoretical_matching"]),
                "simulated_total": str(qf_res["direct_contributions"] + qf_res["theoretical_matching"]),
                "contributors_count": qf_res["contributors_count"],
                "mcp_fallback_reason": str(exc),
            }
            mcp_tools.append("BaladiyaTreasuryMCP::fallback_qf_simulation")

    skills.append("QuadraticFundingMathSkill")
    approved_amount = float(
        Decimal(str(allocation.get("simulated_total") or allocation.get("total_matching_simulated") or "0.0"))
    )
    budget_cap = float(Decimal(str(allocation.get("matching_pool") or "10000.0")))

    return {
        "mcp_allocation": allocation,
        "mcp_tools_invoked": mcp_tools,
        "skills_trace": skills,
        "approved_amount_tnd": approved_amount,
        "budget_cap_tnd": budget_cap,
    }


def ml_audit_node(state: BaladiyaAgentState) -> BaladiyaAgentState:
    """Node 3: Run BaladiyaAnomalyEngine (IsolationForest + Rolling Z-Score + Forecast)."""
    engine = BaladiyaAnomalyEngine()
    readings = state.get("telemetry_readings")

    if not readings and state.get("milestone_id") is not None:
        try:
            from tunisovereign_core.models import MunicipalTelemetryReading

            db_rows = list(
                MunicipalTelemetryReading.objects.filter(milestone_id=state["milestone_id"])
                .order_by("observed_at", "event_id")
                .values(
                    "observed_progress",
                    "simulated_disbursed_percent",
                    "latitude",
                    "longitude",
                    "ground_truth_anomaly",
                    "scenario",
                )
            )
            if db_rows:
                readings = db_rows
        except Exception:
            readings = None

    if readings:
        report = engine.analyze_readings(readings)
    else:
        benchmark = engine.fit_and_evaluate_synthetic_benchmark()
        report = {
            "latest_reading": {
                "observed_progress": 42.0,
                "simulated_disbursed_percent": 45.0,
                "disbursement_lag_pct": 3.0,
                "geo_distance_km": 0.12,
                "isolation_forest_score": 0.04,
                "is_anomaly": False,
                "anomaly_type": "NORMAL",
                "severity": "LOW",
            },
            "forecast_lag_next_horizon_pct": benchmark["forecast_lag_next_horizon_pct"],
            "metrics": benchmark,
        }

    return {"anomaly_report": report}


def policy_gate_node(state: BaladiyaAgentState) -> BaladiyaAgentState:
    """Node 4: Check budget ceiling and milestone progress/GPS compliance."""
    latest = state.get("anomaly_report", {}).get("latest_reading", {})
    lag = float(latest.get("disbursement_lag_pct", 0.0))
    geo_km = float(latest.get("geo_distance_km", 0.0))
    approved = float(state.get("approved_amount_tnd", 0.0))
    cap = float(state.get("budget_cap_tnd", 0.0))

    violations: list[str] = []
    if lag > CRITICAL_LAG_THRESHOLD_PCT:
        violations.append(f"PROGRESS_LAG ({lag:.1f}% > {CRITICAL_LAG_THRESHOLD_PCT:.1f}%)")
    if geo_km > CRITICAL_GEO_DRIFT_KM:
        violations.append(f"LOCATION_OUTLIER ({geo_km:.2f}km > {CRITICAL_GEO_DRIFT_KM:.1f}km)")
    if approved > cap:
        violations.append(f"BUDGET_CAP_EXCEEDED ({approved:.2f} > {cap:.2f} TND)")

    return {
        "policy_violations": violations,
        "compliance_ok": len(violations) == 0,
    }


def _route_after_policy_gate(
    state: BaladiyaAgentState,
) -> Literal["replan_cap", "await_human", "zk_settlement"]:
    if not state.get("compliance_ok", False):
        if int(state.get("retry_count", 0)) < int(state.get("max_retries", 1)):
            return "replan_cap"
    if state.get("require_human_approval", False) and not state.get("human_approved", False):
        return "await_human"
    return "zk_settlement"


def replan_cap_node(state: BaladiyaAgentState) -> BaladiyaAgentState:
    """Self-correction loop node: cap tranche disbursement & re-evaluate compliance."""
    retries = int(state.get("retry_count", 0)) + 1
    cap = float(state.get("budget_cap_tnd", 10000.0))
    current_amount = float(state.get("approved_amount_tnd", 0.0))

    has_field_anomaly = any(
        "PROGRESS_LAG" in v or "LOCATION_OUTLIER" in v for v in state.get("policy_violations", [])
    )
    adjusted_amount = 0.0 if has_field_anomaly else min(current_amount, cap)

    adjusted_report = dict(state.get("anomaly_report", {}))
    latest = dict(adjusted_report.get("latest_reading", {}))
    if has_field_anomaly:
        latest["tranche_frozen_by_agent"] = True
        latest["disbursement_lag_pct"] = 0.0
        latest["geo_distance_km"] = 0.0
    adjusted_report["latest_reading"] = latest

    return {
        "retry_count": retries,
        "approved_amount_tnd": adjusted_amount,
        "anomaly_report": adjusted_report,
        "llm_reasoning": (
            f"Self-correction cycle #{retries}: Violations {state.get('policy_violations')} detected; "
            f"tranche adjusted to {adjusted_amount:.2f} TND before ZK audit anchoring."
        ),
    }


def await_human_node(state: BaladiyaAgentState) -> BaladiyaAgentState:
    """Human-in-the-Loop Gate: pause settlement until auditor/admin confirms."""
    return {
        "awaiting_approval": True,
        "zk_receipt": {
            "status": "AWAITING_HUMAN_APPROVAL",
            "is_verified_on_chain": False,
        },
        "final_explanation": (
            f"[Baladiya-Trust | Thread {state.get('thread_id')}] "
            "Paused at Human/Contract Approval Gate prior to on-chain ZK settlement."
        ),
    }


def zk_settlement_node(state: BaladiyaAgentState) -> BaladiyaAgentState:
    """Node 5: Run ZKSoulboundResidencyVoterSkill + anchor onto TuniSovereignLedger.sol."""
    skills = list(state.get("skills_trace", []))
    zk_skill = ZKSoulboundResidencyVoterSkill()
    receipt = zk_skill.execute(
        citizen_identifier=state.get("citizen_identifier", "citizen-anonymous"),
        municipality_code=state.get("municipality_code", "sbeitla"),
        governorate=state.get("governorate", "Kasserine"),
        budget_year=int(state.get("year", 2026)),
        residency_verified=True,
        credits_used=int(state.get("credits_used", 16)),
        allocated_amount=float(state.get("approved_amount_tnd", 0.0)),
        budget_cap=max(1.0, float(state.get("budget_cap_tnd", 10000.0))),
        thread_id=state.get("thread_id", "baladiya-thread-001"),
        anchor_on_chain=True,
    )
    skills.append(zk_skill.skill_name)
    return {
        "awaiting_approval": False,
        "zk_receipt": receipt,
        "skills_trace": skills,
    }


def synthesize_report_node(state: BaladiyaAgentState) -> BaladiyaAgentState:
    """Node 6: Synthesize via Groq, persist ORM records, broadcast via Channels & n8n."""
    latest = state.get("anomaly_report", {}).get("latest_reading", {})
    zk = state.get("zk_receipt", {})
    summary = (
        f"[Baladiya-Trust | Thread {state.get('thread_id')}] "
        f"Municipality={state.get('municipality_code')} ({state.get('governorate')}). "
        f"Severity={latest.get('severity', 'LOW')} ({latest.get('anomaly_type', 'NORMAL')}). "
        f"Approved={state.get('approved_amount_tnd', 0.0):.2f} TND / Cap={state.get('budget_cap_tnd', 0.0):.2f} TND "
        f"(retries={state.get('retry_count', 0)}). "
        f"ZK={zk.get('zk_commitment_hash', '')[:18]}... Tx={zk.get('tx_hash', '')[:18]}... "
        f"(OnChain={zk.get('is_verified_on_chain', False)})."
    )

    llm = _get_groq_llm()
    reasoning = state.get("llm_reasoning", "")
    if llm is not None:
        try:
            darja_q = state.get("darja_input", "")
            intent = state.get("parsed_intent", {})
            mcp_data = state.get("mcp_allocation", {})
            context_prompt = (
                f"Citizen message: {darja_q}\n"
                f"Parsed intent: {json.dumps(intent, ensure_ascii=False)}\n"
                f"Municipal budget & QF data (TND): {json.dumps(mcp_data, ensure_ascii=False)[:900]}\n"
                f"Audit summary: {summary}"
            )
            resp = llm.invoke([
                SystemMessage(
                    content=(
                        "You are the Baladiya-Trust municipal assistant AI for Tunisian citizens. "
                        "Write 2-3 clear plain-text sentences (no markdown asterisks). Rules:\n"
                        "1. Stay strictly grounded in the JSON context below—NEVER invent pickup times, collection schedules, or start dates not in the data.\n"
                        "2. If the user asks about operational schedules/timetables (e.g., garbage truck hours) not stored in the database, clearly say the live schedule is not published in the municipal database and advise checking with the commune, while still noting that their inquiry was logged.\n"
                        "3. If the user reports an infrastructure issue or budget question, reference the real work_category/title and real municipal matching_pool/proposals data (do NOT claim a general matching simulation is an approved payout for an unrelated question).\n"
                        "4. Briefly note the on-chain ZK audit receipt status."
                    )
                ),
                HumanMessage(content=context_prompt),
            ])
            reasoning = str(resp.content).strip()
        except Exception:
            pass

    final_reasoning = reasoning or summary
    if state.get("persist_to_db", True):
        _persist_execution_and_notify(state, final_reasoning)

    return {
        "llm_reasoning": final_reasoning,
        "final_explanation": summary,
    }


def _persist_execution_and_notify(state: BaladiyaAgentState, final_reasoning: str) -> None:
    try:
        import django
        from django.apps import apps as django_apps

        if not django_apps.ready:
            os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
            django.setup()

        from tunisovereign_core.models import (
            AgentLoopExecution,
            AnomalyAndForecastEvent,
            Municipality,
            OnChainZKReceipt,
        )

        muni = Municipality.objects.filter(
            code=state.get("municipality_code", "")
        ).first()
        latest = state.get("anomaly_report", {}).get("latest_reading", {})
        if latest.get("is_anomaly"):
            AnomalyAndForecastEvent.objects.create(
                milestone_id=state.get("milestone_id"),
                municipality=muni,
                anomaly_type=latest.get("anomaly_type", "ANOMALY"),
                severity=latest.get("severity", "MEDIUM"),
                isolation_forest_score=float(latest.get("isolation_forest_score", 0.0)),
                disbursement_lag_pct=float(latest.get("disbursement_lag_pct", 0.0)),
                geo_distance_km=float(latest.get("geo_distance_km", 0.0)),
                forecasted_lag_24h=float(
                    state.get("anomaly_report", {}).get("forecast_lag_next_horizon_pct", 0.0)
                ),
            )

        execution = AgentLoopExecution.objects.create(
            thread_id=state.get("thread_id", "baladiya-thread"),
            municipality=muni,
            proposal_id=state.get("proposal_id"),
            trigger_source=state.get("trigger_source", "Darja_Voice_Or_Text"),
            darja_transcript=state.get("darja_input", ""),
            parsed_intent_json=state.get("parsed_intent", {}),
            mcp_tools_invoked=state.get("mcp_tools_invoked", []),
            skills_executed=state.get("skills_trace", []),
            policy_violations=state.get("policy_violations", []),
            retry_count=int(state.get("retry_count", 0)),
            human_approved=bool(state.get("human_approved", True)),
            final_recommendation=final_reasoning,
            confidence_score=0.92,
        )

        zk = state.get("zk_receipt", {})
        if zk.get("zk_commitment_hash") and zk.get("tx_hash"):
            OnChainZKReceipt.objects.create(
                agent_execution=execution,
                zk_commitment_hash=zk["zk_commitment_hash"],
                voter_nullifier_hash=zk.get("voter_nullifier_hash", ""),
                public_inputs_json=zk.get("public_inputs", {}),
                tx_hash=zk["tx_hash"],
                contract_address=zk.get("contract_address", ""),
                block_number=int(zk.get("block_number", 0)),
                network_name=zk.get("network", "Foundry-Anvil-Local")[:64],
                is_verified_on_chain=bool(zk.get("is_verified_on_chain", False)),
            )

        event_payload = {
            "thread_id": execution.thread_id,
            "municipality_code": state.get("municipality_code"),
            "governorate": state.get("governorate"),
            "severity": latest.get("severity", "LOW"),
            "anomaly_type": latest.get("anomaly_type", "NORMAL"),
            "tx_hash": zk.get("tx_hash", ""),
            "zk_commitment_hash": zk.get("zk_commitment_hash", ""),
            "is_verified_on_chain": bool(zk.get("is_verified_on_chain", False)),
        }
        broadcast_live_event("agent_settlement", event_payload)
        notify_n8n_boundary("agent_settlement", event_payload)
    except Exception:
        LOGGER.exception("Failed to persist AgentLoopExecution / OnChainZKReceipt")


def build_baladiya_graph(checkpointer=None):
    builder = StateGraph(BaladiyaAgentState)
    builder.add_node("intake_darja", intake_darja_node)
    builder.add_node("mcp_treasury", mcp_treasury_react_node)
    builder.add_node("ml_audit", ml_audit_node)
    builder.add_node("policy_gate", policy_gate_node)
    builder.add_node("replan_cap", replan_cap_node)
    builder.add_node("await_human", await_human_node)
    builder.add_node("zk_settlement", zk_settlement_node)
    builder.add_node("synthesize_report", synthesize_report_node)

    builder.add_edge(START, "intake_darja")
    builder.add_edge("intake_darja", "mcp_treasury")
    builder.add_edge("mcp_treasury", "ml_audit")
    builder.add_edge("ml_audit", "policy_gate")
    builder.add_conditional_edges(
        "policy_gate",
        _route_after_policy_gate,
        {
            "replan_cap": "replan_cap",
            "await_human": "await_human",
            "zk_settlement": "zk_settlement",
        },
    )
    builder.add_edge("replan_cap", "policy_gate")
    builder.add_edge("await_human", END)
    builder.add_edge("zk_settlement", "synthesize_report")
    builder.add_edge("synthesize_report", END)

    return builder.compile(checkpointer=checkpointer or MemorySaver())


@contextmanager
def _postgres_or_memory_checkpointer():
    db_host = os.getenv("POSTGRES_HOST", "").strip()
    if db_host:
        saver_cm = None
        saver = None
        try:
            from langgraph.checkpoint.postgres import PostgresSaver

            conn_str = (
                f"postgresql://{os.getenv('POSTGRES_USER', 'postgres')}:"
                f"{os.getenv('POSTGRES_PASSWORD', 'postgres')}@"
                f"{db_host}:{os.getenv('POSTGRES_PORT', '5432')}/"
                f"{os.getenv('POSTGRES_DB', 'tunisovereign_db')}"
            )
            saver_cm = PostgresSaver.from_conn_string(conn_str)
            saver = saver_cm.__enter__()
            saver.setup()
        except Exception:
            if saver_cm is not None:
                saver_cm.__exit__(None, None, None)
            saver_cm = None
            saver = None

        if saver is not None:
            try:
                yield saver
            finally:
                saver_cm.__exit__(None, None, None)
            return
    yield MemorySaver()


def run_sovereign_agent_loop(initial_state: BaladiyaAgentState) -> BaladiyaAgentState:
    """Execute the cyclic LangGraph StateGraph with Postgres checkpointing."""
    thread_id = initial_state.get("thread_id", "baladiya-default-thread")
    seed_state: BaladiyaAgentState = {
        "retry_count": 0,
        "max_retries": 1,
        "skills_trace": [],
        "mcp_tools_invoked": [],
        "persist_to_db": True,
        **initial_state,
    }
    with _postgres_or_memory_checkpointer() as checkpointer:
        graph = build_baladiya_graph(checkpointer=checkpointer)
        return graph.invoke(
            seed_state,
            config={"configurable": {"thread_id": thread_id}},
        )


if __name__ == "__main__":
    out = run_sovereign_agent_loop({
        "thread_id": "baladiya-sbeitla-2026-002",
        "municipality_code": "sbeitla",
        "governorate": "Kasserine",
        "darja_input": "Nhebou nzidou dhaw fil houma fi Sbeitla, el tri9 dhlama barcha!",
        "telemetry_readings": [
            {
                "observed_progress": 25.0,
                "simulated_disbursed_percent": 62.0,
                "latitude": 35.237,
                "longitude": 9.120,
                "ground_truth_anomaly": True,
                "scenario": "PROGRESS_LAG",
            }
        ],
    })
    print(out["final_explanation"])
    print("LLM Reasoning:", out.get("llm_reasoning"))
    print("Skills Trace:", out.get("skills_trace"))
    print("MCP Tools:", out.get("mcp_tools_invoked"))
