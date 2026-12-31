"""Additional REST endpoints required by TuniSovereign-AI / Baladiya-Trust specification."""

import hmac
import json
import logging
import os
from pathlib import Path
import sys
from uuid import uuid4

from django.http import StreamingHttpResponse
from django.shortcuts import get_object_or_404
from rest_framework import permissions, serializers
from rest_framework.decorators import (
    api_view,
    permission_classes,
    throttle_classes,
)
from rest_framework.response import Response

from .commitments import public_commitment_receipt, verify_commitment
from .ml_anomaly import BaladiyaAnomalyEngine
from .models import (
    AgentLoopExecution,
    AnomalyAndForecastEvent,
    CitizenProposal,
    ExternalContextEvent,
    Milestone,
    MunicipalTelemetryReading,
    Municipality,
    OnChainCommitmentReceipt,
    StakeholderUser,
)
from .policies import (
    visible_anomalies,
    visible_commitment_receipts,
    visible_executions,
    visible_telemetry,
)
from .realtime import broadcast_live_event
from .throttles import AgentRateThrottle, AudioUploadRateThrottle

LOGGER = logging.getLogger("baladiya.api")

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.langgraph_agent import (  # noqa: E402
    resume_sovereign_agent_loop,
    run_sovereign_agent_loop,
    transcribe_darja_audio,
)
from contracts.web3_ledger_client import verify_settlement_on_chain  # noqa: E402

MAX_AUDIO_BYTES = 5 * 1024 * 1024
ALLOWED_AUDIO_EXTENSIONS = {"mp3", "wav", "ogg", "m4a", "webm"}
ALLOWED_AUDIO_CONTENT_TYPES = {
    "audio/mpeg",
    "audio/mp3",
    "audio/wav",
    "audio/x-wav",
    "audio/ogg",
    "audio/mp4",
    "audio/x-m4a",
    "audio/webm",
    "application/octet-stream",
}
ANOMALY_WRITER_ROLES = {
    StakeholderUser.Role.REGIONAL_AUDITOR,
    StakeholderUser.Role.NATIONAL_ADMIN,
    StakeholderUser.Role.AGENT_SERVICE,
}


class DarjaIntentSerializer(serializers.Serializer):
    darja_text = serializers.CharField(required=False, allow_blank=True, max_length=4000)
    municipality_code = serializers.CharField(required=False, allow_blank=True, max_length=32)
    governorate = serializers.CharField(required=False, allow_blank=True, max_length=64)
    proposal_id = serializers.IntegerField(required=False, allow_null=True)
    milestone_id = serializers.IntegerField(required=False, allow_null=True)


class HumanDecisionSerializer(serializers.Serializer):
    decision = serializers.ChoiceField(choices=["APPROVE", "REJECT"])
    note = serializers.CharField(required=False, allow_blank=True, max_length=2000, default="")


class ExternalContextSerializer(serializers.Serializer):
    source = serializers.CharField(max_length=64, default="n8n-open-meteo")
    governorate = serializers.CharField(max_length=64, default="Kasserine")
    municipality_code = serializers.CharField(max_length=32, default="sbeitla", allow_blank=True)
    payload = serializers.JSONField(default=dict)

    def validate_payload(self, value):
        if not isinstance(value, dict):
            raise serializers.ValidationError("payload doit être un objet JSON.")
        if len(json.dumps(value, default=str)) > 20000:
            raise serializers.ValidationError("payload trop volumineux (max 20 Ko).")
        return value


class IsAuthenticatedOrN8NWebhook(permissions.BasePermission):
    """GET requires an authenticated user; POST is validated by webhook secret in the view."""

    def has_permission(self, request, view):
        if request.method == "POST":
            return True
        return bool(request.user and request.user.is_authenticated)


def _scope_external_events(queryset, user):
    if user.role == StakeholderUser.Role.NATIONAL_ADMIN:
        return queryset
    if user.municipality_id is None or not getattr(user, "municipality", None):
        return queryset.none()
    return queryset.filter(municipality_code=user.municipality.code)


def _validate_audio_upload(upload) -> str | None:
    if upload is None:
        return None
    if upload.size is None or upload.size <= 0:
        return "Fichier audio vide."
    if upload.size > MAX_AUDIO_BYTES:
        return "Fichier audio trop volumineux (max 5 Mo)."
    name = (upload.name or "").lower()
    extension = name.rsplit(".", 1)[1] if "." in name else ""
    if extension not in ALLOWED_AUDIO_EXTENSIONS:
        return "Format audio non pris en charge (mp3, wav, ogg, m4a, webm)."
    content_type = (getattr(upload, "content_type", "") or "").lower().split(";")[0].strip()
    if content_type and content_type not in ALLOWED_AUDIO_CONTENT_TYPES:
        return "Type MIME audio non autorisé."
    return None


@api_view(["POST"])
@permission_classes([permissions.IsAuthenticated])
@throttle_classes([AgentRateThrottle, AudioUploadRateThrottle])
def darja_intent_endpoint(request):
    """Ingest Tunisian Darja voice audio or text and run the stateful LangGraph loop."""
    serializer = DarjaIntentSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data

    darja_text = (data.get("darja_text") or "").strip()
    audio_file = request.FILES.get("audio")
    if audio_file is not None:
        upload_error = _validate_audio_upload(audio_file)
        if upload_error:
            return Response({"detail": upload_error}, status=400)
        try:
            transcript = transcribe_darja_audio(audio_file.read(), filename=audio_file.name)
            darja_text = f"{darja_text} {transcript}".strip()
        except Exception as exc:
            LOGGER.warning("Audio transcription failed: %s", exc, exc_info=True)
            return Response({"detail": "Erreur transcription audio Groq Whisper."}, status=400)

    if not darja_text:
        return Response({"detail": "Fournissez 'darja_text' ou un fichier 'audio'."}, status=400)

    user = request.user
    if user.municipality_id:
        muni = user.municipality
    elif user.role in (
        StakeholderUser.Role.NATIONAL_ADMIN,
        StakeholderUser.Role.AGENT_SERVICE,
    ):
        muni = Municipality.objects.filter(code=data.get("municipality_code", "")).first()
        if muni is None:
            return Response({"detail": "Municipalité introuvable."}, status=400)
    else:
        return Response(
            {"detail": "Votre compte doit être rattaché à une municipalité."},
            status=400,
        )

    proposal_id = data.get("proposal_id")
    milestone_id = data.get("milestone_id")
    if proposal_id is not None:
        proposal = CitizenProposal.objects.filter(pk=proposal_id).first()
        if proposal is None:
            return Response({"detail": "Proposition introuvable."}, status=400)
        if user.role != StakeholderUser.Role.NATIONAL_ADMIN:
            if proposal.municipality_id != muni.id:
                return Response(
                    {"detail": "Cette proposition n'appartient pas à votre municipalité."},
                    status=403,
                )
    if milestone_id is not None:
        milestone = (
            Milestone.objects.select_related("project__proposal")
            .filter(pk=milestone_id)
            .first()
        )
        if milestone is None:
            return Response({"detail": "Jalon introuvable."}, status=400)
        if user.role != StakeholderUser.Role.NATIONAL_ADMIN:
            if milestone.project.proposal.municipality_id != muni.id:
                return Response(
                    {"detail": "Ce jalon n'appartient pas à votre municipalité."},
                    status=403,
                )

    # Thread ids are always server-generated so a caller cannot target/replace
    # another user's checkpointed conversation.
    thread_id = f"darja-{uuid4().hex[:12]}"
    residency_verified = bool(
        user.municipality_id == muni.id
        and (
            user.residency_status == StakeholderUser.ResidencyStatus.VERIFIED
            or user.role
            in (
                StakeholderUser.Role.REGIONAL_AUDITOR,
                StakeholderUser.Role.NATIONAL_ADMIN,
                StakeholderUser.Role.AGENT_SERVICE,
            )
        )
    )
    result = run_sovereign_agent_loop({
        "thread_id": thread_id,
        "trigger_source": "Darja_Voice" if audio_file is not None else "Darja_Text",
        "citizen_identifier": user.username,
        "requested_by_id": user.pk,
        "municipality_code": muni.code,
        "governorate": muni.governorate,
        "proposal_id": proposal_id,
        "milestone_id": milestone_id,
        "darja_input": darja_text,
        "residency_verified": residency_verified,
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
        "execution_status": result.get("execution_status", ""),
        "skills_trace": result.get("skills_trace", []),
        "mcp_tools_invoked": result.get("mcp_tools_invoked", []),
        "commitment_receipt": public_commitment_receipt(
            result.get("commitment_receipt") or {}
        ),
        "llm_reasoning": result.get("llm_reasoning", ""),
        "final_explanation": result.get("final_explanation", ""),
    }, status=201)


@api_view(["POST"])
@permission_classes([permissions.IsAuthenticated])
def agent_execution_decision_endpoint(request, thread_id):
    """Approve or reject a thread paused at the human approval gate.

    Only REGIONAL_AUDITOR (same municipality) or NATIONAL_ADMIN may decide.
    The decision is recorded server-side and cannot be supplied by the darja
    request that created the execution.
    """
    user = request.user
    if user.role not in (
        StakeholderUser.Role.REGIONAL_AUDITOR,
        StakeholderUser.Role.NATIONAL_ADMIN,
    ):
        return Response({"detail": "Rôle non autorisé pour cette décision."}, status=403)

    execution = (
        AgentLoopExecution.objects.select_related("municipality")
        .filter(thread_id=thread_id)
        .order_by("-created_at")
        .first()
    )
    if execution is None:
        return Response({"detail": "Exécution introuvable."}, status=404)
    if user.role == StakeholderUser.Role.REGIONAL_AUDITOR:
        if execution.municipality_id is None or user.municipality_id != execution.municipality_id:
            return Response({"detail": "Cette exécution n'appartient pas à votre municipalité."}, status=403)
    if execution.status != AgentLoopExecution.Status.AWAITING_APPROVAL:
        return Response(
            {"detail": f"Exécution non en attente d'approbation (statut={execution.status})."},
            status=409,
        )

    serializer = HumanDecisionSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    decision = serializer.validated_data["decision"]
    note = serializer.validated_data.get("note", "")

    try:
        result = resume_sovereign_agent_loop(
            thread_id=thread_id,
            approver_username=user.username,
            approved=decision == "APPROVE",
            note=note,
        )
    except ValueError as exc:
        return Response({"detail": str(exc)}, status=400)
    except Exception:
        LOGGER.exception("Failed to resume agent thread %s after human decision", thread_id)
        return Response({"detail": "Erreur lors de la reprise du thread."}, status=500)

    return Response({
        "thread_id": thread_id,
        "status": result.get("execution_status", ""),
        "human_approved": bool(result.get("human_approved", False)),
        "human_approver": result.get("human_approver", ""),
        "awaiting_approval": bool(result.get("awaiting_approval", False)),
        "commitment_receipt": public_commitment_receipt(
            result.get("commitment_receipt") or {}
        ),
        "final_explanation": result.get("final_explanation", ""),
    })


@api_view(["GET"])
@permission_classes([permissions.IsAuthenticated])
def telemetry_list_endpoint(request):
    qs = visible_telemetry(request.user).select_related(
        "milestone__project__proposal__municipality"
    ).order_by("-observed_at")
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
        if request.user.role not in ANOMALY_WRITER_ROLES:
            return Response(
                {"detail": "Rôle non autorisé pour déclencher une analyse d'anomalies."},
                status=403,
            )
        engine = BaladiyaAnomalyEngine()
        milestone_id = request.data.get("milestone_id")
        if milestone_id:
            milestone = (
                Milestone.objects.select_related("project__proposal__municipality")
                .filter(pk=milestone_id)
                .first()
            )
            if milestone is None:
                return Response({"detail": "Jalon introuvable."}, status=404)
            if (
                request.user.role != StakeholderUser.Role.NATIONAL_ADMIN
                and request.user.municipality_id != milestone.project.proposal.municipality_id
            ):
                return Response(
                    {"detail": "Ce jalon n'appartient pas à votre municipalité."},
                    status=403,
                )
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
            event_municipality = milestone.project.proposal.municipality
            event = AnomalyAndForecastEvent.objects.create(
                milestone=milestone,
                municipality=event_municipality,
                anomaly_type=latest["anomaly_type"],
                severity=latest["severity"],
                isolation_forest_score=latest.get("isolation_forest_score"),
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
                "municipality_id": event_municipality.pk,
                "municipality_code": event_municipality.code,
            })
            return Response({"event_id": event.pk, **report}, status=201)

        benchmark = engine.fit_and_evaluate_synthetic_benchmark()
        return Response(benchmark, status=200)

    qs = visible_anomalies(request.user).select_related("municipality", "milestone")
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
def commitment_receipts_list_endpoint(request):
    qs = visible_commitment_receipts(request.user).select_related(
        "agent_execution__municipality"
    )
    rows = [
        {
            "id": r.pk,
            "thread_id": r.agent_execution.thread_id,
            "municipality": r.agent_execution.municipality.name if r.agent_execution.municipality else None,
            "commitment_hash": r.commitment_hash,
            "nullifier_hash": r.nullifier_hash,
            "commitment_scheme": r.commitment_scheme or "SHA-256 salted hash commitment",
            "is_zero_knowledge_proof": False,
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
def commitment_receipt_verify_endpoint(request, pk):
    receipt = get_object_or_404(
        visible_commitment_receipts(request.user).select_related("agent_execution"),
        pk=pk,
    )
    recomputed_matches = bool(
        receipt.record_json
        and receipt.salt_hex
        and verify_commitment(
            receipt.record_json, receipt.salt_hex, receipt.commitment_hash
        )
    )
    on_chain = verify_settlement_on_chain(
        receipt.commitment_hash,
        contract_address=receipt.contract_address or None,
    )
    return Response({
        "receipt_id": receipt.pk,
        "commitment_hash": receipt.commitment_hash,
        "commitment_scheme": receipt.commitment_scheme or "SHA-256 salted hash commitment",
        "is_zero_knowledge_proof": False,
        "commitment_recomputation_valid": recomputed_matches,
        "tx_hash": receipt.tx_hash,
        "on_chain_check": on_chain,
    })


@api_view(["GET"])
@permission_classes([permissions.IsAuthenticated])
def agent_executions_endpoint(request):
    qs = visible_executions(request.user).select_related("municipality", "commitment_receipt")
    rows = [
        {
            "id": e.pk,
            "thread_id": e.thread_id,
            "trigger_source": e.trigger_source,
            "municipality": e.municipality.name if e.municipality else None,
            "status": e.status,
            "darja_transcript": e.darja_transcript,
            "parsed_intent": e.parsed_intent_json,
            "mcp_tools_invoked": e.mcp_tools_invoked,
            "skills_executed": e.skills_executed,
            "policy_violations": e.policy_violations,
            "retry_count": e.retry_count,
            "human_approved": e.human_approved,
            "human_approver": e.human_approver,
            "confidence_score": e.confidence_score,
            "final_recommendation": e.final_recommendation,
            "tx_hash": (
                e.commitment_receipt.tx_hash
                if hasattr(e, "commitment_receipt")
                else None
            ),
            "created_at": e.created_at.isoformat(),
        }
        for e in qs[:50]
    ]
    return Response({"count": len(rows), "results": rows})


@api_view(["GET", "POST"])
@permission_classes([IsAuthenticatedOrN8NWebhook])
def external_context_endpoint(request):
    """Boundary endpoint: authenticated read + secret-authenticated n8n webhook write."""
    if request.method == "GET":
        if not request.user or not request.user.is_authenticated:
            return Response({"detail": "Authentification requise."}, status=401)
        if request.user.role not in StakeholderUser.Role.values:
            return Response({"detail": "Rôle non autorisé."}, status=403)
        qs = _scope_external_events(
            ExternalContextEvent.objects.all(), request.user
        )
        events = [
            {
                "id": e.pk,
                "source": e.source,
                "governorate": e.governorate,
                "municipality_code": e.municipality_code,
                "payload": e.payload_json,
                "received_at": e.received_at.isoformat(),
            }
            for e in qs[:20]
        ]
        return Response({"count": len(events), "results": events})

    expected_secret = os.getenv("N8N_SHARED_SECRET", "").strip()
    if not expected_secret or expected_secret in {
        "change-me-in-production",
        "replace-with-shared-webhook-secret",
    }:
        LOGGER.error("N8N_SHARED_SECRET is not configured; rejecting inbound n8n webhook.")
        return Response(
            {"detail": "Webhook secret is not configured on the server."},
            status=503,
        )
    provided_secret = request.headers.get("X-N8N-Secret", "")
    # Compare bytes so malformed/non-ASCII headers return 403 instead of raising
    # TypeError inside hmac.compare_digest (str-only comparison requires ASCII).
    if not provided_secret or not hmac.compare_digest(
        provided_secret.encode("utf-8", errors="replace"),
        expected_secret.encode("utf-8", errors="replace"),
    ):
        return Response({"detail": "Invalid n8n webhook secret."}, status=403)

    serializer = ExternalContextSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    event = ExternalContextEvent.objects.create(
        source=data["source"][:64],
        governorate=data["governorate"][:64],
        municipality_code=data["municipality_code"][:32],
        payload_json=data["payload"],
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
    """Server-Sent Events (SSE) snapshot stream of recent anomalies and commitment receipts."""
    anomalies = list(
        visible_anomalies(request.user)
        .values("id", "anomaly_type", "severity", "disbursement_lag_pct", "detected_at")[:5]
    )
    receipts = list(
        visible_commitment_receipts(request.user)
        .values("id", "tx_hash", "commitment_hash", "block_number", "is_verified_on_chain")[:5]
    )

    def event_generator():
        yield f"event: anomalies_snapshot\ndata: {json.dumps(anomalies, default=str)}\n\n"
        yield f"event: commitment_receipts_snapshot\ndata: {json.dumps(receipts, default=str)}\n\n"

    response = StreamingHttpResponse(event_generator(), content_type="text/event-stream")
    response["Cache-Control"] = "no-cache"
    return response
