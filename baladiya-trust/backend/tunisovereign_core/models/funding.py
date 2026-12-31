from django.conf import settings
from django.db import models

from .organization import BudgetEnvelope
from .proposals import Milestone, WorksProject


class MilestoneValidation(models.Model):
    milestone = models.OneToOneField(
        Milestone,
        on_delete=models.PROTECT,
        related_name="validation",
    )

    inspection = models.ForeignKey(
        "tunisovereign_core.InspectionReport",
        on_delete=models.PROTECT,
        related_name="milestone_validations",
    )

    validated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="milestone_validations",
    )

    comment = models.TextField(max_length=2000)

    validated_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Validation du jalon {self.milestone_id}"


class ProjectFundingPlan(models.Model):
    project = models.OneToOneField(
        WorksProject,
        on_delete=models.PROTECT,
        related_name="funding_plan",
    )

    budget = models.ForeignKey(
        BudgetEnvelope,
        on_delete=models.PROTECT,
        related_name="funding_plans",
    )

    direct_amount = models.DecimalField(
        max_digits=12, decimal_places=3,
    )

    matching_amount = models.DecimalField(
        max_digits=12, decimal_places=3,
    )

    total_amount = models.DecimalField(
        max_digits=12, decimal_places=3,
    )

    schedule = models.JSONField(default=list)

    authorized_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="authorized_funding_plans",
    )

    created_at = models.DateTimeField(auto_now_add=True)
    simulation_only = models.BooleanField(
        default=True,
        editable=False,
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    direct_amount__gte=0,
                    matching_amount__gte=0,
                    total_amount__gt=0,
                ),
                name="funding_plan_amounts_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    total_amount=(
                        models.F("direct_amount")
                        + models.F("matching_amount")
                    )
                ),
                name="funding_plan_total_valid",
            ),
        ]


class FundingTranche(models.Model):
    plan = models.ForeignKey(
        ProjectFundingPlan,
        on_delete=models.PROTECT,
        related_name="tranches",
    )

    validation = models.OneToOneField(
        MilestoneValidation,
        on_delete=models.PROTECT,
        related_name="funding_tranche",
    )

    amount = models.DecimalField(
        max_digits=12,
        decimal_places=3,
    )

    authorized_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="authorized_funding_tranches",
    )

    created_at = models.DateTimeField(auto_now_add=True)
    simulation_only = models.BooleanField(
        default=True,
        editable=False,
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount__gt=0),
                name="funding_tranche_amount_positive",
            ),
        ]
