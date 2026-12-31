"""Residency verification endpoint for municipal auditors (F5)."""

from rest_framework import permissions, serializers
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response

from .models import StakeholderUser
from .policies import can_verify_residency
from .residency import mark_residency


class ResidencyDecisionSerializer(serializers.Serializer):
    decision = serializers.ChoiceField(choices=["VERIFIED", "REJECTED"])
    reason = serializers.CharField(required=False, allow_blank=True, max_length=500, default="")


@api_view(["POST"])
@permission_classes([permissions.IsAuthenticated])
def residency_verify_endpoint(request, user_id):
    """Approve or reject a citizen's residency (auditor of same municipality or admin)."""
    target = StakeholderUser.objects.filter(pk=user_id).first()
    if target is None:
        return Response({"detail": "Citoyen introuvable."}, status=404)
    if target.role != StakeholderUser.Role.COOP_MEMBER:
        return Response({"detail": "Seuls les comptes citoyens sont vérifiables."}, status=400)
    if request.user.role not in (
        StakeholderUser.Role.REGIONAL_AUDITOR,
        StakeholderUser.Role.NATIONAL_ADMIN,
    ) or not can_verify_residency(request.user, target):
        return Response(
            {"detail": "Vérification réservée à un auditeur de la même municipalité."},
            status=403,
        )

    serializer = ResidencyDecisionSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    try:
        audit = mark_residency(
            target=target,
            actor=request.user,
            new_status=serializer.validated_data["decision"],
            reason=serializer.validated_data.get("reason", ""),
        )
    except PermissionError as error:
        return Response({"detail": str(error)}, status=403)
    except ValueError as error:
        return Response({"detail": str(error)}, status=400)

    return Response({
        "user_id": target.pk,
        "username": target.username,
        "residency_status": target.residency_status,
        "audit_id": audit.pk,
        "reviewed_at": target.residency_reviewed_at.isoformat()
        if target.residency_reviewed_at
        else None,
    })
