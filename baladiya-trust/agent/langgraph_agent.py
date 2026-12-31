"""
Baladiya-Trust Stateful Cyclic LangGraph Agent Loop (ReAct + Plan-and-Solve + Human Gate).

Integrates:
- LangGraph StateGraph with a bounded self-correction cycle that never mutates
  telemetry or anomaly data to pass a policy gate
- PostgreSQL checkpointing via PostgresSaver (with in-process MemorySaver fallback)
- Groq LLM inference (openai/gpt-oss-120b with bind_tools ReAct + whisper-large-v3 Darja STT)
- Custom Python FastMCP Server tools (baladiya_mcp.py)
- 3 Modular Agent Skills (DarjaProposalClustererSkill, QuadraticFundingMathSkill,
  ResidencyCommitmentSkill -- salted SHA-256 commitments, NOT zero-knowledge proofs)
- Real Web3.py + Foundry Anvil salted-commitment anchoring + Django ORM persistence
"""

import json
import logging
import os
import re
import sys
import unicodedata
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, TypedDict

from dotenv import load_dotenv
from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import tool
from langchain_groq import ChatGroq
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, ConfigDict, Field, ValidationError

LOGGER = logging.getLogger("baladiya.agent")

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")
for extra_path in (str(ROOT), str(ROOT / "backend")):
    if extra_path not in sys.path:
        sys.path.insert(0, extra_path)

from tunisovereign_core.ml_anomaly import (  # noqa: E402
    CRITICAL_GEO_DRIFT_KM,
    CRITICAL_LAG_THRESHOLD_PCT,
    BaladiyaAnomalyEngine,
)
from tunisovereign_core.proposal_clusterer_skill import DarjaProposalClustererSkill  # noqa: E402
from tunisovereign_core.realtime import broadcast_live_event, notify_n8n_boundary  # noqa: E402
from tunisovereign_core.residency_commitment_skill import ResidencyCommitmentSkill  # noqa: E402


class ParsedIntent(BaseModel):
    """Strict allowlist of LLM-produced intent fields.

    Identity, role and municipality never come from the model; extra keys are
    dropped by Pydantic and invalid values fall back to the heuristic parser.
    """

    model_config = ConfigDict(extra="ignore")

    detected_dialect: str = Field(default="ar-TN / fr", max_length=64)
    work_category: Literal["LIGHTING", "ROAD", "SCHOOL", "WASTE", "PUBLIC_WORKS"]
    intent_type: Literal[
        "BUDGET_QUESTION",
        "PROPOSAL_SUBMISSION",
        "FIELD_ALERT",
        "PROPOSAL_AND_AUDIT",
    ]
    urgency: Literal["LOW", "MEDIUM", "HIGH"]
    normalized_title: str = Field(max_length=200)


class BaladiyaAgentState(TypedDict, total=False):
    thread_id: str
    trigger_source: str
    citizen_identifier: str
    requested_by_id: int | None
    municipality_code: str
    governorate: str
    flow_type: str
    year: int
    proposal_id: int | None
    milestone_id: int | None
    credits_used: int
    residency_verified: bool
    site_lat: float | None
    site_lon: float | None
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
    tranche_frozen_by_agent: bool
    require_human_approval: bool
    human_approved: bool
    human_approver: str
    human_decision: str
    human_decision_note: str
    awaiting_approval: bool
    execution_status: str
    approved_amount_tnd: float
    budget_cap_tnd: float
    commitment_receipt: dict
    skills_trace: list[str]
    mcp_tools_invoked: list[str]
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


def _load_candidate_proposals(municipality_code: str, exclude_id=None) -> list[dict]:
    """Load real candidate proposals for the server-bound municipality.

    Returns an empty list (never invented sample rows) if the database is not
    available in the current process.
    """
    if not municipality_code:
        return []
    try:
        import django
        from django.apps import apps as django_apps

        if not django_apps.ready:
            os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
            django.setup()
        from tunisovereign_core.models import CitizenProposal, Municipality

        muni = Municipality.objects.filter(code=municipality_code).first()
        if muni is None:
            return []
        qs = CitizenProposal.objects.filter(municipality_id=muni.pk)
        if exclude_id:
            qs = qs.exclude(pk=exclude_id)
        return list(qs.order_by("-created_at").values("id", "municipality_id", "title")[:50])
    except Exception as exc:
        LOGGER.warning(
            "Candidate proposal lookup skipped for municipality=%s: %s",
            municipality_code,
            exc,
        )
        return []


_CATEGORY_KEYWORDS = {
    "LIGHTING": (
        "dhaw", "dhou", "dhaou", "lighting", "eclairage", "lampadaire",
        "lampadaires", "lamp", "led", "lumiere",
    ),
    "ROAD": ("tri9", "route", "routes", "road", "bitumage", "asphalte", "trottoir"),
    "SCHOOL": ("ecole", "ecoles", "school", "lycee", "lycees"),
    "WASTE": ("poubelle", "poubelles", "dechet", "dechets", "waste", "ordure", "ordures"),
}
_BUDGET_QUESTION_KEYWORDS = (
    "qaddech", "geddech", "guidah", "9addech", "kadech", "9adech",
    "combien", "budget", "mizaneya", "how much",
)


def _normalise_for_match(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", (text or "").casefold())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def _contains_keyword(normalised_text: str, keyword: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(keyword)}(?!\w)", normalised_text) is not None


def _heuristic_work_category(normalised_text: str) -> str:
    for category, keywords in _CATEGORY_KEYWORDS.items():
        if any(_contains_keyword(normalised_text, keyword) for keyword in keywords):
            return category
    return "PUBLIC_WORKS"


def _heuristic_intent_type(normalised_text: str) -> str:
    if any(_contains_keyword(normalised_text, keyword) for keyword in _BUDGET_QUESTION_KEYWORDS):
        return "BUDGET_QUESTION"
    return "PROPOSAL_SUBMISSION"


def _format_tnd(value: Decimal) -> str:
    return f"{Decimal(value):,.3f} TND"


def _load_budget_question_facts(
    municipality_code: str,
    year: int,
    work_category: str,
) -> dict[str, Any]:
    """Read budget facts for one server-bound municipality from Django ORM."""
    if not municipality_code:
        return {"status": "NO_MUNICIPALITY"}
    try:
        import django
        from django.apps import apps as django_apps

        if not django_apps.ready:
            os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
            django.setup()
        from django.db.models import Sum
        from tunisovereign_core.models import (
            BudgetEnvelope,
            CitizenProposal,
            Contribution,
            Municipality,
        )

        muni = Municipality.objects.filter(code=municipality_code).first()
        if muni is None:
            return {"status": "MUNICIPALITY_NOT_FOUND", "municipality_code": municipality_code}
        budget = BudgetEnvelope.objects.filter(municipality=muni, year=year).first()
        proposals_qs = CitizenProposal.objects.filter(municipality=muni)
        if budget is not None:
            proposals_qs = proposals_qs.filter(budget=budget)
        proposals = list(
            proposals_qs.only("id", "title", "description", "estimated_cost").order_by("pk")
        )
        keywords = _CATEGORY_KEYWORDS.get(work_category)
        if keywords:
            proposals = [
                proposal for proposal in proposals
                if any(
                    _contains_keyword(
                        _normalise_for_match(f"{proposal.title} {proposal.description}"),
                        keyword,
                    )
                    for keyword in keywords
                )
            ]
        proposal_ids = [proposal.pk for proposal in proposals]
        contributions = {
            row["proposal_id"]: row["total"]
            for row in Contribution.objects.filter(proposal_id__in=proposal_ids)
            .values("proposal_id")
            .annotate(total=Sum("amount"))
        }
        return {
            "status": "AVAILABLE",
            "municipality_name": muni.name,
            "municipality_code": muni.code,
            "year": year,
            "budget_id": budget.pk if budget is not None else None,
            "budget_total": budget.total_amount if budget is not None else None,
            "work_category": work_category,
            "proposals": [
                {
                    "title": proposal.title,
                    "estimated_cost": proposal.estimated_cost,
                    "direct_contributions": contributions.get(proposal.pk),
                }
                for proposal in proposals
            ],
        }
    except Exception as exc:
        LOGGER.warning(
            "Budget question DB lookup failed for municipality=%s year=%s: %s",
            municipality_code,
            year,
            exc,
        )
        return {"status": "UNAVAILABLE", "error": str(exc)}


def _build_budget_question_answer(
    municipality_code: str,
    year: int,
    work_category: str,
) -> str:
    """Build a read-only answer from real database rows; never invent figures."""
    facts = _load_budget_question_facts(municipality_code, year, work_category)
    status = facts.get("status")
    if status == "NO_MUNICIPALITY":
        return "No municipality is bound to this request, so I cannot read a municipal budget figure."
    if status == "MUNICIPALITY_NOT_FOUND":
        return "I could not find this municipality in the budget database, so I cannot give a figure."
    if status != "AVAILABLE":
        return (
            "I could not read the municipal budget data right now, so I cannot give a "
            "budget figure. No number is invented."
        )

    muni_name = facts["municipality_name"]
    budget_total = facts.get("budget_total")
    parts = []
    if budget_total is not None:
        parts.append(
            f"{muni_name} {year}: the municipal budget envelope (matching pool) is "
            f"{_format_tnd(budget_total)}."
        )
    else:
        parts.append(f"No {year} municipal budget envelope is recorded for {muni_name}.")

    proposals = facts.get("proposals") or []
    if work_category == "PUBLIC_WORKS":
        label = "municipal"
        if proposals:
            parts.append("Recorded proposals with budget data:")
        else:
            parts.append("No proposals with budget data are recorded for that envelope.")
    else:
        label = work_category.casefold().replace("_", " ")
        if proposals:
            parts.append(
                f"There is no separate {label}-specific budget line in the database."
            )
        else:
            parts.append(
                f"There is no separate {label}-specific budget line in the database. "
                f"No {label}-related proposal is recorded for that budget."
            )

    if proposals:
        proposal_parts = []
        for proposal in proposals:
            detail_parts = []
            estimated_cost = proposal.get("estimated_cost")
            if estimated_cost is not None:
                detail_parts.append(f"estimated cost {_format_tnd(estimated_cost)}")
            direct = proposal.get("direct_contributions")
            if direct is not None:
                detail_parts.append(f"direct contributions {_format_tnd(direct)}")
            suffix = f" ({'; '.join(detail_parts)})" if detail_parts else ""
            proposal_parts.append(f"'{proposal['title']}'{suffix}")
        if work_category == "PUBLIC_WORKS":
            parts.append("; ".join(proposal_parts) + ".")
        else:
            parts.append(
                f"{label.capitalize()}-related proposals recorded: "
                f"{'; '.join(proposal_parts)}."
            )
    return " ".join(parts)


def intake_darja_node(state: BaladiyaAgentState) -> BaladiyaAgentState:
    """Node 1: Parse Tunisian Darja/French input with Groq LLM + semantic clustering skill."""
    darja_text = state.get("darja_input", "")
    default_muni = state.get("municipality_code", "")
    normalised_text = _normalise_for_match(darja_text)

    parsed = {
        "detected_dialect": "ar-TN / fr",
        "work_category": _heuristic_work_category(normalised_text),
        "intent_type": _heuristic_intent_type(normalised_text),
        "urgency": "HIGH" if any(w in darja_text.lower() for w in ["urgent", "habtet", "retard", "dhaw", "tri9"]) else "MEDIUM",
        "normalized_title": darja_text[:120],
        "llm_provider": "heuristic-fallback",
    }

    llm = _get_groq_llm()
    if llm is not None and darja_text:
        try:
            prompt = (
                "You understand Tunisian Darja, Arabizi, French, and English civic requests "
                "(e.g., dhaw=lighting, tri9=road, houma=neighborhood, qaddech/geddech/guidah=how much cost). "
                "Extract JSON with keys: detected_dialect, "
                "work_category (LIGHTING|ROAD|SCHOOL|WASTE|PUBLIC_WORKS), "
                "intent_type (BUDGET_QUESTION|PROPOSAL_SUBMISSION|FIELD_ALERT|PROPOSAL_AND_AUDIT), "
                "urgency (LOW|MEDIUM|HIGH), normalized_title (accurate French/English civic title). "
                "Do not include municipality, governorate, user or role fields. Return ONLY valid JSON."
            )
            resp = llm.invoke([
                SystemMessage(content=prompt),
                HumanMessage(content=f"Input: {darja_text}"),
            ])
            llm_json = _parse_json_response(str(resp.content))
            validated = ParsedIntent.model_validate(llm_json)
            parsed.update(validated.model_dump())
            parsed["llm_provider"] = f"groq:{os.getenv('GROQ_MODEL', 'openai/gpt-oss-120b')}"
        except (ValueError, TypeError, ValidationError) as exc:
            LOGGER.warning(
                "Groq Darja intent output rejected; using heuristic fallback: %s",
                exc,
            )
            parsed["llm_warning"] = "invalid_model_output_fallback"
        except Exception as exc:
            LOGGER.warning("Groq Darja intent parsing failed; using heuristic fallback: %s", exc, exc_info=True)
            parsed["llm_warning"] = "provider_error_fallback"

    # The audit flow is only entered when the server has a real milestone or
    # explicit telemetry; everything else is a read-only citizen question and
    # never reaches the money policy gate or ledger.
    flow_type = "AUDIT" if (
        state.get("milestone_id") is not None or state.get("telemetry_readings")
    ) else "QUESTION"

    skills = list(state.get("skills_trace", []))
    cluster_skill = DarjaProposalClustererSkill()
    candidates = state.get("candidate_proposals")
    if candidates is None:
        candidates = _load_candidate_proposals(default_muni, exclude_id=state.get("proposal_id"))
    muni_id = candidates[0]["municipality_id"] if candidates else 0
    source_proposal = {
        "id": state.get("proposal_id") or 0,
        "municipality_id": muni_id,
        "title": parsed["normalized_title"] or darja_text,
    }
    cluster_report = cluster_skill.execute(source_proposal, candidates or [], threshold=0.55)
    skills.append("DarjaProposalClustererSkill")

    return {
        "parsed_intent": parsed,
        "flow_type": flow_type,
        "cluster_report": cluster_report,
        "skills_trace": skills,
    }


def _proposal_in_municipality(proposal_id, municipality_code: str) -> bool:
    if proposal_id is None or not municipality_code:
        return False
    try:
        import django
        from django.apps import apps as django_apps

        if not django_apps.ready:
            os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
            django.setup()
        from tunisovereign_core.models import CitizenProposal

        return CitizenProposal.objects.filter(
            pk=int(proposal_id),
            municipality__code=municipality_code,
        ).exists()
    except Exception as exc:
        LOGGER.warning(
            "Proposal scope check failed for proposal_id=%s municipality=%s: %s",
            proposal_id,
            municipality_code,
            exc,
        )
        return False


def _server_bound_tool_args(
    tool_name: str,
    *,
    muni_code: str,
    year: int,
    proposal_id,
) -> dict | None:
    """Bind tool arguments from server state; never trust model-chosen IDs."""
    if tool_name in {"mcp_read_municipal_budget", "mcp_simulate_quadratic_funding"}:
        return {"municipality_code": muni_code, "year": year}
    if tool_name == "mcp_analyze_proposal_funding":
        if not _proposal_in_municipality(proposal_id, muni_code):
            return None
        return {"proposal_id": int(proposal_id)}
    return None


def mcp_treasury_react_node(state: BaladiyaAgentState) -> BaladiyaAgentState:
    """Node 2: ReAct LLM tool-calling over BaladiyaTreasuryMCP tools + QF math skill.

    The LLM chooses *which* tool to call, but all tool arguments (municipality,
    year, proposal_id) are bound from server state.  A model-chosen
    proposal_id or municipality_code is ignored and cannot read another
    municipality's data.
    """
    mcp_tools = list(state.get("mcp_tools_invoked", []))
    skills = list(state.get("skills_trace", []))
    muni_code = state.get("municipality_code", "")
    year = int(state.get("year", 2026))
    proposal_id = state.get("proposal_id")

    allocation: dict[str, Any] = {}
    parsed_intent = state.get("parsed_intent") or {}
    if state.get("flow_type") == "QUESTION" and parsed_intent.get("intent_type") == "BUDGET_QUESTION":
        facts = _load_budget_question_facts(
            muni_code,
            year,
            str(parsed_intent.get("work_category", "PUBLIC_WORKS")),
        )
        budget_total = facts.get("budget_total")
        allocation = {
            "status": "DATABASE_LOOKUP" if facts.get("status") == "AVAILABLE" else facts.get("status", "UNAVAILABLE"),
            "municipality_code": muni_code,
            "municipality": facts.get("municipality_name"),
            "year": year,
            "budget_id": facts.get("budget_id"),
            "matching_pool": str(budget_total) if budget_total is not None else None,
            "proposals": [
                {
                    "title": proposal["title"],
                    "estimated_cost": (
                        str(proposal["estimated_cost"])
                        if proposal.get("estimated_cost") is not None else None
                    ),
                    "direct_contributions": (
                        str(proposal["direct_contributions"])
                        if proposal.get("direct_contributions") is not None else None
                    ),
                }
                for proposal in facts.get("proposals", [])
            ],
        }
        return {
            "mcp_allocation": allocation,
            "mcp_tools_invoked": mcp_tools,
            "skills_trace": skills,
            "approved_amount_tnd": 0.0,
            "budget_cap_tnd": float(budget_total) if budget_total is not None else 0.0,
        }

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
                        f"Inspect the municipal budget and simulate quadratic funding for year={year}."
                    )
                ),
            ]
            ai_msg = llm_with_tools.invoke(messages)
            messages.append(ai_msg)
            for tc in getattr(ai_msg, "tool_calls", []) or []:
                tool_name = tc.get("name")
                tool_fn = MCP_TOOL_MAP.get(tool_name)
                if tool_fn is None:
                    continue
                bound_args = _server_bound_tool_args(
                    tool_name,
                    muni_code=muni_code,
                    year=year,
                    proposal_id=proposal_id,
                )
                if bound_args is None:
                    LOGGER.warning("Rejected MCP tool call %s: server-side scope check failed.", tool_name)
                    messages.append(ToolMessage(
                        content="ERROR: tool call rejected by server-side scope policy",
                        tool_call_id=tc.get("id"),
                    ))
                    continue
                try:
                    tool_out = tool_fn.invoke(bound_args)
                    mcp_tools.append(f"BaladiyaTreasuryMCP::{tool_name}")
                    if isinstance(tool_out, dict):
                        allocation.update(tool_out)
                    messages.append(ToolMessage(content=json.dumps(tool_out), tool_call_id=tc.get("id")))
                except Exception as tool_exc:
                    LOGGER.warning("MCP tool %s failed: %s", tool_name, tool_exc, exc_info=True)
                    messages.append(ToolMessage(content=f"ERROR: {tool_exc}", tool_call_id=tc.get("id")))
        except Exception as exc:
            LOGGER.warning("ReAct tool-calling step failed; falling back to direct MCP call: %s", exc, exc_info=True)

    if not allocation:
        try:
            from mcp_server.baladiya_mcp import analyze_proposal, load_budget, simulate_budget

            if proposal_id is not None and _proposal_in_municipality(proposal_id, muni_code):
                allocation = analyze_proposal(int(proposal_id))
                mcp_tools.append("BaladiyaTreasuryMCP::analyze_proposal_funding")
            else:
                budget_meta = load_budget(muni_code, year)
                allocation = simulate_budget(muni_code, year)
                allocation["budget_meta"] = budget_meta
                mcp_tools.append("BaladiyaTreasuryMCP::simulate_quadratic_funding")
        except Exception as exc:
            LOGGER.exception("MCP treasury lookup failed for municipality=%s year=%s", muni_code, year)
            allocation = {
                "status": "MCP_UNAVAILABLE",
                "municipality_code": muni_code,
                "matching_pool": "0.000",
                "simulated_total": "0.000",
                "error": str(exc),
            }
            mcp_tools.append("BaladiyaTreasuryMCP::unavailable")

    skills.append("QuadraticFundingMathSkill")
    simulated_total = float(
        Decimal(str(allocation.get("simulated_total") or allocation.get("total_matching_simulated") or "0"))
    )
    budget_cap = float(Decimal(str(allocation.get("matching_pool") or "0")))
    # Read-only question flow: figures are for explanation only and must never
    # look like an approved disbursement amount.
    approved_amount = 0.0 if state.get("flow_type") == "QUESTION" else simulated_total

    return {
        "mcp_allocation": allocation,
        "mcp_tools_invoked": mcp_tools,
        "skills_trace": skills,
        "approved_amount_tnd": approved_amount,
        "budget_cap_tnd": budget_cap,
    }


def ml_audit_node(state: BaladiyaAgentState) -> BaladiyaAgentState:
    """Node 3: Run BaladiyaAnomalyEngine (fitted model if available + deterministic rules).

    No synthetic readings are injected when telemetry is absent: the node
    returns an explicit NO_TELEMETRY report and the policy gate fails closed.
    """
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
        except Exception as exc:
            LOGGER.exception("Failed loading telemetry for milestone_id=%s", state.get("milestone_id"))
            return {
                "anomaly_report": {
                    "status": "TELEMETRY_LOAD_ERROR",
                    "error": str(exc),
                    "latest_reading": None,
                    "forecast_lag_next_horizon_pct": None,
                    "metrics": {},
                    "model_status": "unavailable",
                    "ml_model_applied": False,
                    "total_readings": 0,
                    "total_anomalies_detected": 0,
                    "anomalies": [],
                }
            }

    if readings:
        engine = BaladiyaAnomalyEngine()
        report = engine.analyze_readings(
            readings,
            site_lat=state.get("site_lat"),
            site_lon=state.get("site_lon"),
        )
        report["status"] = "AVAILABLE"
        return {"anomaly_report": report}

    return {
        "anomaly_report": {
            "status": "NO_TELEMETRY",
            "latest_reading": None,
            "forecast_lag_next_horizon_pct": None,
            "metrics": {},
            "model_status": "not_run_no_telemetry",
            "ml_model_applied": False,
            "total_readings": 0,
            "total_anomalies_detected": 0,
            "anomalies": [],
        }
    }


def policy_gate_node(state: BaladiyaAgentState) -> BaladiyaAgentState:
    """Node 4: Check budget ceiling and milestone progress/GPS compliance."""
    report = state.get("anomaly_report") or {}
    latest = report.get("latest_reading")
    approved = float(state.get("approved_amount_tnd", 0.0))
    cap = float(state.get("budget_cap_tnd", 0.0))
    mcp_status = str((state.get("mcp_allocation") or {}).get("status", ""))

    violations: list[str] = []
    if report.get("status") != "AVAILABLE" or not isinstance(latest, dict):
        violations.append("MISSING_TELEMETRY")
    else:
        lag = latest.get("disbursement_lag_pct")
        geo_km = latest.get("geo_distance_km")
        if lag is not None and float(lag) > CRITICAL_LAG_THRESHOLD_PCT:
            violations.append(f"PROGRESS_LAG ({float(lag):.1f}% > {CRITICAL_LAG_THRESHOLD_PCT:.1f}%)")
        if geo_km is not None and float(geo_km) > CRITICAL_GEO_DRIFT_KM:
            violations.append(f"LOCATION_OUTLIER ({float(geo_km):.2f}km > {CRITICAL_GEO_DRIFT_KM:.1f}km)")
    if mcp_status == "MCP_UNAVAILABLE":
        violations.append("MCP_DATA_UNAVAILABLE")
    if cap <= 0 or approved > cap:
        violations.append(f"BUDGET_CAP_EXCEEDED ({approved:.2f} > {cap:.2f} TND)")

    return {
        "policy_violations": violations,
        "compliance_ok": len(violations) == 0,
    }


def _route_after_policy_gate(
    state: BaladiyaAgentState,
) -> Literal["replan_cap", "blocked_policy", "await_human", "anchor_settlement"]:
    if not state.get("compliance_ok", False):
        if int(state.get("retry_count", 0)) < int(state.get("max_retries", 1)):
            return "replan_cap"
        return "blocked_policy"
    if state.get("require_human_approval", True) and not state.get("human_approved", False):
        return "await_human"
    return "anchor_settlement"


def replan_cap_node(state: BaladiyaAgentState) -> BaladiyaAgentState:
    """Self-correction loop node.

    Only the *action* (disbursement amount) is adjusted.  The anomaly report and
    telemetry-derived readings are never mutated, so unresolved field anomalies
    continue to fail the policy gate and are blocked/frozen for human review.
    """
    retries = int(state.get("retry_count", 0)) + 1
    cap = float(state.get("budget_cap_tnd", 0.0))
    current_amount = float(state.get("approved_amount_tnd", 0.0))
    violations = list(state.get("policy_violations", []))

    has_budget_violation = any(v.startswith("BUDGET_CAP_EXCEEDED") for v in violations)
    has_field_violation = any(
        v.startswith(("PROGRESS_LAG", "LOCATION_OUTLIER", "MISSING_TELEMETRY", "MCP_DATA_UNAVAILABLE"))
        for v in violations
    )

    adjusted_amount = current_amount
    if has_budget_violation:
        adjusted_amount = min(current_amount, max(cap, 0.0))
    if has_field_violation:
        adjusted_amount = 0.0

    frozen = bool(state.get("tranche_frozen_by_agent", False) or has_field_violation)
    return {
        "retry_count": retries,
        "approved_amount_tnd": adjusted_amount,
        "tranche_frozen_by_agent": frozen,
        "llm_reasoning": (
            f"Self-correction cycle #{retries}: violations {violations} unchanged from telemetry; "
            f"disbursement action adjusted to {adjusted_amount:.2f} TND"
            f"{' (tranche frozen)' if frozen else ''}. Telemetry data was not modified."
        ),
    }


def blocked_policy_node(state: BaladiyaAgentState) -> BaladiyaAgentState:
    """Terminal node for policy violations that cannot be auto-corrected."""
    violations = state.get("policy_violations", [])
    return {
        "awaiting_approval": False,
        "execution_status": "BLOCKED",
        "commitment_receipt": {
            "status": "BLOCKED_POLICY_VIOLATION",
            "commitment_hash": "",
            "tx_hash": "",
            "is_verified_on_chain": False,
        },
        "final_explanation": (
            f"[Baladiya-Trust | Thread {state.get('thread_id')}] "
            f"Blocked by policy gate: {'; '.join(violations) or 'policy violation'}. "
            "No on-chain commitment was anchored."
        ),
    }


def await_human_node(state: BaladiyaAgentState) -> BaladiyaAgentState:
    """Human-in-the-Loop Gate: pause settlement until an auditor/admin decides."""
    return {
        "awaiting_approval": True,
        "execution_status": "AWAITING_APPROVAL",
        "commitment_receipt": {
            "status": "AWAITING_HUMAN_APPROVAL",
            "commitment_hash": "",
            "tx_hash": "",
            "is_verified_on_chain": False,
        },
        "final_explanation": (
            f"[Baladiya-Trust | Thread {state.get('thread_id')}] "
            "Paused at Human/Contract Approval Gate prior to on-chain commitment anchoring. "
            "An authorized REGIONAL_AUDITOR or NATIONAL_ADMIN must record a decision."
        ),
    }


def _route_after_human_gate(state: BaladiyaAgentState) -> Literal["end", "anchor_settlement"]:
    if state.get("awaiting_approval", False):
        return "end"
    if state.get("human_approved", False) and state.get("compliance_ok", False):
        return "anchor_settlement"
    return "end"


def anchor_settlement_node(state: BaladiyaAgentState) -> BaladiyaAgentState:
    """Node 5: Run ResidencyCommitmentSkill + anchor salted commitment on-chain."""
    skills = list(state.get("skills_trace", []))
    commitment_skill = ResidencyCommitmentSkill()
    try:
        receipt = commitment_skill.execute(
            citizen_identifier=state.get("citizen_identifier", "citizen-anonymous"),
            municipality_code=state.get("municipality_code", "sbeitla"),
            governorate=state.get("governorate", "Kasserine"),
            budget_year=int(state.get("year", 2026)),
            residency_verified=bool(state.get("residency_verified", False)),
            credits_used=int(state.get("credits_used", 0)),
            allocated_amount=float(state.get("approved_amount_tnd", 0.0)),
            budget_cap=max(0.0, float(state.get("budget_cap_tnd", 0.0))),
            thread_id=state.get("thread_id", "baladiya-thread-001"),
            anchor_on_chain=True,
        )
    except (ValueError, RuntimeError) as exc:
        LOGGER.warning(
            "Commitment anchoring refused for thread=%s: %s",
            state.get("thread_id"),
            exc,
        )
        return {
            "awaiting_approval": False,
            "execution_status": "ANCHOR_FAILED",
            "commitment_receipt": {
                "status": "COMMITMENT_REFUSED",
                "commitment_hash": "",
                "tx_hash": "",
                "is_verified_on_chain": False,
                "is_zero_knowledge_proof": False,
                "error": str(exc),
            },
            "skills_trace": skills,
            "final_explanation": (
                f"[Baladiya-Trust | Thread {state.get('thread_id')}] "
                f"Settlement was approved but the commitment could not be anchored: {exc}"
            ),
        }
    skills.append(commitment_skill.skill_name)
    anchored = bool(receipt.get("is_verified_on_chain", False))
    receipt["status"] = "ANCHORED_ON_CHAIN" if anchored else "APPROVED_NOT_ANCHORED"
    return {
        "awaiting_approval": False,
        "execution_status": "SETTLED" if anchored else "ANCHOR_FAILED",
        "commitment_receipt": receipt,
        "skills_trace": skills,
    }


def synthesize_report_node(state: BaladiyaAgentState) -> BaladiyaAgentState:
    """Node 6: Synthesize via Groq, persist ORM records, broadcast via Channels & n8n."""
    parsed_intent = state.get("parsed_intent") or {}
    if state.get("flow_type") == "QUESTION" and parsed_intent.get("intent_type") == "BUDGET_QUESTION":
        answer = _build_budget_question_answer(
            state.get("municipality_code", ""),
            int(state.get("year", 2026)),
            str(parsed_intent.get("work_category", "PUBLIC_WORKS")),
        )
        status = state.get("execution_status", "")
        if status in {"", "PENDING"}:
            status = "ANSWERED"
        if state.get("persist_to_db", True):
            updated_state = dict(state)
            updated_state["execution_status"] = status
            _persist_execution_and_notify(updated_state, answer)
        return {
            "llm_reasoning": answer,
            "final_explanation": answer,
            "execution_status": status,
        }

    latest = (state.get("anomaly_report") or {}).get("latest_reading") or {}
    receipt = state.get("commitment_receipt", {})
    summary = (
        f"[Baladiya-Trust | Thread {state.get('thread_id')}] "
        f"Municipality={state.get('municipality_code')} ({state.get('governorate')}). "
        f"Severity={latest.get('severity', 'UNKNOWN')} ({latest.get('anomaly_type', 'UNKNOWN')}). "
        f"Approved={state.get('approved_amount_tnd', 0.0):.2f} TND / Cap={state.get('budget_cap_tnd', 0.0):.2f} TND "
        f"(retries={state.get('retry_count', 0)}). "
        f"Commitment={str(receipt.get('commitment_hash', ''))[:18]}... "
        f"Tx={str(receipt.get('tx_hash', ''))[:18]}... "
        f"(OnChain={receipt.get('is_verified_on_chain', False)}, "
        f"proof_type=hash_commitment_not_zk_proof)."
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
                        "Directly answer the citizen's message or question in clear, helpful English/French (2-3 concise sentences) "
                        "using the real municipal budget pool / quadratic matching figures (in TND) and telemetry status provided. "
                        "Mention the commitment receipt status honestly: it is a salted SHA-256 hash commitment, not a zero-knowledge proof."
                    )
                ),
                HumanMessage(content=context_prompt),
            ])
            reasoning = str(resp.content).strip()
        except Exception as exc:
            LOGGER.warning("Groq synthesis failed; using deterministic summary: %s", exc, exc_info=True)

    final_reasoning = reasoning or summary
    status = state.get("execution_status", "")
    if state.get("flow_type") == "QUESTION" and status in {"", "PENDING"}:
        status = "ANSWERED"
    if state.get("persist_to_db", True):
        updated_state = dict(state)
        if status != state.get("execution_status", ""):
            updated_state["execution_status"] = status
        _persist_execution_and_notify(updated_state, final_reasoning)

    return {
        "llm_reasoning": final_reasoning,
        "final_explanation": summary,
        "execution_status": status,
    }


def _persist_execution_and_notify(state: BaladiyaAgentState, final_reasoning: str) -> None:
    try:
        import django
        from django.apps import apps as django_apps

        if not django_apps.ready:
            os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
            django.setup()

        from django.utils import timezone
        from tunisovereign_core.models import (
            AgentLoopExecution,
            AnomalyAndForecastEvent,
            CitizenProposal,
            Municipality,
            OnChainCommitmentReceipt,
            StakeholderUser,
        )

        muni = Municipality.objects.filter(
            code=state.get("municipality_code", "")
        ).first()
        proposal = None
        if state.get("proposal_id"):
            proposal = CitizenProposal.objects.filter(pk=state.get("proposal_id")).first()
        requested_by = None
        if state.get("requested_by_id"):
            requested_by = StakeholderUser.objects.filter(pk=state.get("requested_by_id")).first()

        thread_id = state.get("thread_id", "baladiya-thread")
        anomaly_report = state.get("anomaly_report") or {}
        latest = anomaly_report.get("latest_reading") or {}
        if latest.get("is_anomaly"):
            lag_value = latest.get("disbursement_lag_pct")
            geo_value = latest.get("geo_distance_km")
            forecast_value = anomaly_report.get("forecast_lag_next_horizon_pct")
            if lag_value is None or geo_value is None or forecast_value is None:
                LOGGER.warning(
                    "Skipping anomaly persistence for thread=%s: incomplete metric payload "
                    "(lag=%r, geo=%r, forecast=%r); refusing to fabricate 0.0 values.",
                    thread_id,
                    lag_value,
                    geo_value,
                    forecast_value,
                )
            else:
                AnomalyAndForecastEvent.objects.create(
                    milestone_id=state.get("milestone_id"),
                    municipality=muni,
                    anomaly_type=latest.get("anomaly_type", "ANOMALY"),
                    severity=latest.get("severity", "MEDIUM"),
                    isolation_forest_score=latest.get("isolation_forest_score"),
                    disbursement_lag_pct=float(lag_value),
                    geo_distance_km=float(geo_value),
                    forecasted_lag_24h=float(forecast_value),
                )
        status = state.get("execution_status")
        if not status or status == "PENDING":
            if state.get("flow_type") == "QUESTION":
                status = "ANSWERED"
            elif state.get("awaiting_approval"):
                status = "AWAITING_APPROVAL"
            elif state.get("human_approved"):
                status = "SETTLED"
            else:
                status = "BLOCKED"

        existing = (
            AgentLoopExecution.objects.filter(thread_id=thread_id)
            .order_by("-created_at")
            .first()
        )
        decision_made = state.get("human_decision") in {"APPROVED", "REJECTED"}
        now = timezone.now()
        execution_fields = {
            "municipality": muni,
            "proposal": proposal,
            "requested_by": requested_by
            if requested_by is not None
            else (existing.requested_by if existing is not None else None),
            "trigger_source": state.get("trigger_source", "Darja_Voice_Or_Text"),
            "darja_transcript": state.get("darja_input", ""),
            "parsed_intent_json": state.get("parsed_intent", {}),
            "mcp_tools_invoked": state.get("mcp_tools_invoked", []),
            "skills_executed": state.get("skills_trace", []),
            "policy_violations": state.get("policy_violations", []),
            "retry_count": int(state.get("retry_count", 0)),
            "human_approved": bool(state.get("human_approved", False)),
            "human_approver": state.get("human_approver", ""),
            "human_decision_note": state.get("human_decision_note", ""),
            "status": status,
            "final_recommendation": final_reasoning,
            "confidence_score": None,
        }
        if decision_made:
            execution_fields["human_decision_at"] = (
                existing.human_decision_at if existing and existing.human_decision_at else now
            )
        if existing is not None:
            for field, value in execution_fields.items():
                setattr(existing, field, value)
            existing.save()
            execution = existing
        else:
            execution = AgentLoopExecution.objects.create(thread_id=thread_id, **execution_fields)

        receipt = state.get("commitment_receipt") or {}
        if receipt.get("commitment_hash") and receipt.get("tx_hash"):
            record = receipt.get("record") or {}
            OnChainCommitmentReceipt.objects.update_or_create(
                agent_execution=execution,
                defaults={
                    "commitment_hash": receipt["commitment_hash"],
                    "nullifier_hash": receipt.get("nullifier_hash", ""),
                    "public_inputs_json": receipt.get("public_inputs", {}),
                    "record_version": str(receipt.get("record_version") or record.get("version") or "")[:16],
                    "record_json": record if isinstance(record, dict) else {},
                    "salt_hex": receipt.get("verification_salt", ""),
                    "commitment_scheme": receipt.get(
                        "commitment_scheme", "SHA-256 salted hash commitment"
                    )[:64],
                    "tx_hash": receipt["tx_hash"],
                    "contract_address": receipt.get("contract_address", ""),
                    "block_number": int(receipt.get("block_number", 0)),
                    "network_name": receipt.get("network", "Foundry-Anvil-Local")[:64],
                    "is_verified_on_chain": bool(receipt.get("is_verified_on_chain", False)),
                },
            )

        event_payload = {
            "thread_id": execution.thread_id,
            "status": execution.status,
            "requested_by_id": execution.requested_by_id,
            "municipality_id": muni.pk if muni else None,
            "municipality_code": muni.code if muni else state.get("municipality_code"),
            "governorate": state.get("governorate"),
            "severity": latest.get("severity", "UNKNOWN"),
            "anomaly_type": latest.get("anomaly_type", "UNKNOWN"),
            "tx_hash": receipt.get("tx_hash", ""),
            "commitment_hash": receipt.get("commitment_hash", ""),
            "is_verified_on_chain": bool(receipt.get("is_verified_on_chain", False)),
        }
        broadcast_live_event("agent_settlement", event_payload)
        notify_n8n_boundary("agent_settlement", event_payload)
    except Exception:
        LOGGER.exception("Failed to persist AgentLoopExecution / OnChainCommitmentReceipt")


def _route_after_treasury(state: BaladiyaAgentState) -> Literal["question", "audit"]:
    """Citizen question flow is read-only: no anomaly gate, no ledger, no money."""
    if state.get("flow_type") == "QUESTION":
        return "question"
    return "audit"


def build_baladiya_graph(checkpointer=None):
    builder = StateGraph(BaladiyaAgentState)
    builder.add_node("intake_darja", intake_darja_node)
    builder.add_node("mcp_treasury", mcp_treasury_react_node)
    builder.add_node("ml_audit", ml_audit_node)
    builder.add_node("policy_gate", policy_gate_node)
    builder.add_node("replan_cap", replan_cap_node)
    builder.add_node("blocked_policy", blocked_policy_node)
    builder.add_node("await_human", await_human_node)
    builder.add_node("anchor_settlement", anchor_settlement_node)
    builder.add_node("synthesize_report", synthesize_report_node)

    builder.add_edge(START, "intake_darja")
    builder.add_edge("intake_darja", "mcp_treasury")
    builder.add_conditional_edges(
        "mcp_treasury",
        _route_after_treasury,
        {
            "question": "synthesize_report",
            "audit": "ml_audit",
        },
    )
    builder.add_edge("ml_audit", "policy_gate")
    builder.add_conditional_edges(
        "policy_gate",
        _route_after_policy_gate,
        {
            "replan_cap": "replan_cap",
            "blocked_policy": "blocked_policy",
            "await_human": "await_human",
            "anchor_settlement": "anchor_settlement",
        },
    )
    builder.add_conditional_edges(
        "await_human",
        _route_after_human_gate,
        {
            "end": END,
            "anchor_settlement": "anchor_settlement",
        },
    )
    builder.add_edge("replan_cap", "policy_gate")
    builder.add_edge("blocked_policy", "synthesize_report")
    builder.add_edge("anchor_settlement", "synthesize_report")
    builder.add_edge("synthesize_report", END)

    return builder.compile(checkpointer=checkpointer or MemorySaver())


_MEMORY_SAVER = MemorySaver()


def _truthy_env(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _memory_fallback_allowed() -> bool:
    return (
        os.getenv("DB_ENGINE", "").strip() == "django.db.backends.sqlite3"
        or _truthy_env("DJANGO_DEBUG")
        or _truthy_env("ALLOW_IN_MEMORY_CHECKPOINTER")
    )


@contextmanager
def _postgres_or_memory_checkpointer():
    db_host = os.getenv("POSTGRES_HOST", "").strip()
    db_engine = os.getenv("DB_ENGINE", "").strip()
    if db_host and db_engine != "django.db.backends.sqlite3":
        saver_cm = None
        saver = None
        try:
            from langgraph.checkpoint.postgres import PostgresSaver

            conn_str = (
                f"postgresql://{os.getenv('POSTGRES_USER', 'postgres')}:"
                f"{os.getenv('POSTGRES_PASSWORD', '')}@"
                f"{db_host}:{os.getenv('POSTGRES_PORT', '5432')}/"
                f"{os.getenv('POSTGRES_DB', 'tunisovereign_db')}"
            )
            saver_cm = PostgresSaver.from_conn_string(conn_str)
            saver = saver_cm.__enter__()
            saver.setup()
        except Exception as exc:
            if saver_cm is not None:
                saver_cm.__exit__(None, None, None)
            saver_cm = None
            saver = None
            if not _memory_fallback_allowed():
                raise RuntimeError(
                    "PostgreSQL LangGraph checkpointer unavailable in production; "
                    "refusing to silently fall back to in-memory state."
                ) from exc
            LOGGER.warning("PostgresSaver unavailable; using explicit dev/test memory fallback: %s", exc)

        if saver is not None:
            try:
                yield saver
            finally:
                saver_cm.__exit__(None, None, None)
            return
    elif not _memory_fallback_allowed():
        raise RuntimeError(
            "Production requires PostgreSQL (POSTGRES_HOST) for the LangGraph checkpointer; "
            "refusing to use in-memory state."
        )
    yield _MEMORY_SAVER


def run_sovereign_agent_loop(initial_state: BaladiyaAgentState) -> BaladiyaAgentState:
    """Execute the cyclic LangGraph StateGraph with Postgres checkpointing.

    Server-side invariants:
      * ``require_human_approval`` is always True.
      * ``human_approved`` is always False at trigger time; only the dedicated
        auditor/admin decision endpoint can resume an awaiting thread.
    """
    thread_id = initial_state.get("thread_id", "baladiya-default-thread")
    seed_state: BaladiyaAgentState = {
        "retry_count": 0,
        "max_retries": 1,
        "skills_trace": [],
        "mcp_tools_invoked": [],
        "persist_to_db": True,
        "residency_verified": False,
        "credits_used": 0,
        "tranche_frozen_by_agent": False,
        "human_approver": "",
        "human_decision": "",
        "human_decision_note": "",
        "awaiting_approval": False,
        "execution_status": "PENDING",
        "commitment_receipt": {},
        **initial_state,
    }
    # Never trust caller-supplied approval gates.
    seed_state["require_human_approval"] = True
    seed_state["human_approved"] = False
    seed_state["human_approver"] = ""
    seed_state["human_decision"] = ""
    seed_state["human_decision_note"] = ""
    seed_state["awaiting_approval"] = False

    with _postgres_or_memory_checkpointer() as checkpointer:
        graph = build_baladiya_graph(checkpointer=checkpointer)
        result = graph.invoke(
            seed_state,
            config={"configurable": {"thread_id": thread_id}},
        )

    if result.get("awaiting_approval") and result.get("persist_to_db", True):
        _persist_execution_and_notify(result, result.get("final_explanation", ""))

    return result


def resume_sovereign_agent_loop(
    thread_id: str,
    approver_username: str,
    approved: bool,
    note: str = "",
) -> BaladiyaAgentState:
    """Resume a thread paused at the human approval gate.

    Only call this after authenticating and authorizing the approver in the
    API layer (REGIONAL_AUDITOR scoped to the municipality, or NATIONAL_ADMIN).
    """
    with _postgres_or_memory_checkpointer() as checkpointer:
        graph = build_baladiya_graph(checkpointer=checkpointer)
        config = {"configurable": {"thread_id": thread_id}, "recursion_limit": 25}
        snapshot = graph.get_state(config)
        values = getattr(snapshot, "values", None) or {}
        if not values:
            raise ValueError("Unknown thread_id.")
        if values.get("execution_status") != "AWAITING_APPROVAL" or not values.get("awaiting_approval"):
            raise ValueError("Thread is not awaiting human approval.")

        decision_update = {
            "human_approved": bool(approved),
            "human_approver": approver_username,
            "human_decision": "APPROVED" if approved else "REJECTED",
            "human_decision_note": note,
            "awaiting_approval": False,
        }
        if approved:
            graph.update_state(config, decision_update, as_node="await_human")
            result = graph.invoke(None, config)
            return result

        rejected_receipt = {
            "status": "REJECTED_BY_HUMAN",
            "commitment_hash": "",
            "tx_hash": "",
            "is_verified_on_chain": False,
        }
        result = {
            **values,
            **decision_update,
            "execution_status": "REJECTED",
            "commitment_receipt": rejected_receipt,
            "final_explanation": (
                f"[Baladiya-Trust | Thread {thread_id}] Rejected by {approver_username} at the human approval gate."
            ),
        }
        graph.update_state(
            config,
            {
                **decision_update,
                "execution_status": "REJECTED",
                "commitment_receipt": rejected_receipt,
                "final_explanation": result["final_explanation"],
            },
            as_node="await_human",
        )
        if values.get("persist_to_db", True):
            _persist_execution_and_notify(result, result["final_explanation"])
        return result


if __name__ == "__main__":
    out = run_sovereign_agent_loop({
        "thread_id": "baladiya-sbeitla-2026-002",
        "municipality_code": "sbeitla",
        "governorate": "Kasserine",
        "residency_verified": True,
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
