"""Central visibility and permission policies.

Every read path (REST, GraphQL, SSE, WebSocket, verification endpoints) must
scope private records through these helpers instead of re-implementing role
checks.  Identity, role and municipality are always taken from the
authenticated user object, never from request data.
"""

from .models import (
    AgentLoopExecution,
    AnomalyAndForecastEvent,
    MunicipalTelemetryReading,
    OnChainCommitmentReceipt,
    StakeholderUser,
)


def _known_role(user) -> bool:
    return bool(
        user
        and getattr(user, "is_authenticated", False)
        and user.role in StakeholderUser.Role.values
    )


def visible_executions(user):
    """Executions a user is allowed to read.

    * NATIONAL_ADMIN: all
    * REGIONAL_AUDITOR / AGENT_SERVICE: own municipality
    * COOP_MEMBER: only executions they requested; legacy rows without an
      owner are hidden from citizens.
    """
    qs = AgentLoopExecution.objects.all()
    if not _known_role(user):
        return qs.none()
    if user.role == StakeholderUser.Role.NATIONAL_ADMIN:
        return qs
    if user.municipality_id is None:
        return qs.none()
    if user.role in (
        StakeholderUser.Role.REGIONAL_AUDITOR,
        StakeholderUser.Role.AGENT_SERVICE,
    ):
        return qs.filter(municipality_id=user.municipality_id)
    if user.role == StakeholderUser.Role.COOP_MEMBER:
        return qs.filter(requested_by=user, municipality_id=user.municipality_id)
    return qs.none()


def visible_commitment_receipts(user):
    """Commitment receipts inherit visibility from their execution."""
    qs = OnChainCommitmentReceipt.objects.all()
    if not _known_role(user):
        return qs.none()
    if user.role == StakeholderUser.Role.NATIONAL_ADMIN:
        return qs
    if user.municipality_id is None:
        return qs.none()
    if user.role in (
        StakeholderUser.Role.REGIONAL_AUDITOR,
        StakeholderUser.Role.AGENT_SERVICE,
    ):
        return qs.filter(agent_execution__municipality_id=user.municipality_id)
    if user.role == StakeholderUser.Role.COOP_MEMBER:
        return qs.filter(
            agent_execution__requested_by=user,
            agent_execution__municipality_id=user.municipality_id,
        )
    return qs.none()


def visible_anomalies(user):
    qs = AnomalyAndForecastEvent.objects.all()
    if not _known_role(user):
        return qs.none()
    if user.role == StakeholderUser.Role.NATIONAL_ADMIN:
        return qs
    if user.municipality_id is None:
        return qs.none()
    return qs.filter(municipality_id=user.municipality_id)


def visible_telemetry(user):
    qs = MunicipalTelemetryReading.objects.all()
    if not _known_role(user):
        return qs.none()
    if user.role == StakeholderUser.Role.NATIONAL_ADMIN:
        return qs
    if user.municipality_id is None:
        return qs.none()
    return qs.filter(
        milestone__project__proposal__municipality_id=user.municipality_id
    )


def can_view_execution(user, execution) -> bool:
    return visible_executions(user).filter(pk=execution.pk).exists()


def can_verify_residency(actor, target) -> bool:
    """Only auditors in the same municipality (or national admins) verify."""
    if not _known_role(actor):
        return False
    if actor.pk == target.pk:
        return False
    if actor.role == StakeholderUser.Role.NATIONAL_ADMIN:
        return True
    if actor.role != StakeholderUser.Role.REGIONAL_AUDITOR:
        return False
    return (
        actor.municipality_id is not None
        and actor.municipality_id == target.municipality_id
    )
