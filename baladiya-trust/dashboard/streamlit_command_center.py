"""Baladiya-Trust Programmatic Command Center (Streamlit + Plotly + Django + LangGraph + Web3)."""

import json
import os
from pathlib import Path
import sys

import django
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

ROOT = Path(__file__).resolve().parents[1]
for p in (str(ROOT), str(ROOT / "backend"), str(ROOT / "protos")):
    if p not in sys.path:
        sys.path.insert(0, p)

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()

from django.core.management import call_command  # noqa: E402
from agent.langgraph_agent import run_sovereign_agent_loop, transcribe_darja_audio  # noqa: E402
from contracts.web3_ledger_client import verify_settlement_on_chain  # noqa: E402
from simulator.baladiya_simulator import generate_readings  # noqa: E402
from tunisovereign_core.funding import preview_budget  # noqa: E402
from tunisovereign_core.ml_anomaly import BaladiyaAnomalyEngine  # noqa: E402
from tunisovereign_core.models import (  # noqa: E402
    AgentLoopExecution,
    AnomalyAndForecastEvent,
    BudgetEnvelope,
    CitizenProposal,
    Milestone,
    MunicipalTelemetryReading,
    Municipality,
    OnChainCommitmentReceipt,
)

st.set_page_config(
    page_title="Baladiya-Trust Command Center (ISG Tunis DS2)",
    layout="wide",
)

st.title("Baladiya-Trust: Participatory Municipal Budgeting & Geo-Verified Public Works")
st.caption(
    "Track 4 — Django 6 (REST + Strawberry GraphQL + gRPC + Channels) | "
    "Groq LangGraph + FastMCP | IsolationForest | Foundry Anvil Salted-Hash Commitments"
)

GOVERNORATE_COORDS = {
    "Kasserine": (35.1676, 8.8365),
    "Sidi Bouzid": (35.0382, 9.4849),
    "Gafsa": (34.4250, 8.7842),
    "Kairouan": (35.6781, 10.0963),
    "Tozeur": (33.9197, 8.1335),
    "Sfax": (34.7406, 10.7603),
    "Tunis": (36.8065, 10.1815),
}

with st.sidebar:
    st.header("System Controls")
    if st.button("Seed Baladiya Demo Data"):
        call_command("seed_baladiya_demo")
        st.success("Demo municipalities, proposals, votes & milestones seeded!")

    muni_codes = list(Municipality.objects.values_list("code", flat=True)) or ["sbeitla"]
    selected_muni = st.selectbox("Active Municipality", muni_codes)
    st.markdown("---")
    st.markdown("**Live Endpoints**")
    st.code(
        "REST:      http://localhost:8000/api/v1/\n"
        "GraphQL:   http://localhost:8000/graphql/\n"
        "WebSocket: ws://localhost:8000/ws/baladiya/stream/\n"
        "gRPC:      localhost:50051\n"
        "Anvil EVM: http://localhost:8545\n"
        "n8n UI:    http://localhost:5678",
        language="text",
    )

# KPI Ribbon
k1, k2, k3, k4, k5 = st.columns(5)
k1.metric("Municipalities", Municipality.objects.count())
k2.metric("Citizen Proposals", CitizenProposal.objects.count())
k3.metric("gRPC Telemetry Rows", MunicipalTelemetryReading.objects.count())
k4.metric("ML Anomalies Logged", AnomalyAndForecastEvent.objects.count())
k5.metric("On-Chain Commitment Receipts", OnChainCommitmentReceipt.objects.count())

tab_map, tab_ml, tab_agent, tab_commitments = st.tabs([
    "1. Tunisian Governorate Geo-Map & QF",
    "2. Telemetry & IsolationForest Metrics",
    "3. Darja Voice/Text LangGraph Console",
    "4. Blockchain & Commitment Verifier",
])

with tab_map:
    st.subheader("Tunisian Municipal Public Works & Telemetry Geo-Map")
    map_rows = []
    for muni in Municipality.objects.all():
        lat, lon = GOVERNORATE_COORDS.get(muni.governorate, (35.237, 9.120))
        map_rows.append({
            "label": f"{muni.name} ({muni.governorate})",
            "lat": lat,
            "lon": lon,
            "category": "Municipality Hub",
            "size": 14,
        })

    for r in MunicipalTelemetryReading.objects.all()[:150]:
        map_rows.append({
            "label": f"Milestone #{r.milestone_id} — {r.scenario} (lag={float(r.simulated_disbursed_percent) - float(r.observed_progress):.1f}%)",
            "lat": float(r.latitude),
            "lon": float(r.longitude),
            "category": f"Telemetry: {r.scenario}",
            "size": 11 if r.ground_truth_anomaly else 6,
        })

    if not map_rows:
        map_rows = [
            {"label": f"{g} Hub", "lat": coords[0], "lon": coords[1], "category": "Municipality Hub", "size": 12}
            for g, coords in GOVERNORATE_COORDS.items()
        ]

    map_df = pd.DataFrame(map_rows)
    fig_map = px.scatter_map(
        map_df,
        lat="lat",
        lon="lon",
        color="category",
        size="size",
        hover_name="label",
        zoom=5.7,
        center={"lat": 35.1, "lon": 9.4},
        map_style="open-street-map",
        height=430,
    )
    fig_map.update_layout(margin={"r": 0, "t": 0, "l": 0, "b": 0})
    st.plotly_chart(fig_map, use_container_width=True)

    st.subheader(f"Quadratic Funding Simulation — {selected_muni}")
    budget = BudgetEnvelope.objects.filter(municipality__code=selected_muni).order_by("-year").first()
    if budget is not None:
        try:
            qf_report = preview_budget(budget.pk)
            c_qf1, c_qf2, c_qf3 = st.columns(3)
            c_qf1.metric("Matching Pool (TND)", f"{qf_report['matching_pool']}")
            c_qf2.metric("Simulated Matching (TND)", f"{qf_report['total_matching_simulated']}")
            c_qf3.metric("Unallocated Pool (TND)", f"{qf_report['unallocated_pool']}")
            if qf_report["proposals"]:
                st.dataframe(pd.DataFrame(qf_report["proposals"]), use_container_width=True)
        except Exception as exc:
            st.warning(f"QF Preview unavailable: {exc}")
    else:
        st.info("Click 'Seed Baladiya Demo Data' in the sidebar to populate municipal budgets and proposals.")

with tab_ml:
    st.subheader("IsolationForest + Rolling Z-Score & Progress-Lag Forecasting")
    engine = BaladiyaAnomalyEngine()

    db_readings = list(
        MunicipalTelemetryReading.objects.order_by("observed_at", "event_id").values(
            "observed_at",
            "observed_progress",
            "simulated_disbursed_percent",
            "latitude",
            "longitude",
            "ground_truth_anomaly",
            "scenario",
        )[:300]
    )

    if db_readings:
        st.caption(f"Analyzing {len(db_readings)} live PostgreSQL readings ingested via gRPC.")
        analysis = engine.analyze_readings(db_readings)
        df_tel = pd.DataFrame(db_readings)
        df_tel["observed_progress"] = df_tel["observed_progress"].astype(float)
        df_tel["simulated_disbursed_percent"] = df_tel["simulated_disbursed_percent"].astype(float)
        df_tel["lag_pct"] = df_tel["simulated_disbursed_percent"] - df_tel["observed_progress"]
        metrics = analysis.get("metrics") or {}
    else:
        st.caption("No gRPC rows in PostgreSQL yet — showing live Baladiya synthetic simulator stream (300 readings).")
        sim_rows = generate_readings(count=300, milestone_id=1, seed=42)
        analysis = engine.analyze_readings(sim_rows, site_lat=35.237, site_lon=9.120)
        df_tel = pd.DataFrame(sim_rows)
        df_tel["lag_pct"] = df_tel["simulated_disbursed_percent"] - df_tel["observed_progress"]
        metrics = analysis["metrics"]

    st.caption(
        f"Model status: {analysis.get('model_status', 'unknown')} | "
        f"IsolationForest applied: {analysis.get('ml_model_applied', False)} "
        "(no per-request refitting; untrained engines use deterministic lag/GPS/rolling-z rules)."
    )
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Precision", f"{metrics['precision']:.4f}" if "precision" in metrics else "n/a")
    m2.metric("Recall", f"{metrics['recall']:.4f}" if "recall" in metrics else "n/a")
    m3.metric("F1-Score", f"{metrics['f1_score']:.4f}" if "f1_score" in metrics else "n/a")
    m4.metric("24h Lag Forecast", f"{analysis['forecast_lag_next_horizon_pct']:.2f}%")

    fig_ts = go.Figure()
    fig_ts.add_trace(go.Scatter(y=df_tel["observed_progress"], mode="lines", name="Observed Works Progress (%)"))
    fig_ts.add_trace(go.Scatter(y=df_tel["simulated_disbursed_percent"], mode="lines", name="Disbursed Tranche (%)"))
    anoms = df_tel[df_tel["ground_truth_anomaly"] == True]  # noqa: E712
    fig_ts.add_trace(go.Scatter(
        x=anoms.index,
        y=anoms["simulated_disbursed_percent"],
        mode="markers",
        name="Injected Anomaly (LAG / GPS)",
        marker={"color": "red", "size": 7},
    ))
    fig_ts.update_layout(height=360, xaxis_title="Reading Index", yaxis_title="Percentage (%)")
    st.plotly_chart(fig_ts, use_container_width=True)

    logged_anomalies = list(
        AnomalyAndForecastEvent.objects.values(
            "id", "milestone_id", "anomaly_type", "severity",
            "disbursement_lag_pct", "geo_distance_km", "forecasted_lag_24h", "detected_at",
        )[:25]
    )
    if logged_anomalies:
        st.dataframe(pd.DataFrame(logged_anomalies), use_container_width=True)

with tab_agent:
    st.subheader("Interactive Tunisian Darja Voice/Text Agent Console (Groq + LangGraph + FastMCP)")
    with st.form("baladiya_agent_form"):
        c1, c2 = st.columns(2)
        darja_text = c1.text_input(
            "Citizen Proposal or Field Alert (Darja / Arabizi / French):",
            "Nhebou nzidou dhaw fil houma fi Sbeitla, el tri9 dhlama barcha!",
        )
        muni_input = c2.selectbox("Municipality Code", muni_codes, index=0)
        uploaded_audio = st.file_uploader("Optional Tunisian Darja Voice Note (.wav / .mp3 / .m4a)", type=["wav", "mp3", "m4a", "ogg"])

        s1, s2, s3 = st.columns(3)
        obs_prog = s1.slider("Observed Field Progress (%)", 0.0, 100.0, 28.0)
        disb_pct = s2.slider("Disbursed Tranche (%)", 0.0, 100.0, 62.0)
        gps_outlier = s3.checkbox("Simulate GPS Location Outlier (Tunis instead of Kasserine)", value=False)
        submitted = st.form_submit_button("Run Cyclic LangGraph + Groq + FastMCP + Commitment")

    if submitted:
        final_text = darja_text
        if uploaded_audio is not None:
            try:
                transcript = transcribe_darja_audio(uploaded_audio.read(), filename=uploaded_audio.name)
                final_text = f"{darja_text} | [Whisper]: {transcript}"
                st.info(f"Whisper Darja Transcript: {transcript}")
            except Exception as exc:
                st.error(f"Audio transcription failed: {exc}")

        lat, lon = (36.8065, 10.1815) if gps_outlier else (35.237, 9.120)
        muni_obj = Municipality.objects.filter(code=muni_input).first()
        gov_name = muni_obj.governorate if muni_obj else "Kasserine"
        first_milestone = Milestone.objects.filter(project__proposal__municipality__code=muni_input).first()

        res = run_sovereign_agent_loop({
            "thread_id": f"ui-baladiya-{pd.Timestamp.utcnow().strftime('%H%M%S')}",
            "trigger_source": "Dashboard_Darja_Console",
            "citizen_identifier": "dashboard_operator",
            "municipality_code": muni_input,
            "governorate": gov_name,
            "milestone_id": first_milestone.pk if first_milestone else None,
            "residency_verified": True,
            "darja_input": final_text,
            "telemetry_readings": [{
                "observed_progress": obs_prog,
                "simulated_disbursed_percent": disb_pct,
                "latitude": lat,
                "longitude": lon,
                "ground_truth_anomaly": (disb_pct - obs_prog > 20.0) or gps_outlier,
                "scenario": "LOCATION_OUTLIER" if gps_outlier else ("PROGRESS_LAG" if disb_pct - obs_prog > 20.0 else "NORMAL"),
            }],
        })
        st.success(res["final_explanation"])
        st.write("**Groq Reasoning:**", res.get("llm_reasoning", ""))
        st.write("**Skills Trace:**", res.get("skills_trace", []))
        st.write("**MCP Tools Invoked:**", res.get("mcp_tools_invoked", []))
        j1, j2, j3 = st.columns(3)
        j1.json(res.get("parsed_intent", {}))
        j2.json(res.get("anomaly_report", {}).get("latest_reading", {}))
        j3.json(res.get("commitment_receipt", {}))

    st.markdown("#### Recent Persisted LangGraph Executions")
    exec_rows = list(
        AgentLoopExecution.objects.values(
            "thread_id", "trigger_source", "retry_count", "skills_executed",
            "policy_violations", "final_recommendation", "created_at",
        )[:15]
    )
    if exec_rows:
        st.dataframe(pd.DataFrame(exec_rows), use_container_width=True)

with tab_commitments:
    st.subheader("TuniSovereignLedger.sol — Salted SHA-256 Commitment Registry (not a ZK verifier)")
    receipts = list(OnChainCommitmentReceipt.objects.select_related("agent_execution")[:20])
    if receipts:
        df_rec = pd.DataFrame([
            {
                "id": r.pk,
                "thread_id": r.agent_execution.thread_id,
                "commitment_hash": r.commitment_hash,
                "nullifier_hash": r.nullifier_hash,
                "tx_hash": r.tx_hash,
                "block_number": r.block_number,
                "contract_address": r.contract_address,
                "network": r.network_name,
                "verified": r.is_verified_on_chain,
            }
            for r in receipts
        ])
        st.dataframe(df_rec, use_container_width=True)

        selected_id = st.selectbox("Select Receipt ID to Verify Directly on Foundry Anvil:", [r.pk for r in receipts])
        if st.button("Verify Commitment Live on EVM Contract"):
            target = next(r for r in receipts if r.pk == selected_id)
            proof_check = verify_settlement_on_chain(
                target.commitment_hash,
                contract_address=target.contract_address or None,
            )
            st.json(proof_check)
    else:
        st.info("Run the Darja Agent Console or gRPC Urgent Audit to anchor a commitment receipt on Foundry Anvil.")
