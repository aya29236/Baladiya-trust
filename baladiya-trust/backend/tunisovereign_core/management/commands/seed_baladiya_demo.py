"""Seed realistic Baladiya-Trust Tunisian municipalities, users, proposals, QF votes, and milestones."""

from decimal import Decimal
import os

from django.core.management.base import BaseCommand

from tunisovereign_core.models import (
    BudgetEnvelope,
    CitizenProposal,
    Contribution,
    Milestone,
    Municipality,
    QuadraticVote,
    StakeholderUser,
    WorksProject,
)


class Command(BaseCommand):
    help = "Seed realistic Baladiya-Trust demo data for Kasserine (Sbeitla), Gafsa, and Kairouan."

    def handle(self, *args, **options):
        sbeitla, _ = Municipality.objects.get_or_create(
            code="sbeitla",
            defaults={"name": "Commune de Sbeitla", "governorate": "Kasserine"},
        )
        gafsa, _ = Municipality.objects.get_or_create(
            code="gafsa",
            defaults={"name": "Commune de Gafsa", "governorate": "Gafsa"},
        )
        kairouan, _ = Municipality.objects.get_or_create(
            code="kairouan",
            defaults={"name": "Commune de Kairouan", "governorate": "Kairouan"},
        )

        demo_password = os.getenv("BALADIYA_DEMO_PASSWORD", "Baladiya2026!")

        def ensure_user(username, role, municipality=None, wallet="", superuser=False):
            user = StakeholderUser.objects.filter(username=username).first()
            if user is None:
                if superuser:
                    user = StakeholderUser.objects.create_superuser(
                        username=username,
                        email=f"{username}@baladiya.tn",
                        password=demo_password,
                        role=role,
                        municipality=municipality,
                        governorate=municipality.governorate if municipality else "Tunis",
                        wallet_address=wallet,
                    )
                else:
                    user = StakeholderUser.objects.create_user(
                        username=username,
                        email=f"{username}@baladiya.tn",
                        password=demo_password,
                        role=role,
                        municipality=municipality,
                        governorate=municipality.governorate if municipality else "Tunis",
                        wallet_address=wallet,
                    )
            # Explicit demo seed: demo citizens are pre-verified so the sample
            # voting/contribution flows are explorable. Real self-registered
            # accounts still start as PENDING until an auditor verifies them.
            if role == StakeholderUser.Role.COOP_MEMBER and \
                    user.residency_status != StakeholderUser.ResidencyStatus.VERIFIED:
                user.residency_status = StakeholderUser.ResidencyStatus.VERIFIED
                user.save(update_fields=["residency_status"])
            return user

        admin_user = ensure_user(
            "admin_nat",
            StakeholderUser.Role.NATIONAL_ADMIN,
            municipality=sbeitla,
            wallet="0xf39Fd6e51aad88F6F4ce6aB8827279cffFb92266",
            superuser=True,
        )
        ensure_user(
            "auditor_sbeitla",
            StakeholderUser.Role.REGIONAL_AUDITOR,
            municipality=sbeitla,
            wallet="0x70997970C51812dc3A010C7d01b50e0d17dc79C8",
        )
        citizen_ali = ensure_user(
            "citizen_ali",
            StakeholderUser.Role.COOP_MEMBER,
            municipality=sbeitla,
            wallet="0x3C44CdDdB6a900fa2b585dd299e03d12FA4293BC",
        )
        citizen_salma = ensure_user(
            "citizen_salma",
            StakeholderUser.Role.COOP_MEMBER,
            municipality=sbeitla,
            wallet="0x90F79bf6EB2c4f870365E785982E1f101E93b906",
        )
        ensure_user(
            "agent_demo",
            StakeholderUser.Role.AGENT_SERVICE,
            municipality=sbeitla,
            wallet="0x15d34AAf54267DB7D7c367839AAf71A00a2C6A65",
        )

        budget_sbeitla, _ = BudgetEnvelope.objects.get_or_create(
            municipality=sbeitla,
            year=2026,
            defaults={"total_amount": Decimal("25000.000")},
        )
        BudgetEnvelope.objects.get_or_create(
            municipality=gafsa,
            year=2026,
            defaults={"total_amount": Decimal("30000.000")},
        )
        BudgetEnvelope.objects.get_or_create(
            municipality=kairouan,
            year=2026,
            defaults={"total_amount": Decimal("28000.000")},
        )

        prop1, _ = CitizenProposal.objects.get_or_create(
            municipality=sbeitla,
            title="Installation d'éclairage public LED au quartier Hay Ezzouhour",
            defaults={
                "author": citizen_ali,
                "description": "Nhebou nzidou 25 lampadaires solaires fil houma besh n'amnou el tri9.",
                "location_description": "Hay Ezzouhour, Sbeitla",
                "status": CitizenProposal.Status.APPROVED,
                "budget": budget_sbeitla,
                "estimated_cost": Decimal("12000.000"),
            },
        )
        prop2, _ = CitizenProposal.objects.get_or_create(
            municipality=sbeitla,
            title="Réparation de la route scolaire devant le lycée Sbeitla",
            defaults={
                "author": citizen_salma,
                "description": "Bitumage et signalisation de la voie scolaire.",
                "location_description": "Avenue Habib Bourguiba, Sbeitla",
                "status": CitizenProposal.Status.APPROVED,
                "budget": budget_sbeitla,
                "estimated_cost": Decimal("15000.000"),
            },
        )

        for prop in (prop1, prop2):
            Contribution.objects.get_or_create(
                proposal=prop,
                contributor=citizen_ali,
                defaults={"amount": Decimal("50.000")},
            )
            Contribution.objects.get_or_create(
                proposal=prop,
                contributor=citizen_salma,
                defaults={"amount": Decimal("50.000")},
            )

        QuadraticVote.objects.get_or_create(
            budget=budget_sbeitla,
            proposal=prop1,
            voter=citizen_ali,
            defaults={"votes": 6},
        )
        QuadraticVote.objects.get_or_create(
            budget=budget_sbeitla,
            proposal=prop2,
            voter=citizen_salma,
            defaults={"votes": 5},
        )

        project, _ = WorksProject.objects.get_or_create(
            proposal=prop1,
            defaults={
                "reference": "SBT-2026-LED-01",
                "status": WorksProject.Status.IN_PROGRESS,
            },
        )

        Milestone.objects.get_or_create(
            project=project,
            sequence=1,
            defaults={
                "title": "Génie civil et socles en béton",
                "expected_progress": Decimal("25.00"),
                "status": Milestone.Status.APPROVED,
            },
        )
        Milestone.objects.get_or_create(
            project=project,
            sequence=2,
            defaults={
                "title": "Pose des poteaux et câblage solaire",
                "expected_progress": Decimal("65.00"),
                "status": Milestone.Status.SUBMITTED,
            },
        )
        Milestone.objects.get_or_create(
            project=project,
            sequence=3,
            defaults={
                "title": "Mise en service et réception finale",
                "expected_progress": Decimal("100.00"),
                "status": Milestone.Status.PLANNED,
            },
        )

        self.stdout.write(
            self.style.SUCCESS(
                f"Baladiya demo seeded (admin={admin_user.username}, sbeitla={sbeitla.code}, project={project.reference})."
            )
        )
