from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from rest_framework import generics, permissions, serializers

from .models import Municipality, StakeholderUser
from .residency import (
    ResidencyConfigurationError,
    hash_national_id,
    normalise_national_id,
)
from .throttles import RegistrationRateThrottle


class CitizenRegistrationSerializer(serializers.ModelSerializer):
    password = serializers.CharField(
        write_only=True,
        trim_whitespace=False,
    )
    national_id = serializers.CharField(
        write_only=True,
        required=True,
        max_length=32,
        trim_whitespace=True,
        label="National ID",
        help_text="Demo: enter a fake number, never your real ID",
    )

    municipality = serializers.PrimaryKeyRelatedField(
        queryset=Municipality.objects.all(),
        required=True,
        allow_null=False,
    )

    class Meta:
        model = StakeholderUser

        fields = [
            "id",
            "username",
            "email",
            "password",
            "municipality",
            "role",
            "national_id",
        ]

        read_only_fields = ["id", "role"]

    def validate_national_id(self, value):
        try:
            normalise_national_id(value)
        except ValueError as error:
            raise serializers.ValidationError(str(error)) from error
        return value

    def validate(self, attrs):
        candidate = StakeholderUser(
            username=attrs["username"],
            email=attrs.get("email", ""),
        )

        try:
            validate_password(attrs["password"], user=candidate)
        except DjangoValidationError as error:
            raise serializers.ValidationError({
                "password": error.messages,
            }) from error

        try:
            identity_hmac = hash_national_id(attrs["national_id"])
        except ResidencyConfigurationError as error:
            raise serializers.ValidationError({
                "national_id": "Vérification d'identité indisponible (configuration serveur).",
            }) from error

        if StakeholderUser.objects.filter(national_id_hmac=identity_hmac).exists():
            raise serializers.ValidationError({
                "national_id": "Une inscription existe déjà pour cette identité.",
            })
        attrs["_identity_hmac"] = identity_hmac
        return attrs

    def create(self, validated_data):
        municipality = validated_data["municipality"]
        identity_hmac = validated_data.pop("_identity_hmac")
        validated_data.pop("national_id", None)

        try:
            with transaction.atomic():
                return StakeholderUser.objects.create_user(
                    **validated_data,
                    role=StakeholderUser.Role.COOP_MEMBER,
                    governorate=municipality.governorate,
                    national_id_hmac=identity_hmac,
                    residency_status=StakeholderUser.ResidencyStatus.PENDING,
                )
        except IntegrityError as error:
            raise serializers.ValidationError({
                "national_id": "Une inscription existe déjà pour cette identité.",
            }) from error


class CitizenRegistrationView(generics.CreateAPIView):
    serializer_class = CitizenRegistrationSerializer
    permission_classes = [permissions.AllowAny]
    authentication_classes = []
    throttle_classes = [RegistrationRateThrottle]
