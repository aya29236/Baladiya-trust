from decimal import Decimal

from django.contrib.auth.models import AbstractUser, UserManager
from django.core.validators import MinValueValidator
from django.db import models


class Municipality(models.Model):
    name = models.CharField("Nom", max_length=120)
    governorate = models.CharField("Gouvernorat", max_length=64)
    code = models.SlugField("Code", max_length=32, unique=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "Municipalité"
        verbose_name_plural = "Municipalités"

    def __str__(self):
        return self.name


class StakeholderUserManager(UserManager):
    def create_superuser(
        self, username, email=None, password=None, **extra_fields
    ):
        extra_fields.setdefault("role", "NATIONAL_ADMIN")

        return super().create_superuser(
            username, email, password, **extra_fields
        )


class StakeholderUser(AbstractUser):
    class Role(models.TextChoices):
        COOP_MEMBER = "COOP_MEMBER", "Citoyen"
        REGIONAL_AUDITOR = "REGIONAL_AUDITOR", "Auditeur municipal"
        NATIONAL_ADMIN = "NATIONAL_ADMIN", "Administrateur national"
        AGENT_SERVICE = "AGENT_SERVICE", "Compte agent"

    class ResidencyStatus(models.TextChoices):
        PENDING = "PENDING", "En attente de vérification"
        VERIFIED = "VERIFIED", "Résidence vérifiée"
        REJECTED = "REJECTED", "Résidence refusée"

    role = models.CharField(
        max_length=24,
        choices=Role.choices,
        default=Role.COOP_MEMBER,
    )

    municipality = models.ForeignKey(
        Municipality,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="users",
    )

    governorate = models.CharField(max_length=64, blank=True)
    wallet_address = models.CharField(max_length=42, blank=True)
    preferred_dialect = models.CharField(
        max_length=16,
        default="ar-TN",
    )

    # Residency verification workflow (see docs/adr/001-residency.md).
    # Only the keyed HMAC of the normalised national ID is stored; the raw
    # national ID is never persisted.  Existing rows migrate as PENDING.
    residency_status = models.CharField(
        max_length=16,
        choices=ResidencyStatus.choices,
        default=ResidencyStatus.PENDING,
        db_index=True,
    )
    national_id_hmac = models.CharField(
        max_length=64,
        unique=True,
        null=True,
        blank=True,
        editable=False,
    )
    residency_reviewed_at = models.DateTimeField(null=True, blank=True)
    residency_reviewed_by = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="residency_reviews_performed",
    )

    objects = StakeholderUserManager()


class BudgetEnvelope(models.Model):
    municipality = models.ForeignKey(
        Municipality,
        on_delete=models.PROTECT,
        related_name="budget_envelopes",
        verbose_name="Municipalité",
    )

    year = models.PositiveSmallIntegerField("Année")

    total_amount = models.DecimalField(
        "Montant de l'enveloppe (TND)",
        max_digits=12,
        decimal_places=3,
        validators=[MinValueValidator(Decimal("0.001"))],
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-year", "municipality__name"]
        verbose_name = "Enveloppe budgétaire"
        verbose_name_plural = "Enveloppes budgétaires"

        constraints = [
            models.UniqueConstraint(
                fields=["municipality", "year"],
                name="unique_municipality_budget_year",
            ),
            models.CheckConstraint(
                condition=models.Q(total_amount__gt=0),
                name="budget_total_amount_positive",
            ),
        ]

    def __str__(self):
        return f"{self.municipality.name} - {self.year}"


class ResidencyVerificationAudit(models.Model):
    """Append-only audit trail for every residency status transition."""

    user = models.ForeignKey(
        StakeholderUser,
        on_delete=models.PROTECT,
        related_name="residency_audits",
    )
    actor = models.ForeignKey(
        StakeholderUser,
        on_delete=models.PROTECT,
        related_name="residency_audits_performed",
    )
    from_status = models.CharField(max_length=16)
    to_status = models.CharField(max_length=16)
    reason = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["user", "-created_at"])]

    def __str__(self):
        return f"{self.user_id}: {self.from_status} -> {self.to_status}"
