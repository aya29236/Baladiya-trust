"""Local gRPC ingestion & urgent audit of simulated municipal telemetry, protected by JWT."""

import argparse
from concurrent import futures
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import sys
from uuid import UUID, uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "protos"))
sys.path.insert(0, str(ROOT / "backend"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django

django.setup()

import grpc
import baladiya_pb2 as pb
import baladiya_pb2_grpc as rpc
from django.db import DatabaseError, close_old_connections
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError

from agent.langgraph_agent import run_sovereign_agent_loop
from tunisovereign_core.ml_anomaly import BaladiyaAnomalyEngine
from tunisovereign_core.models import (
    AnomalyAndForecastEvent,
    Milestone,
    MunicipalTelemetryReading,
    StakeholderUser,
)
from tunisovereign_core.realtime import broadcast_live_event, notify_n8n_boundary

LOGGER = logging.getLogger("baladiya.grpc")
SCENARIOS = {"NORMAL", "PROGRESS_LAG", "LOCATION_OUTLIER"}


def authenticate(context, allowed_roles=None):
    allowed = allowed_roles or {StakeholderUser.Role.AGENT_SERVICE}
    headers = [value for key, value in context.invocation_metadata() if key == "authorization"]
    parts = headers[0].split() if len(headers) == 1 else []
    if len(parts) != 2 or parts[0].lower() != "bearer":
        context.abort(grpc.StatusCode.UNAUTHENTICATED, "JWT Bearer requis.")
    try:
        authentication = JWTAuthentication()
        token = authentication.get_validated_token(parts[1])
        user = authentication.get_user(token)
    except (AuthenticationFailed, InvalidToken, TokenError):
        context.abort(grpc.StatusCode.UNAUTHENTICATED, "JWT invalide ou expire.")
    if user.role not in allowed or user.municipality_id is None:
        context.abort(grpc.StatusCode.PERMISSION_DENIED, "Role ou municipalite non autorise.")
    return user, token


def normalized_reading(message, user, context):
    try:
        event_id = UUID(message.event_id)
        observed_at = datetime.fromisoformat(message.observed_at.replace("Z", "+00:00"))
        if observed_at.tzinfo is None or observed_at.utcoffset() is None:
            raise ValueError("Date sans fuseau horaire")
        observed_at = observed_at.astimezone(timezone.utc)
        if observed_at > datetime.now(timezone.utc) + timedelta(minutes=5):
            raise ValueError("Date future")
    except (ValueError, TypeError, OverflowError):
        context.abort(grpc.StatusCode.INVALID_ARGUMENT, "UUID ou date ISO 8601 avec fuseau invalide.")

    fields = [
        (message.observed_progress, 0, 100),
        (message.simulated_disbursed_percent, 0, 100),
        (message.latitude, -90, 90),
        (message.longitude, -180, 180),
    ]
    if any(not math.isfinite(value) or not low <= value <= high for value, low, high in fields):
        context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Pourcentage ou coordonnees invalides.")
    if message.scenario not in SCENARIOS:
        context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Scenario inconnu.")
    if message.milestone_id < 1 or not Milestone.objects.filter(
        pk=message.milestone_id,
        project__proposal__municipality_id=user.municipality_id,
    ).exists():
        context.abort(grpc.StatusCode.PERMISSION_DENIED, "Jalon inexistant ou hors municipalite.")

    def decimal(value, places):
        return Decimal(str(value)).quantize(Decimal(places), rounding=ROUND_HALF_UP)

    values = {
        "milestone_id": message.milestone_id,
        "reported_by_id": user.pk,
        "observed_at": observed_at,
        "observed_progress": decimal(message.observed_progress, "0.01"),
        "simulated_disbursed_percent": decimal(message.simulated_disbursed_percent, "0.01"),
        "latitude": decimal(message.latitude, "0.000001"),
        "longitude": decimal(message.longitude, "0.000001"),
        "ground_truth_anomaly": message.ground_truth_anomaly,
        "scenario": message.scenario,
        "source": "SIMULATOR",
    }
    canonical = json.dumps(
        {"event_id": str(event_id), **values},
        default=str, sort_keys=True, separators=(",", ":"),
    )
    values["payload_sha256"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return event_id, values


def _evaluate_and_trigger(milestone_ids: set[int], user) -> tuple[bool, str]:
    anomaly_triggered = False
    agent_thread_id = ""
    engine = BaladiyaAnomalyEngine()

    for milestone_id in sorted(milestone_ids):
        rows = list(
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
        if not rows:
            continue
        analysis = engine.analyze_readings(rows)
        latest = analysis["latest_reading"]
        metrics = analysis.get("metrics", {})

        broadcast_live_event("telemetry_batch", {
            "milestone_id": milestone_id,
            "municipality_id": user.municipality_id,
            "total_readings": analysis["total_readings"],
            "latest": latest,
            "metrics": metrics,
        })

        if latest["is_anomaly"] or analysis["total_anomalies_detected"] > 0:
            AnomalyAndForecastEvent.objects.create(
                milestone_id=milestone_id,
                municipality_id=user.municipality_id,
                anomaly_type=latest["anomaly_type"] if latest["is_anomaly"] else "STREAM_ANOMALY_CLUSTER",
                severity=latest["severity"] if latest["is_anomaly"] else "CRITICAL",
                isolation_forest_score=latest.get("isolation_forest_score"),
                disbursement_lag_pct=float(latest["disbursement_lag_pct"]),
                geo_distance_km=float(latest["geo_distance_km"]),
                forecasted_lag_24h=float(analysis["forecast_lag_next_horizon_pct"]),
                precision_snapshot=metrics.get("precision"),
                recall_snapshot=metrics.get("recall"),
                f1_snapshot=metrics.get("f1_score"),
            )

            anomaly_triggered = True
            agent_thread_id = f"grpc-auto-m{milestone_id}-{uuid4().hex[:6]}"
            milestone = Milestone.objects.select_related("project__proposal__municipality").get(pk=milestone_id)
            muni = milestone.project.proposal.municipality

            agent_result = run_sovereign_agent_loop({
                "thread_id": agent_thread_id,
                "trigger_source": "gRPC_Anomaly",
                "citizen_identifier": user.username,
                "municipality_code": muni.code,
                "governorate": muni.governorate,
                "proposal_id": milestone.project.proposal_id,
                "milestone_id": milestone_id,
                "residency_verified": True,
                "darja_input": (
                    f"Alerte gRPC automatique jalon {milestone_id} ({muni.name}): "
                    f"anomalies détectées ({analysis['total_anomalies_detected']}/{analysis['total_readings']}), "
                    f"lag={latest['disbursement_lag_pct']}%."
                ),
                "telemetry_readings": rows[-60:],
            })
            notify_n8n_boundary("grpc_critical_anomaly", {
                "milestone_id": milestone_id,
                "municipality_id": muni.pk,
                "municipality_code": muni.code,
                "severity": "CRITICAL",
                "anomaly_type": latest["anomaly_type"],
                "thread_id": agent_thread_id,
                "tx_hash": agent_result.get("commitment_receipt", {}).get("tx_hash", ""),
            })
    return anomaly_triggered, agent_thread_id


class BaladiyaTelemetryService(rpc.BaladiyaTelemetryServicer):
    def StreamReadings(self, request_iterator, context):
        close_old_connections()
        accepted = duplicates = 0
        touched_milestones: set[int] = set()
        try:
            user, token = authenticate(context)
            for index, message in enumerate(request_iterator, start=1):
                if index > 10000:
                    context.abort(grpc.StatusCode.RESOURCE_EXHAUSTED, "Maximum 10000 lectures par flux.")
                if not context.is_active():
                    break
                try:
                    token.check_exp()
                except TokenError:
                    context.abort(grpc.StatusCode.UNAUTHENTICATED, "JWT expire pendant le flux.")
                event_id, values = normalized_reading(message, user, context)
                reading, created = MunicipalTelemetryReading.objects.get_or_create(
                    event_id=event_id, defaults=values,
                )
                touched_milestones.add(message.milestone_id)
                if created:
                    accepted += 1
                elif reading.payload_sha256 == values["payload_sha256"] and reading.reported_by_id == user.pk:
                    duplicates += 1
                else:
                    context.abort(grpc.StatusCode.ALREADY_EXISTS, "UUID deja utilise pour un autre releve.")

            anomaly_triggered, thread_id = _evaluate_and_trigger(touched_milestones, user)
            LOGGER.info(
                "Flux termine: accepted=%s duplicates=%s anomaly_triggered=%s",
                accepted, duplicates, anomaly_triggered,
            )
            return pb.IngestionSummary(
                accepted=accepted,
                duplicates=duplicates,
                message="Lectures simulees enregistrees et evaluees dans Django.",
                anomaly_triggered=anomaly_triggered,
                agent_thread_id=thread_id,
            )
        except DatabaseError:
            LOGGER.exception("Erreur de base pendant l'ingestion")
            context.abort(grpc.StatusCode.INTERNAL, "Verifiez PostgreSQL et les migrations.")
        finally:
            close_old_connections()

    def TriggerUrgentAudit(self, request, context):
        close_old_connections()
        try:
            user, _ = authenticate(
                context,
                allowed_roles={
                    StakeholderUser.Role.AGENT_SERVICE,
                    StakeholderUser.Role.REGIONAL_AUDITOR,
                    StakeholderUser.Role.NATIONAL_ADMIN,
                },
            )
            milestone = Milestone.objects.select_related("project__proposal__municipality").filter(
                pk=request.milestone_id
            ).first()
            if milestone is None:
                context.abort(grpc.StatusCode.NOT_FOUND, "Jalon introuvable.")
            muni = milestone.project.proposal.municipality
            if (
                user.role != StakeholderUser.Role.NATIONAL_ADMIN
                and user.municipality_id != muni.pk
            ):
                context.abort(grpc.StatusCode.PERMISSION_DENIED, "Jalon hors municipalite.")
            thread_id = f"grpc-urgent-m{milestone.pk}-{uuid4().hex[:6]}"
            res = run_sovereign_agent_loop({
                "thread_id": thread_id,
                "trigger_source": "gRPC_UrgentAudit",
                "citizen_identifier": user.username,
                "municipality_code": muni.code,
                "governorate": muni.governorate,
                "proposal_id": milestone.project.proposal_id,
                "milestone_id": milestone.pk,
                "residency_verified": True,
                "darja_input": request.reason or f"Urgent audit requested for milestone {milestone.pk}",
            })
            receipt = res.get("commitment_receipt", {})
            awaiting = bool(res.get("awaiting_approval"))
            return pb.AuditResponse(
                status=(
                    "AWAITING_HUMAN_APPROVAL"
                    if awaiting
                    else ("VERIFIED_AND_ANCHORED" if receipt.get("is_verified_on_chain") else "AUDITED")
                ),
                tx_hash=receipt.get("tx_hash", ""),
                thread_id=thread_id,
            )
        finally:
            close_old_connections()


def _truthy(value: str) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def build_server(
    bind="127.0.0.1:50051",
    *,
    tls_cert_file: str = "",
    tls_key_file: str = "",
    allow_insecure_local: bool = False,
):
    """Build the gRPC server with TLS unless the explicit local override is set.

    TLS is mandatory by default: provide certificate/key files (or the
    GRPC_TLS_CERT_FILE / GRPC_TLS_KEY_FILE env vars).  The insecure transport is
    only used when ``allow_insecure_local`` / ``GRPC_ALLOW_INSECURE_LOCAL=true``
    is explicitly set AND the bind address is loopback.
    """
    server = grpc.server(
        futures.ThreadPoolExecutor(max_workers=8),
        options=[("grpc.max_receive_message_length", 64 * 1024)],
    )
    rpc.add_BaladiyaTelemetryServicer_to_server(BaladiyaTelemetryService(), server)

    cert_file = tls_cert_file or os.environ.get("GRPC_TLS_CERT_FILE", "").strip()
    key_file = tls_key_file or os.environ.get("GRPC_TLS_KEY_FILE", "").strip()
    if cert_file or key_file:
        if not (cert_file and key_file):
            raise RuntimeError("Both GRPC_TLS_CERT_FILE and GRPC_TLS_KEY_FILE are required for TLS.")
        with open(cert_file, "rb") as cert_handle:
            cert_chain = cert_handle.read()
        with open(key_file, "rb") as key_handle:
            private_key = key_handle.read()
        credentials = grpc.ssl_server_credentials([(private_key, cert_chain)])
        port = server.add_secure_port(bind, credentials)
    else:
        host = bind.rsplit(":", 1)[0]
        explicit = allow_insecure_local or _truthy(os.environ.get("GRPC_ALLOW_INSECURE_LOCAL", ""))
        if not explicit:
            raise RuntimeError(
                "gRPC TLS is required: set GRPC_TLS_CERT_FILE and GRPC_TLS_KEY_FILE "
                "(or explicitly opt into insecure local mode with GRPC_ALLOW_INSECURE_LOCAL=true)."
            )
        if host not in {"127.0.0.1", "localhost", "::1"}:
            LOGGER.warning(
                "gRPC insecure local override active on non-loopback bind %s; "
                "restrict the container port to 127.0.0.1 and enable TLS outside local development.",
                bind,
            )
        port = server.add_insecure_port(bind)
    if not port:
        raise RuntimeError("Impossible d'ouvrir le port gRPC.")
    return server, port


def main():
    parser = argparse.ArgumentParser(description="Serveur gRPC local Baladiya")
    parser.add_argument("--bind", default=os.environ.get("GRPC_BIND", "127.0.0.1:50051"))
    parser.add_argument("--tls-cert", default=os.environ.get("GRPC_TLS_CERT_FILE", ""))
    parser.add_argument("--tls-key", default=os.environ.get("GRPC_TLS_KEY_FILE", ""))
    parser.add_argument(
        "--allow-insecure-local",
        action="store_true",
        default=_truthy(os.environ.get("GRPC_ALLOW_INSECURE_LOCAL", "")),
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    server, _ = build_server(
        args.bind,
        tls_cert_file=args.tls_cert,
        tls_key_file=args.tls_key,
        allow_insecure_local=args.allow_insecure_local,
    )
    server.start()
    print(f"Serveur gRPC pret sur {args.bind} - Ctrl+C pour arreter", flush=True)
    try:
        server.wait_for_termination()
    except KeyboardInterrupt:
        server.stop(grace=2).wait()


if __name__ == "__main__":
    main()
