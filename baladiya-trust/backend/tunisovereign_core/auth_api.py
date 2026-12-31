from rest_framework.decorators import api_view, permission_classes, throttle_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from rest_framework_simplejwt.serializers import TokenObtainPairSerializer
from rest_framework_simplejwt.views import TokenObtainPairView

from .throttles import LoginRateThrottle


class BaladiyaTokenSerializer(TokenObtainPairSerializer):
    @classmethod
    def get_token(cls, user):
        token = super().get_token(user)
        token["role"] = user.role
        token["municipality_id"] = user.municipality_id
        token["governorate"] = user.governorate or (
            user.municipality.governorate if user.municipality_id else ""
        )
        token["wallet_address"] = user.wallet_address or ""
        token["residency_status"] = user.residency_status
        return token


class BaladiyaLoginView(TokenObtainPairView):
    serializer_class = BaladiyaTokenSerializer
    throttle_classes = [LoginRateThrottle]


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def current_user(request):
    user = request.user

    return Response({
        "id": user.id,
        "username": user.username,
        "role": user.role,
        "municipality_id": user.municipality_id,
        "governorate": user.governorate,
        "wallet_address": user.wallet_address,
        "preferred_dialect": user.preferred_dialect,
        "residency_status": user.residency_status,
    })
