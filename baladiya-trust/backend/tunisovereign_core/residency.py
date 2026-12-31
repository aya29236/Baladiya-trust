"""Residency verification primitives (F5).

Only a keyed HMAC of the normalised national ID is stored; the raw national ID
never touches the database.  The HMAC secret must come from the environment
and fails closed when missing or left at a placeholder.
"""

import hashlib
import hmac
import re

from django.utils import timezone

from .models import ResidencyVerificationAudit, StakeholderUser

_NORMALISE_RE = re.compile(r"[^0-9A-Z]")
_VALID_ID_RE = re.compile(r"^[0-9A-Z]{6,20}$")
_PLACEHOLDERS = {
    "change-me-in-production",
    "replace-with-high-entropy-secret",
    "replace-with-residency-hmac-secret",
}


class ResidencyConfigurationError(RuntimeError):
    pass


def normalise_national_id(raw: str) -> str:
    if not isinstance(raw, str):
        raise ValueError("Le numéro d'identité national est requis.")
    normalised = _NORMALISE_RE.sub("", raw.strip().upper())
    if not _VALID_ID_RE.fullmatch(normalised):
        raise ValueError(
            "Numéro d'identité national invalide (6 à 20 caractères alphanumériques)."
        )
    return normalised


def _hmac_secret() -> str:
    import os

    secret = os.getenv("RESIDENCY_ID_HMAC_SECRET", "").strip()
    if not secret or secret in _PLACEHOLDERS:
        raise ResidencyConfigurationError(
            "RESIDENCY_ID_HMAC_SECRET must be configured with a high-entropy secret."
        )
    return secret


def hash_national_id(raw: str, secret: str | None = None) -> str:
    key = secret or _hmac_secret()
    normalised = normalise_national_id(raw)
    return hmac.new(
        key.encode("utf-8"),
        f"BALADIYA-CIN|{normalised}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def mark_residency(
    *,
    target: StakeholderUser,
    actor: StakeholderUser,
    new_status: str,
    reason: str = "",
) -> ResidencyVerificationAudit:
    """Transition a citizen's residency status and append an audit record."""
    from .policies import can_verify_residency

    if new_status not in {
        StakeholderUser.ResidencyStatus.VERIFIED,
        StakeholderUser.ResidencyStatus.REJECTED,
    }:
        raise ValueError("Statut de vérification invalide.")
    if not can_verify_residency(actor, target):
        raise PermissionError(
            "Seul un auditeur de la même municipalité peut vérifier ce citoyen."
        )
    if target.role != StakeholderUser.Role.COOP_MEMBER:
        raise ValueError("Seuls les comptes citoyens sont soumis à vérification.")
    from_status = target.residency_status
    target.residency_status = new_status
    target.residency_reviewed_at = timezone.now()
    target.residency_reviewed_by = actor
    target.save(
        update_fields=[
            "residency_status",
            "residency_reviewed_at",
            "residency_reviewed_by",
        ]
    )
    return ResidencyVerificationAudit.objects.create(
        user=target,
        actor=actor,
        from_status=from_status,
        to_status=new_status,
        reason=(reason or "")[:500],
    )
