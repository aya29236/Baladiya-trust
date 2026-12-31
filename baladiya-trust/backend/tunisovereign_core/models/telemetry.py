from django.conf import settings
from django.db import models

from .organization import Municipality


class MunicipalTelemetryReading(models.Model):
    event_id = models.UUIDField(primary_key=True, editable=False)
    milestone = models.ForeignKey(
        "tunisovereign_core.Milestone",
        on_delete=models.PROTECT,
        related_name="telemetry_readings",
    )
    reported_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="telemetry_readings",
    )
    observed_at = models.DateTimeField(db_index=True)
    observed_progress = models.DecimalField(max_digits=5, decimal_places=2)
    simulated_disbursed_percent = models.DecimalField(max_digits=5, decimal_places=2)
    latitude = models.DecimalField(max_digits=9, decimal_places=6)
    longitude = models.DecimalField(max_digits=9, decimal_places=6)
    ground_truth_anomaly = models.BooleanField(default=False)
    scenario = models.CharField(max_length=32)
    payload_sha256 = models.CharField(max_length=64, editable=False)
    source = models.CharField(max_length=16, default="SIMULATOR", editable=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["observed_at", "event_id"]
        indexes = [models.Index(fields=["milestone", "observed_at"])]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    observed_progress__gte=0, observed_progress__lte=100,
                    simulated_disbursed_percent__gte=0,
                    simulated_disbursed_percent__lte=100,
                ),
                name="telemetry_percentages_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    latitude__gte=-90, latitude__lte=90,
                    longitude__gte=-180, longitude__lte=180,
                ),
                name="telemetry_coordinates_valid",
            ),
        ]


class AnomalyAndForecastEvent(models.Model):
    class Severity(models.TextChoices):
        LOW = "LOW", "Low"
        MEDIUM = "MEDIUM", "Medium"
        CRITICAL = "CRITICAL", "Critical Progress Lag / GPS Outlier"

    milestone = models.ForeignKey(
        "tunisovereign_core.Milestone",
        on_delete=models.PROTECT,
        related_name="anomalies",
        null=True,
        blank=True,
    )
    municipality = models.ForeignKey(
        Municipality,
        on_delete=models.PROTECT,
        related_name="anomalies",
        null=True,
        blank=True,
    )
    detected_at = models.DateTimeField(auto_now_add=True)
    anomaly_type = models.CharField(max_length=64)
    severity = models.CharField(max_length=16, choices=Severity.choices)
    # Null when no trained IsolationForest model was loaded for this inference.
    isolation_forest_score = models.FloatField(null=True, blank=True, default=None)
    disbursement_lag_pct = models.FloatField(default=0.0)
    geo_distance_km = models.FloatField(default=0.0)
    forecasted_lag_24h = models.FloatField(default=0.0)
    precision_snapshot = models.FloatField(null=True, blank=True)
    recall_snapshot = models.FloatField(null=True, blank=True)
    f1_snapshot = models.FloatField(null=True, blank=True)

    class Meta:
        ordering = ["-detected_at"]
        indexes = [
            models.Index(fields=["severity", "-detected_at"]),
            models.Index(fields=["milestone", "-detected_at"]),
        ]

    def __str__(self):
        return f"{self.anomaly_type} ({self.severity})"


class AgentLoopExecution(models.Model):
    class Status(models.TextChoices):
        ANSWERED = "ANSWERED", "Read-only citizen question answered"
        AWAITING_APPROVAL = "AWAITING_APPROVAL", "Awaiting human approval"
        SETTLED = "SETTLED", "Approved and commitment anchored"
        ANCHOR_FAILED = "ANCHOR_FAILED", "Approved but on-chain anchoring failed"
        REJECTED = "REJECTED", "Rejected by human approver"
        BLOCKED = "BLOCKED", "Blocked by policy violation"

    thread_id = models.CharField(max_length=64, db_index=True)
    # Owner of the conversation.  Nullable for legacy/service rows; legacy
    # rows are hidden from citizens by policies.visible_executions().
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="requested_agent_executions",
    )
    municipality = models.ForeignKey(
        Municipality,
        on_delete=models.PROTECT,
        related_name="agent_executions",
        null=True,
        blank=True,
    )
    proposal = models.ForeignKey(
        "tunisovereign_core.CitizenProposal",
        on_delete=models.PROTECT,
        related_name="agent_executions",
        null=True,
        blank=True,
    )
    trigger_source = models.CharField(max_length=64)
    darja_transcript = models.TextField(blank=True)
    parsed_intent_json = models.JSONField(default=dict)
    mcp_tools_invoked = models.JSONField(default=list)
    skills_executed = models.JSONField(default=list)
    policy_violations = models.JSONField(default=list)
    retry_count = models.PositiveSmallIntegerField(default=0)
    human_approved = models.BooleanField(default=False)
    human_approver = models.CharField(max_length=150, blank=True)
    human_decision_at = models.DateTimeField(null=True, blank=True)
    human_decision_note = models.TextField(blank=True)
    status = models.CharField(
        max_length=24,
        choices=Status.choices,
        default=Status.AWAITING_APPROVAL,
    )
    final_recommendation = models.TextField()
    # Deliberately nullable: the project has no calibrated confidence estimator,
    # so we do not fabricate a score.
    confidence_score = models.FloatField(null=True, blank=True, default=None)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["thread_id", "-created_at"])]

    def __str__(self):
        return f"{self.thread_id} ({self.trigger_source})"


class OnChainCommitmentReceipt(models.Model):
    """Anchored salted-commitment receipt.

    Despite the legacy naming in earlier revisions, this is a SHA-256 salted
    commitment anchored on-chain, not a zero-knowledge proof.
    """

    agent_execution = models.OneToOneField(
        AgentLoopExecution,
        on_delete=models.CASCADE,
        related_name="commitment_receipt",
    )
    commitment_hash = models.CharField(max_length=66, unique=True)
    nullifier_hash = models.CharField(max_length=66, blank=True)
    public_inputs_json = models.JSONField(default=dict)
    # Restricted verification material: never returned by public APIs.
    # The salt and canonical record are required to recompute the commitment.
    record_version = models.CharField(max_length=16, blank=True, default="v1")
    record_json = models.JSONField(default=dict, blank=True)
    salt_hex = models.CharField(max_length=128, blank=True)
    commitment_scheme = models.CharField(
        max_length=64,
        default="SHA-256 salted hash commitment",
    )
    tx_hash = models.CharField(max_length=66, unique=True)
    contract_address = models.CharField(max_length=42, blank=True)
    block_number = models.PositiveIntegerField(default=0)
    network_name = models.CharField(max_length=64, default="Foundry-Anvil-Local")
    is_verified_on_chain = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.tx_hash[:14]}... ({self.network_name})"


class ExternalContextEvent(models.Model):
    source = models.CharField(max_length=64, default="n8n-open-meteo")
    governorate = models.CharField(max_length=64, db_index=True)
    municipality_code = models.CharField(max_length=32, blank=True)
    payload_json = models.JSONField(default=dict)
    received_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-received_at"]

    def __str__(self):
        return f"{self.source} - {self.governorate}"
