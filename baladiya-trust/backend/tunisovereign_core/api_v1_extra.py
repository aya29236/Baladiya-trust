"""Additional REST endpoints required by TuniSovereign-AI / Baladiya-Trust specification."""

import json
import os
from pathlib import Path
import sys
from uuid import uuid4

from django.http import StreamingHttpResponse
from django.shortcuts import get_object_or_404
from rest_framework import permissions, serializers
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response

from .ml_anomaly import BaladiyaAnomalyEngine
from .models import (
    AgentLoopExecution,
    AnomalyAndForecastEvent,
    ExternalContextEvent,
    MunicipalTelemetryReading,
    Municipality,
    OnChainZKReceipt,
    StakeholderUser,
)
from .realtime import broadcast_live_event

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.langgraph_agent import run_sovereign_agent_loop, transcribe_darja_audio  # noqa: E402
from contracts.web3_zk_client import verify_settlement_on_chain  # noqa: E402


class DarjaIntentSerializer(serializers.Serializer):
    darja_text = serializers.CharField(required=False, allow_blank=True, max_length=4000)
    municipality_code = serializers.CharField(required=False, default="sbeitla", max_length=32)
    governorate = serializers.CharField(required=False, default="Kasserine", max_length=64)
    proposal_id = serializers.IntegerField(required=False, allow_null=True)
    milestone_id = serializers.IntegerField(required=False, allow_null=True)
    require_human_approval = serializers.BooleanField(required=False, default=False)
    human_approved = serializers.BooleanField(required=False, default=True)
    thread_id = serializers.CharField(required=False, allow_blank=True, max_length=64)


def _scope_by_municipality(queryset, user, muni_lookup: str):
    if user.role == StakeholderUser.Role.NATIONAL_ADMIN:
        return queryset
    if user.municipality_id is None:
        return queryset.none()
    return queryset.filter(**{muni_lookup: user.municipality_id})


@api_view(["POST"])
@permission_classes([permissions.IsAuthenticated])
def darja_intent_endpoint(request):
    """Ingest Tunisian Darja voice audio or text and run the stateful LangGraph loop."""
    serializer = DarjaIntentSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data

    darja_text = (data.get("darja_text") or "").strip()
    audio_file = request.FILES.get("audio")
    if audio_file is not None:
        try:
            transcript = transcribe_darja_audio(audio_file.read(), filename=audio_file.name)
            darja_text = f"{darja_text} {transcript}".strip()
        except Exception as exc:
            return Response({"detail": f"Erreur transcription audio Groq Whisper: {exc}"}, status=400)

    if not darja_text:
        return Response({"detail": "Fournissez 'darja_text' ou un fichier 'audio'."}, status=400)

    muni = None
    if request.user.municipality_id:
        muni = request.user.municipality
    else:
        muni = Municipality.objects.filter(code=data["municipality_code"]).first()

    thread_id = (data.get("thread_id") or "").strip() or f"darja-{uuid4().hex[:10]}"
    result = run_sovereign_agent_loop({
        "thread_id": thread_id,
        "trigger_source": "Darja_Voice" if audio_file is not None else "Darja_Text",
        "citizen_identifier": request.user.username,
        "municipality_code": muni.code if muni else data["municipality_code"],
        "governorate": muni.governorate if muni else data["governorate"],
        "proposal_id": data.get("proposal_id"),
        "milestone_id": data.get("milestone_id"),
        "darja_input": darja_text,
        "require_human_approval": data.get("require_human_approval", False),
        "human_approved": data.get("human_approved", True),
        "persist_to_db": True,
    })

    return Response({
        "thread_id": thread_id,
        "darja_transcript": darja_text,
        "parsed_intent": result.get("parsed_intent", {}),
        "cluster_report": result.get("cluster_report", {}),
        "anomaly_report": result.get("anomaly_report", {}),
        "mcp_allocation": result.get("mcp_allocation", {}),
        "policy_violations": result.get("policy_violations", []),
        "retry_count": result.get("retry_count", 0),
        "awaiting_approval": result.get("awaiting_approval", False),
        "skills_trace": result.get("skills_trace", []),
        "mcp_tools_invoked": result.get("mcp_tools_invoked", []),
        "zk_receipt": result.get("zk_receipt", {}),
        "llm_reasoning": result.get("llm_reasoning", ""),
        "final_explanation": result.get("final_explanation", ""),
    }, status=201)


@api_view(["GET"])
@permission_classes([permissions.IsAuthenticated])
def telemetry_list_endpoint(request):
    qs = MunicipalTelemetryReading.objects.select_related(
        "milestone__project__proposal__municipality"
    ).order_by("-observed_at")
    qs = _scope_by_municipality(qs, request.user, "milestone__project__proposal__municipality_id")
    milestone_id = request.query_params.get("milestone_id")
    if milestone_id:
        qs = qs.filter(milestone_id=milestone_id)

    rows = [
        {
            "event_id": str(r.event_id),
            "milestone_id": r.milestone_id,
            "municipality": r.milestone.project.proposal.municipality.name,
            "observed_at": r.observed_at.isoformat(),
            "observed_progress": float(r.observed_progress),
            "simulated_disbursed_percent": float(r.simulated_disbursed_percent),
            "latitude": float(r.latitude),
            "longitude": float(r.longitude),
            "ground_truth_anomaly": r.ground_truth_anomaly,
            "scenario": r.scenario,
        }
        for r in qs[:200]
    ]
    return Response({"count": len(rows), "results": rows})


@api_view(["GET", "POST"])
@permission_classes([permissions.IsAuthenticated])
def anomalies_endpoint(request):
    if request.method == "POST":
        engine = BaladiyaAnomalyEngine()
        milestone_id = request.data.get("milestone_id")
        if milestone_id:
            readings = list(
                MunicipalTelemetryReading.objects.filter(milestone_id=milestone_id)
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
            if not readings:
                return Response({"detail": "Aucune lecture télémétrique pour ce jalon."}, status=404)
            report = engine.analyze_readings(readings)
            latest = report["latest_reading"]
            metrics = report.get("metrics", {})
            event = AnomalyAndForecastEvent.objects.create(
                milestone_id=milestone_id,
                municipality=request.user.municipality,
                anomaly_type=latest["anomaly_type"],
                severity=latest["severity"],
                isolation_forest_score=float(latest["isolation_forest_score"]),
                disbursement_lag_pct=float(latest["disbursement_lag_pct"]),
                geo_distance_km=float(latest["geo_distance_km"]),
                forecasted_lag_24h=float(report["forecast_lag_next_horizon_pct"]),
                precision_snapshot=metrics.get("precision"),
                recall_snapshot=metrics.get("recall"),
                f1_snapshot=metrics.get("f1_score"),
            )
            broadcast_live_event("anomaly_detected", {
                "id": event.pk,
                "anomaly_type": event.anomaly_type,
                "severity": event.severity,
                "f1_snapshot": event.f1_snapshot,
            })
            return Response({"event_id": event.pk, **report}, status=201)

        benchmark = engine.fit_and_evaluate_synthetic_benchmark()
        return Response(benchmark, status=200)

    qs = AnomalyAndForecastEvent.objects.select_related("municipality", "milestone")
    qs = _scope_by_municipality(qs, request.user, "municipality_id")
    rows = [
        {
            "id": item.pk,
            "milestone_id": item.milestone_id,
            "municipality": item.municipality.name if item.municipality else None,
            "detected_at": item.detected_at.isoformat(),
            "anomaly_type": item.anomaly_type,
            "severity": item.severity,
            "isolation_forest_score": item.isolation_forest_score,
            "disbursement_lag_pct": item.disbursement_lag_pct,
            "geo_distance_km": item.geo_distance_km,
            "forecasted_lag_24h": item.forecasted_lag_24h,
            "precision_snapshot": item.precision_snapshot,
            "recall_snapshot": item.recall_snapshot,
            "f1_snapshot": item.f1_snapshot,
        }
        for item in qs[:100]
    ]
    return Response({"count": len(rows), "results": rows})


@api_view(["GET"])
@permission_classes([permissions.IsAuthenticated])
def zk_receipts_list_endpoint(request):
    qs = OnChainZKReceipt.objects.select_related("agent_execution__municipality")
    qs = _scope_by_municipality(qs, request.user, "agent_execution__municipality_id")
    rows = [
        {
            "id": r.pk,
            "thread_id": r.agent_execution.thread_id,
            "municipality": r.agent_execution.municipality.name if r.agent_execution.municipality else None,
            "zk_commitment_hash": r.zk_commitment_hash,
            "voter_nullifier_hash": r.voter_nullifier_hash,
            "tx_hash": r.tx_hash,
            "contract_address": r.contract_address,
            "block_number": r.block_number,
            "network_name": r.network_name,
            "is_verified_on_chain": r.is_verified_on_chain,
            "public_inputs": r.public_inputs_json,
            "created_at": r.created_at.isoformat(),
        }
        for r in qs[:100]
    ]
    return Response({"count": len(rows), "results": rows})


@api_view(["GET"])
@permission_classes([permissions.IsAuthenticated])
def zk_receipt_verify_endpoint(request, pk):
    qs = _scope_by_municipality(
        OnChainZKReceipt.objects.select_related("agent_execution"),
        request.user,
        "agent_execution__municipality_id",
    )
    receipt = get_object_or_404(qs, pk=pk)
    on_chain = verify_settlement_on_chain(
        receipt.zk_commitment_hash,
        contract_address=receipt.contract_address or None,
    )
    return Response({
        "receipt_id": receipt.pk,
        "zk_commitment_hash": receipt.zk_commitment_hash,
        "tx_hash": receipt.tx_hash,
        "on_chain_check": on_chain,
    })


@api_view(["GET"])
@permission_classes([permissions.IsAuthenticated])
def agent_executions_endpoint(request):
    qs = AgentLoopExecution.objects.select_related("municipality", "zk_receipt")
    qs = _scope_by_municipality(qs, request.user, "municipality_id")
    rows = [
        {
            "id": e.pk,
            "thread_id": e.thread_id,
            "trigger_source": e.trigger_source,
            "municipality": e.municipality.name if e.municipality else None,
            "darja_transcript": e.darja_transcript,
            "parsed_intent": e.parsed_intent_json,
            "mcp_tools_invoked": e.mcp_tools_invoked,
            "skills_executed": e.skills_executed,
            "policy_violations": e.policy_violations,
            "retry_count": e.retry_count,
            "final_recommendation": e.final_recommendation,
            "tx_hash": e.zk_receipt.tx_hash if hasattr(e, "zk_receipt") else None,
            "created_at": e.created_at.isoformat(),
        }
        for e in qs[:50]
    ]
    return Response({"count": len(rows), "results": rows})


@api_view(["GET", "POST"])
@permission_classes([permissions.AllowAny])
def external_context_endpoint(request):
    """Inbound boundary webhook for n8n scheduled Open-Meteo / open-data sync."""
    if request.method == "GET":
        events = [
            {
                "id": e.pk,
                "source": e.source,
                "governorate": e.governorate,
                "municipality_code": e.municipality_code,
                "payload": e.payload_json,
                "received_at": e.received_at.isoformat(),
            }
            for e in ExternalContextEvent.objects.all()[:20]
        ]
        return Response({"count": len(events), "results": events})

    expected_secret = os.getenv("N8N_SHARED_SECRET", "").strip()
    if expected_secret and request.headers.get("X-N8N-Secret", "") != expected_secret:
        return Response({"detail": "Invalid n8n webhook secret."}, status=403)

    event = ExternalContextEvent.objects.create(
        source=str(request.data.get("source", "n8n-open-meteo"))[:64],
        governorate=str(request.data.get("governorate", "Kasserine"))[:64],
        municipality_code=str(request.data.get("municipality_code", "sbeitla"))[:32],
        payload_json=request.data.get("payload", request.data),
    )
    broadcast_live_event("external_context", {
        "id": event.pk,
        "source": event.source,
        "governorate": event.governorate,
        "municipality_code": event.municipality_code,
    })
    return Response({"id": event.pk, "status": "INGESTED"}, status=201)


@api_view(["GET"])
@permission_classes([permissions.IsAuthenticated])
def sse_events_stream(request):
    """Server-Sent Events (SSE) snapshot stream of recent anomalies and ZK receipts."""
    anomalies = list(
        _scope_by_municipality(AnomalyAndForecastEvent.objects.all(), request.user, "municipality_id")
        .values("id", "anomaly_type", "severity", "disbursement_lag_pct", "detected_at")[:5]
    )
    receipts = list(
        _scope_by_municipality(OnChainZKReceipt.objects.all(), request.user, "agent_execution__municipality_id")
        .values("id", "tx_hash", "zk_commitment_hash", "block_number", "is_verified_on_chain")[:5]
    )

    def event_generator():
        yield f"event: anomalies_snapshot\ndata: {json.dumps(anomalies, default=str)}\n\n"
        yield f"event: zk_receipts_snapshot\ndata: {json.dumps(receipts, default=str)}\n\n"

    response = StreamingHttpResponse(event_generator(), content_type="text/event-stream")
    response["Cache-Control"] = "no-cache"
    return response
