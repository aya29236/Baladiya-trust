import os
import sys
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from .models import (
    BudgetEnvelope,
    CitizenProposal,
    Contribution,
    Municipality,
    StakeholderUser,
)

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent import langgraph_agent as agent_module  # noqa: E402


class DarjaBudgetQuestionTests(TestCase):
    def setUp(self):
        self.sbeitla = Municipality.objects.create(
            name="Commune de Sbeitla", governorate="Kasserine", code="sbeitla",
        )
        self.kairouan = Municipality.objects.create(
            name="Commune de Kairouan", governorate="Kairouan", code="kairouan",
        )
        self.gafsa = Municipality.objects.create(
            name="Commune de Gafsa", governorate="Gafsa", code="gafsa",
        )
        self.citizen = StakeholderUser.objects.create_user(
            username="citizen_ali",
            password="x",  # nosec B106 # dummy password for test user
            role=StakeholderUser.Role.COOP_MEMBER,
            municipality=self.sbeitla,
            residency_status=StakeholderUser.ResidencyStatus.VERIFIED,
        )
        self.kairouan_citizen = StakeholderUser.objects.create_user(
            username="citizen_kairouan",
            password="x",  # nosec B106 # dummy password for test user
            role=StakeholderUser.Role.COOP_MEMBER,
            municipality=self.kairouan,
            residency_status=StakeholderUser.ResidencyStatus.VERIFIED,
        )
        self.gafsa_citizen = StakeholderUser.objects.create_user(
            username="citizen_gafsa",
            password="x",  # nosec B106 # dummy password for test user
            role=StakeholderUser.Role.COOP_MEMBER,
            municipality=self.gafsa,
            residency_status=StakeholderUser.ResidencyStatus.VERIFIED,
        )
        self.sbeitla_budget = BudgetEnvelope.objects.create(
            municipality=self.sbeitla,
            year=2026,
            total_amount=Decimal("25000.000"),
        )
        self.kairouan_budget = BudgetEnvelope.objects.create(
            municipality=self.kairouan,
            year=2026,
            total_amount=Decimal("30000.000"),
        )
        self.gafsa_budget = BudgetEnvelope.objects.create(
            municipality=self.gafsa,
            year=2026,
            total_amount=Decimal("90000.000"),
        )
        self.lighting = CitizenProposal.objects.create(
            municipality=self.sbeitla,
            author=self.citizen,
            title="Installation d'éclairage public LED au quartier Hay Ezzouhour",
            description="Nhebou nzidou lampadaires solaires fil houma.",
            status=CitizenProposal.Status.APPROVED,
            budget=self.sbeitla_budget,
            estimated_cost=Decimal("12000.000"),
        )
        self.road = CitizenProposal.objects.create(
            municipality=self.sbeitla,
            author=self.citizen,
            title="Réparation de la route scolaire devant le lycée Sbeitla",
            description="Bitumage et signalisation de la voie scolaire.",
            status=CitizenProposal.Status.APPROVED,
            budget=self.sbeitla_budget,
            estimated_cost=Decimal("15000.000"),
        )
        Contribution.objects.create(
            proposal=self.lighting, contributor=self.citizen, amount=Decimal("100.000"),
        )
        CitizenProposal.objects.create(
            municipality=self.gafsa,
            author=self.gafsa_citizen,
            title="Installation d'éclairage public au centre-ville",
            description="Éclairage public LED.",
            status=CitizenProposal.Status.APPROVED,
            budget=self.gafsa_budget,
            estimated_cost=Decimal("99000.000"),
        )
        CitizenProposal.objects.create(
            municipality=self.kairouan,
            author=self.kairouan_citizen,
            title="Réfection de la route principale",
            description="Travaux routiers.",
            status=CitizenProposal.Status.APPROVED,
            budget=self.kairouan_budget,
            estimated_cost=Decimal("5000.000"),
        )

    def _ask_budget_question(self, user):
        client = APIClient()
        client.force_authenticate(user=user)
        with patch.dict(os.environ, {"GROQ_API_KEY": ""}, clear=False), \
                patch.object(agent_module, "_get_groq_llm", return_value=None), \
                patch.object(agent_module, "broadcast_live_event"), \
                patch.object(agent_module, "notify_n8n_boundary"):
            return client.post(
                reverse("darja-intent"),
                {"darja_text": "Qaddech el budget mta3 dhaw fi Sbeitla?"},
                format="json",
            )

    def test_citizen_budget_question_answers_from_own_municipality_without_groq(self):
        response = self._ask_budget_question(self.citizen)
        self.assertEqual(response.status_code, 201, msg=response.content)
        data = response.json()
        self.assertEqual(data["parsed_intent"]["intent_type"], "BUDGET_QUESTION")
        self.assertEqual(data["parsed_intent"]["work_category"], "LIGHTING")
        self.assertEqual(data["execution_status"], "ANSWERED")

        answer = data["llm_reasoning"]
        self.assertEqual(answer, data["final_explanation"])
        self.assertIn("Commune de Sbeitla", answer)
        self.assertIn("25,000.000 TND", answer)
        self.assertIn("no separate lighting-specific budget line", answer.lower())
        self.assertIn("Installation d'éclairage public LED", answer)
        self.assertIn("12,000.000 TND", answer)
        self.assertIn("100.000 TND", answer)
        self.assertNotIn("15,000.000", answer)
        self.assertNotIn("99,000.000", answer)
        for forbidden in ("severity", "approved", "commitment", "tx"):
            self.assertNotIn(forbidden, answer.lower())

    def test_budget_question_without_lighting_figure_reports_what_exists(self):
        response = self._ask_budget_question(self.kairouan_citizen)
        self.assertEqual(response.status_code, 201, msg=response.content)
        data = response.json()
        answer = data["llm_reasoning"]
        self.assertEqual(answer, data["final_explanation"])
        self.assertIn("Commune de Kairouan", answer)
        self.assertIn("30,000.000 TND", answer)
        self.assertIn("no separate lighting-specific budget line", answer.lower())
        self.assertIn("no lighting-related proposal", answer.lower())
        self.assertNotIn("99,000.000", answer)
        self.assertNotIn("25,000.000", answer)
        for forbidden in ("severity", "approved", "commitment", "tx"):
            self.assertNotIn(forbidden, answer.lower())
