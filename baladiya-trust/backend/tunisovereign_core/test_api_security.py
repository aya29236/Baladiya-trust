import os
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from .api_v1_extra import DarjaIntentSerializer
from .models import (
    AgentLoopExecution,
    CitizenProposal,
    ExternalContextEvent,
    Milestone,
    Municipality,
    StakeholderUser,
    WorksProject,
)


class BaseSecurityTestCase(TestCase):
    def setUp(self):
        self.city_a = Municipality.objects.create(
            name="Sbeitla", governorate="Kasserine", code="sbeitla",
        )
        self.city_b = Municipality.objects.create(
            name="Gafsa", governorate="Gafsa", code="gafsa",
        )
        self.coop_a = StakeholderUser.objects.create_user(
            username="citizen_a",
            password="x",  # nosec B106 # dummy password for test user
            role=StakeholderUser.Role.COOP_MEMBER,
            municipality=self.city_a,
            residency_status=StakeholderUser.ResidencyStatus.VERIFIED,
        )
        self.coop_b = StakeholderUser.objects.create_user(
            username="citizen_b",
            password="x",  # nosec B106 # dummy password for test user
            role=StakeholderUser.Role.COOP_MEMBER,
            municipality=self.city_b,
            residency_status=StakeholderUser.ResidencyStatus.VERIFIED,
        )
        self.auditor_a = StakeholderUser.objects.create_user(
            username="auditor_a",
            password="x",  # nosec B106 # dummy password for test user
            role=StakeholderUser.Role.REGIONAL_AUDITOR,
            municipality=self.city_a,
        )
        self.auditor_b = StakeholderUser.objects.create_user(
            username="auditor_b",
            password="x",  # nosec B106 # dummy password for test user
            role=StakeholderUser.Role.REGIONAL_AUDITOR,
            municipality=self.city_b,
        )
        self.national = StakeholderUser.objects.create_user(
            username="national_admin",
            password="x",  # nosec B106 # dummy password for test user
            role=StakeholderUser.Role.NATIONAL_ADMIN,
        )


class ExternalContextSecurityTests(BaseSecurityTestCase):
    def setUp(self):
        super().setUp()
        self.event_a = ExternalContextEvent.objects.create(
            source="open-meteo",
            governorate="Kasserine",
            municipality_code="sbeitla",
            payload_json={"rain": 1},
        )
        self.event_b = ExternalContextEvent.objects.create(
            source="open-meteo",
            governorate="Gafsa",
            municipality_code="gafsa",
            payload_json={"rain": 2},
        )
        self.url = reverse("external-context")

    def test_get_requires_authentication(self):
        response = APIClient().get(self.url)
        self.assertEqual(response.status_code, 401)

    def test_get_is_scoped_to_user_municipality(self):
        client = APIClient()
        client.force_authenticate(user=self.coop_a)
        response = client.get(self.url)
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["results"][0]["municipality_code"], "sbeitla")

        admin_client = APIClient()
        admin_client.force_authenticate(user=self.national)
        admin_response = admin_client.get(self.url)
        self.assertEqual(admin_response.json()["count"], 2)

    def test_post_fails_closed_when_server_secret_is_missing_or_placeholder(self):
        client = APIClient()
        body = {"source": "n8n", "governorate": "Kasserine", "municipality_code": "sbeitla", "payload": {}}
        for configured in ("", "  ", "change-me-in-production", "replace-with-shared-webhook-secret"):
            with self.subTest(configured=configured):
                with patch.dict(os.environ, {"N8N_SHARED_SECRET": configured}, clear=False):
                    anonymous_response = client.post(self.url, body, format="json", HTTP_X_N8N_SECRET="")  # nosec B106 # deliberately empty test header value
                    # Even an authenticated user cannot turn POST into a non-webhook bypass.
                    authenticated_client = APIClient()
                    authenticated_client.force_authenticate(user=self.coop_a)
                    authenticated_response = authenticated_client.post(
                        self.url, body, format="json", HTTP_X_N8N_SECRET=configured,
                    )
                self.assertEqual(anonymous_response.status_code, 503)
                self.assertEqual(authenticated_response.status_code, 503)

    def test_post_with_non_ascii_header_returns_403_not_500(self):
        client = APIClient()
        body = {"source": "n8n", "governorate": "Kasserine", "municipality_code": "sbeitla", "payload": {}}
        with patch.dict(os.environ, {"N8N_SHARED_SECRET": "real-test-secret"}, clear=False):  # nosec B105 # dummy test-only webhook secret
            response = client.post(
                self.url, body, format="json", HTTP_X_N8N_SECRET="wrong-sécret",  # nosec B106 # deliberately wrong test value
            )
        self.assertEqual(response.status_code, 403)

    def test_post_rejects_missing_or_wrong_secret(self):
        client = APIClient()
        body = {
            "source": "n8n",
            "governorate": "Kasserine",
            "municipality_code": "sbeitla",
            "payload": {"rain": 5},
        }
        with patch.dict(os.environ, {"N8N_SHARED_SECRET": "real-test-secret"}, clear=False):  # nosec B105 # dummy test-only webhook secret
            missing = client.post(self.url, body, format="json")
            wrong = client.post(self.url, body, format="json", HTTP_X_N8N_SECRET="wrong")  # nosec B106 # deliberately wrong test value
        self.assertEqual(missing.status_code, 403)
        self.assertEqual(wrong.status_code, 403)
        self.assertEqual(ExternalContextEvent.objects.count(), 2)

    def test_post_accepts_only_valid_secret_and_broadcasts(self):
        client = APIClient()
        body = {
            "source": "n8n",
            "governorate": "Kasserine",
            "municipality_code": "sbeitla",
            "payload": {"rain": 5},
        }
        env = {"N8N_SHARED_SECRET": "real-test-secret"}  # nosec B105 # dummy test-only webhook secret
        with patch.dict(os.environ, env, clear=False), \
                patch("tunisovereign_core.api_v1_extra.broadcast_live_event") as broadcast:
            response = client.post(
                self.url, body, format="json", HTTP_X_N8N_SECRET="real-test-secret",  # nosec B106 # dummy test-only webhook secret
            )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(ExternalContextEvent.objects.count(), 3)
        broadcast.assert_called_once()
        self.assertEqual(broadcast.call_args.args[0], "external_context")


class HumanApprovalEndpointTests(BaseSecurityTestCase):
    def setUp(self):
        super().setUp()
        self.execution = AgentLoopExecution.objects.create(
            thread_id="thread-awaiting-1",
            municipality=self.city_a,
            trigger_source="Darja_Text",
            status=AgentLoopExecution.Status.AWAITING_APPROVAL,
            final_recommendation="pending",
        )
        self.url = reverse("agent-execution-decision", args=[self.execution.thread_id])

    def test_coop_member_cannot_decide_even_with_approve_payload(self):
        client = APIClient()
        client.force_authenticate(user=self.coop_a)
        with patch("tunisovereign_core.api_v1_extra.resume_sovereign_agent_loop") as resume:
            response = client.post(self.url, {"decision": "APPROVE", "human_approved": True}, format="json")
        self.assertEqual(response.status_code, 403)
        resume.assert_not_called()

    def test_auditor_cannot_decide_another_municipalitys_thread(self):
        client = APIClient()
        client.force_authenticate(user=self.auditor_b)
        with patch("tunisovereign_core.api_v1_extra.resume_sovereign_agent_loop") as resume:
            response = client.post(self.url, {"decision": "APPROVE"}, format="json")
        self.assertEqual(response.status_code, 403)
        resume.assert_not_called()

    def test_auditor_from_same_municipality_can_decide(self):
        client = APIClient()
        client.force_authenticate(user=self.auditor_a)
        with patch(
            "tunisovereign_core.api_v1_extra.resume_sovereign_agent_loop",
            return_value={
                "execution_status": "SETTLED",
                "human_approved": True,
                "human_approver": "auditor_a",
                "awaiting_approval": False,
                "commitment_receipt": {"tx_hash": "0xabc", "is_verified_on_chain": True},
                "final_explanation": "settled",
            },
        ) as resume:
            response = client.post(self.url, {"decision": "APPROVE", "note": "verified"}, format="json")
        self.assertEqual(response.status_code, 200)
        resume.assert_called_once_with(
            thread_id=self.execution.thread_id,
            approver_username="auditor_a",
            approved=True,
            note="verified",
        )

    def test_national_admin_can_decide_and_rejection_is_passed_through(self):
        client = APIClient()
        client.force_authenticate(user=self.national)
        with patch(
            "tunisovereign_core.api_v1_extra.resume_sovereign_agent_loop",
            return_value={
                "execution_status": "REJECTED",
                "human_approved": False,
                "human_approver": "national_admin",
                "awaiting_approval": False,
                "commitment_receipt": {"tx_hash": ""},
                "final_explanation": "rejected",
            },
        ) as resume:
            response = client.post(self.url, {"decision": "REJECT", "note": "bad evidence"}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["human_approved"])
        resume.assert_called_once_with(
            thread_id=self.execution.thread_id,
            approver_username="national_admin",
            approved=False,
            note="bad evidence",
        )

    def test_settled_thread_cannot_be_decided_again(self):
        self.execution.status = AgentLoopExecution.Status.SETTLED
        self.execution.save(update_fields=["status"])
        client = APIClient()
        client.force_authenticate(user=self.auditor_a)
        response = client.post(self.url, {"decision": "APPROVE"}, format="json")
        self.assertEqual(response.status_code, 409)


class DarjaIntentGateTests(BaseSecurityTestCase):
    def test_serializer_has_no_client_controlled_approval_fields(self):
        fields = set(DarjaIntentSerializer().fields.keys())
        self.assertNotIn("human_approved", fields)
        self.assertNotIn("require_human_approval", fields)
        self.assertNotIn("human_approver", fields)

    def test_client_cannot_set_approval_fields_when_triggering_agent(self):
        client = APIClient()
        client.force_authenticate(user=self.coop_a)
        captured = {}

        def fake_run(state):
            captured.update(state)
            return {
                "parsed_intent": {},
                "anomaly_report": {},
                "mcp_allocation": {},
                "policy_violations": [],
                "awaiting_approval": True,
                "execution_status": "AWAITING_APPROVAL",
                "commitment_receipt": {},
                "skills_trace": [],
                "mcp_tools_invoked": [],
                "final_explanation": "awaiting human approval",
            }

        with patch("tunisovereign_core.api_v1_extra.run_sovereign_agent_loop", side_effect=fake_run):
            response = client.post(
                reverse("darja-intent"),
                {
                    "darja_text": "dhaw fil houma",
                    "human_approved": True,
                    "require_human_approval": False,
                },
                format="json",
            )
        self.assertEqual(response.status_code, 201)
        self.assertTrue(captured["residency_verified"])
        self.assertNotIn("human_approved", captured)
        self.assertNotIn("require_human_approval", captured)
        self.assertEqual(captured["municipality_code"], "sbeitla")


class AnomalyScopeTests(BaseSecurityTestCase):
    def setUp(self):
        super().setUp()
        proposal = CitizenProposal.objects.create(
            title="Route B",
            description="Test",
            municipality=self.city_b,
            author=self.coop_b,
            estimated_cost=Decimal("1000.000"),
        )
        project = WorksProject.objects.create(
            proposal=proposal,
            reference="gafsa-route-b",
        )
        self.milestone_b = Milestone.objects.create(
            project=project,
            title="Tranche 1",
            sequence=1,
            expected_progress=Decimal("50.00"),
        )

    def test_user_cannot_run_anomaly_scoring_on_another_municipalitys_milestone(self):
        client = APIClient()
        client.force_authenticate(user=self.coop_a)
        response = client.post(
            reverse("anomalies-list"),
            {"milestone_id": self.milestone_b.pk},
            format="json",
        )
        self.assertEqual(response.status_code, 403)
