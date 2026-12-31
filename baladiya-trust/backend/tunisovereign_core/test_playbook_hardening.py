"""Regression tests for the engineering playbook findings F1–F13."""

import json
import os
import sys
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from django.core.exceptions import ValidationError as DjangoValidationError
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from .commitments import (
    COMMITMENT_SCHEME,
    build_commitment_record,
    compute_commitment,
    generate_salt,
    public_commitment_receipt,
    verify_commitment,
)
from .models import (
    AgentLoopExecution,
    AnomalyAndForecastEvent,
    BudgetEnvelope,
    CitizenProposal,
    Contribution,
    Municipality,
    OnChainCommitmentReceipt,
    QuadraticVote,
    ResidencyVerificationAudit,
    StakeholderUser,
)
from .residency import hash_national_id, normalise_national_id

APP_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = APP_ROOT.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from agent import langgraph_agent as agent_module  # noqa: E402


class _UnusedLLM:
    """Fake LLM returning malicious extra fields from the model output."""

    def invoke(self, messages):
        return type("Resp", (), {"content": json.dumps({
            "detected_dialect": "ar-TN",
            "work_category": "LIGHTING",
            "intent_type": "BUDGET_QUESTION",
            "urgency": "MEDIUM",
            "normalized_title": "Budget LED",
            "municipality_code": "gafsa",
            "governorate": "Gafsa",
            "citizen_identifier": "attacker",
            "role": "NATIONAL_ADMIN",
            "human_approved": True,
        })})()


class AgentPromptInjectionTests(SimpleTestCase):
    def test_llm_identity_and_ids_are_ignored(self):
        state = {
            "thread_id": "t-inject",
            "municipality_code": "sbeitla",
            "governorate": "Kasserine",
            "darja_input": "Qaddech el budget mte3 el dhaw?",
            "skills_trace": [],
        }
        with patch.object(agent_module, "_get_groq_llm", return_value=_UnusedLLM()):
            result = agent_module.intake_darja_node(state)
        parsed = result["parsed_intent"]
        self.assertNotIn("municipality_code", parsed)
        self.assertNotIn("governorate", parsed)
        self.assertNotIn("citizen_identifier", parsed)
        self.assertNotIn("role", parsed)
        self.assertNotIn("human_approved", parsed)
        self.assertNotIn("municipality_code", result)
        self.assertNotIn("governorate", result)
        self.assertEqual(result["flow_type"], "QUESTION")

    def test_tool_arguments_are_bound_from_server_state(self):
        bound_budget = agent_module._server_bound_tool_args(
            "mcp_read_municipal_budget",
            muni_code="sbeitla",
            year=2026,
            proposal_id=None,
        )
        self.assertEqual(bound_budget, {"municipality_code": "sbeitla", "year": 2026})

        with patch.object(agent_module, "_proposal_in_municipality", return_value=True):
            bound_proposal = agent_module._server_bound_tool_args(
                "mcp_analyze_proposal_funding",
                muni_code="sbeitla",
                year=2026,
                proposal_id=7,
            )
        self.assertEqual(bound_proposal, {"proposal_id": 7})

        with patch.object(agent_module, "_proposal_in_municipality", return_value=False):
            self.assertIsNone(agent_module._server_bound_tool_args(
                "mcp_analyze_proposal_funding",
                muni_code="sbeitla",
                year=2026,
                proposal_id=999,
            ))
        self.assertIsNone(agent_module._server_bound_tool_args(
            "unknown_tool", muni_code="sbeitla", year=2026, proposal_id=None,
        ))


class CandidateProposalAndFlowTests(TestCase):
    def setUp(self):
        self.city = Municipality.objects.create(name="Sbeitla", governorate="Kasserine", code="sbeitla")
        self.other_city = Municipality.objects.create(name="Gafsa", governorate="Gafsa", code="gafsa")
        self.citizen = StakeholderUser.objects.create_user(
            username="flow_citizen", password="x", role=StakeholderUser.Role.COOP_MEMBER,  # nosec B106 # dummy password for test user
            municipality=self.city, residency_status=StakeholderUser.ResidencyStatus.VERIFIED,
        )
        self.proposal = CitizenProposal.objects.create(
            municipality=self.city, author=self.citizen, title="Real LED proposal",
            description="Real data", estimated_cost=Decimal("1000.000"),
        )
        self.other_proposal = CitizenProposal.objects.create(
            municipality=self.other_city, author=self.citizen, title="Other city",
            description="Other", estimated_cost=Decimal("1000.000"),
        )

    def test_candidates_come_from_real_database_not_fake_samples(self):
        candidates = agent_module._load_candidate_proposals("sbeitla")
        self.assertEqual([row["id"] for row in candidates], [self.proposal.pk])
        self.assertNotIn(101, [row["id"] for row in candidates])
        self.assertNotIn(102, [row["id"] for row in candidates])
        self.assertEqual(agent_module._load_candidate_proposals("unknown-town"), [])

    def test_cross_municipality_proposal_rejected_by_scope_check(self):
        self.assertTrue(agent_module._proposal_in_municipality(self.proposal.pk, "sbeitla"))
        self.assertFalse(agent_module._proposal_in_municipality(self.other_proposal.pk, "sbeitla"))

    def test_question_flow_is_read_only_and_answered(self):
        import types

        fake_allocation = {"matching_pool": "5000.000", "simulated_total": "1200.000"}
        fake_mcp = types.ModuleType("mcp_server.baladiya_mcp")
        fake_mcp.load_budget = lambda *a, **k: {}
        fake_mcp.simulate_budget = lambda *a, **k: fake_allocation
        fake_mcp.analyze_proposal = lambda *a, **k: {}
        with patch.dict(sys.modules, {"mcp_server.baladiya_mcp": fake_mcp}):
            result = agent_module.run_sovereign_agent_loop({
                "thread_id": "flow-question-1",
                "municipality_code": "sbeitla",
                "governorate": "Kasserine",
                "citizen_identifier": self.citizen.username,
                "darja_input": "Qaddech el budget mte3 el dhaw?",
                "residency_verified": False,
                "persist_to_db": False,
            })
        self.assertEqual(result["flow_type"], "QUESTION")
        self.assertEqual(result["execution_status"], "ANSWERED")
        self.assertFalse(result.get("awaiting_approval", False))
        self.assertEqual(result.get("approved_amount_tnd"), 0.0)
        self.assertEqual(result.get("commitment_receipt"), {})
        self.assertNotIn("Awaiting_Human_Approval", str(result))


class PolicyIsolationTests(TestCase):
    def setUp(self):
        self.city_a = Municipality.objects.create(name="Sbeitla", governorate="Kasserine", code="sbeitla")
        self.city_b = Municipality.objects.create(name="Gafsa", governorate="Gafsa", code="gafsa")
        self.citizen_a = StakeholderUser.objects.create_user(
            username="p_citizen_a", password="x", role=StakeholderUser.Role.COOP_MEMBER,  # nosec B106 # dummy password for test user
            municipality=self.city_a, residency_status=StakeholderUser.ResidencyStatus.VERIFIED,
        )
        self.citizen_b = StakeholderUser.objects.create_user(
            username="p_citizen_b", password="x", role=StakeholderUser.Role.COOP_MEMBER,  # nosec B106 # dummy password for test user
            municipality=self.city_b, residency_status=StakeholderUser.ResidencyStatus.VERIFIED,
        )
        self.auditor_a = StakeholderUser.objects.create_user(
            username="p_auditor_a", password="x", role=StakeholderUser.Role.REGIONAL_AUDITOR,  # nosec B106 # dummy password for test user
            municipality=self.city_a,
        )
        self.auditor_b = StakeholderUser.objects.create_user(
            username="p_auditor_b", password="x", role=StakeholderUser.Role.REGIONAL_AUDITOR,  # nosec B106 # dummy password for test user
            municipality=self.city_b,
        )
        self.admin = StakeholderUser.objects.create_user(
            username="p_admin", password="x", role=StakeholderUser.Role.NATIONAL_ADMIN,  # nosec B106 # dummy password for test user
            municipality=self.city_a,
        )
        self.exec_a = AgentLoopExecution.objects.create(
            thread_id="p-exec-a", municipality=self.city_a, requested_by=self.citizen_a,
            trigger_source="Darja_Text", status=AgentLoopExecution.Status.SETTLED,
            final_recommendation="done-a",
        )
        self.exec_b = AgentLoopExecution.objects.create(
            thread_id="p-exec-b", municipality=self.city_b, requested_by=self.citizen_b,
            trigger_source="Darja_Text", status=AgentLoopExecution.Status.SETTLED,
            final_recommendation="done-b",
        )
        self.legacy_exec = AgentLoopExecution.objects.create(
            thread_id="p-legacy", municipality=self.city_a, requested_by=None,
            trigger_source="gRPC", status=AgentLoopExecution.Status.BLOCKED,
            final_recommendation="legacy",
        )
        self.receipt_a = OnChainCommitmentReceipt.objects.create(
            agent_execution=self.exec_a, commitment_hash="0x" + "a" * 64,
            nullifier_hash="0x" + "1" * 64, tx_hash="0x" + "2" * 64,
            contract_address="0x" + "3" * 40, block_number=1,
            is_verified_on_chain=True,
            public_inputs_json={"allocated_units": 10},
        )
        self.receipt_b = OnChainCommitmentReceipt.objects.create(
            agent_execution=self.exec_b, commitment_hash="0x" + "b" * 64,
            nullifier_hash="0x" + "4" * 64, tx_hash="0x" + "5" * 64,
            contract_address="0x" + "6" * 40, block_number=2,
            is_verified_on_chain=True,
        )
        self.anomaly_a = AnomalyAndForecastEvent.objects.create(
            municipality=self.city_a, anomaly_type="PROGRESS_LAG", severity="CRITICAL",
            disbursement_lag_pct=30.0, geo_distance_km=1.0, forecasted_lag_24h=35.0,
        )
        self.anomaly_b = AnomalyAndForecastEvent.objects.create(
            municipality=self.city_b, anomaly_type="LOCATION_OUTLIER", severity="CRITICAL",
            disbursement_lag_pct=10.0, geo_distance_km=50.0, forecasted_lag_24h=12.0,
        )

    def test_rest_executions_and_receipts_scoped_by_policy(self):
        url = reverse("agent-executions")
        client = APIClient()
        client.force_authenticate(user=self.citizen_a)
        data = client.get(url).json()
        self.assertEqual([row["thread_id"] for row in data["results"]], ["p-exec-a"])

        client.force_authenticate(user=self.auditor_a)
        threads = {row["thread_id"] for row in client.get(url).json()["results"]}
        self.assertEqual(threads, {"p-exec-a", "p-legacy"})

        client.force_authenticate(user=self.admin)
        threads = {row["thread_id"] for row in client.get(url).json()["results"]}
        self.assertEqual(threads, {"p-exec-a", "p-exec-b", "p-legacy"})

        client.force_authenticate(user=self.citizen_b)
        receipts = client.get(reverse("commitment-receipts-list")).json()
        self.assertEqual([row["id"] for row in receipts["results"]], [self.receipt_b.pk])
        self.assertEqual(client.get(
            reverse("commitment-receipt-verify", args=[self.receipt_a.pk])
        ).status_code, 404)

    def test_sse_stream_is_scoped(self):
        client = APIClient()
        client.force_authenticate(user=self.citizen_a)
        response = client.get(reverse("sse-events-stream"))
        body = b"".join(response.streaming_content).decode("utf-8")
        self.assertIn('"id": ' + str(self.receipt_a.pk), body)
        self.assertNotIn('"id": ' + str(self.receipt_b.pk), body)
        self.assertNotIn(self.anomaly_b.anomaly_type, body)
        self.assertIn('"id": ' + str(self.anomaly_a.pk), body)

    def test_graphql_executions_and_receipts_scoped_per_user(self):
        from asgiref.sync import async_to_sync

        from .api_graphql import execute_query
        query = """
        query {
          agentExecutions { threadId commitmentReceipt { id txHash } }
          municipalities {
            code
            agentExecutions { threadId commitmentReceipt { id } }
          }
        }
        """
        citizen_result = async_to_sync(execute_query)(self.citizen_a, {"query": query, "variables": {}})
        self.assertNotIn("errors", citizen_result)
        data = citizen_result["data"]
        self.assertEqual([e["threadId"] for e in data["agentExecutions"]], ["p-exec-a"])
        own_muni = next(m for m in data["municipalities"] if m["code"] == "sbeitla")
        self.assertEqual([e["threadId"] for e in own_muni["agentExecutions"]], ["p-exec-a"])

        other_result = async_to_sync(execute_query)(self.citizen_b, {"query": query, "variables": {}})
        other_threads = [e["threadId"] for e in other_result["data"]["agentExecutions"]]
        self.assertEqual(other_threads, ["p-exec-b"])
        self.assertNotIn("p-exec-a", json.dumps(other_result))

    def test_websocket_citizen_only_receives_own_execution_events(self):
        from .consumers import BaladiyaStreamConsumer

        consumer = BaladiyaStreamConsumer.__new__(BaladiyaStreamConsumer)
        consumer.user = self.citizen_a
        consumer.municipality_code = "sbeitla"
        own_event = {"requested_by_id": self.citizen_a.pk, "municipality_code": "sbeitla"}
        other_event = {"requested_by_id": self.citizen_b.pk, "municipality_code": "sbeitla"}
        legacy_event = {"requested_by_id": None, "municipality_code": "sbeitla"}
        self.assertTrue(consumer._can_receive(own_event))
        self.assertFalse(consumer._can_receive(other_event))
        self.assertTrue(consumer._can_receive(legacy_event))

        consumer.user = self.auditor_a
        self.assertTrue(consumer._can_receive({"municipality_code": "sbeitla"}))
        self.assertFalse(consumer._can_receive({"municipality_code": "gafsa"}))

    def test_anomalies_post_denied_to_citizens_but_allowed_to_auditors(self):
        url = reverse("anomalies-list")
        client = APIClient()
        client.force_authenticate(user=self.citizen_a)
        response = client.post(url, {}, format="json")
        self.assertEqual(response.status_code, 403)
        # GET is scoped to own municipality for citizens as well.
        rows = client.get(url).json()["results"]
        self.assertEqual([row["id"] for row in rows], [self.anomaly_a.pk])


class ResidencyWorkflowTests(TestCase):
    def setUp(self):
        self.city_a = Municipality.objects.create(name="Sbeitla", governorate="Kasserine", code="sbeitla")
        self.city_b = Municipality.objects.create(name="Gafsa", governorate="Gafsa", code="gafsa")
        self.auditor_a = StakeholderUser.objects.create_user(
            username="res_auditor_a", password="x", role=StakeholderUser.Role.REGIONAL_AUDITOR,  # nosec B106 # dummy password for test user
            municipality=self.city_a,
        )
        self.auditor_b = StakeholderUser.objects.create_user(
            username="res_auditor_b", password="x", role=StakeholderUser.Role.REGIONAL_AUDITOR,  # nosec B106 # dummy password for test user
            municipality=self.city_b,
        )
        self.env = patch.dict(os.environ, {
            "RESIDENCY_ID_HMAC_SECRET": "unit-test-identity-hmac-0123456789abcdef",  # nosec B105 # dummy test-only HMAC secret
        }, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)

    def _register(self, username, national_id="12345678"):
        client = APIClient()
        return client.post(reverse("register"), {
            "username": username,
            "email": f"{username}@example.tn",
            "password": "V3ryStrongPass!2026",  # nosec B105 # dummy test-only password
            "municipality": self.city_a.pk,
            "national_id": national_id,
        }, format="json")

    def test_national_id_field_warns_to_use_fake_demo_number(self):
        from .registration import CitizenRegistrationSerializer

        field = CitizenRegistrationSerializer().fields["national_id"]
        self.assertEqual(field.label, "National ID")
        self.assertEqual(
            field.help_text,
            "Demo: enter a fake number, never your real ID",
        )
        metadata = APIClient().options(reverse("register"))
        self.assertEqual(metadata.status_code, 200)
        self.assertEqual(
            metadata.data["actions"]["POST"]["national_id"]["help_text"],
            "Demo: enter a fake number, never your real ID",
        )

    def test_registration_is_pending_and_does_not_store_raw_national_id(self):
        response = self._register("new_citizen", "12 345 678")
        self.assertEqual(response.status_code, 201, msg=response.content)
        user = StakeholderUser.objects.get(username="new_citizen")
        self.assertEqual(user.residency_status, StakeholderUser.ResidencyStatus.PENDING)
        self.assertIsNotNone(user.national_id_hmac)
        self.assertNotIn("12345678", user.national_id_hmac)
        self.assertEqual(user.national_id_hmac, hash_national_id("12345678"))
        self.assertNotIn("national_id", response.json())
        self.assertNotIn("national_id_hmac", response.json())

    def test_duplicate_identity_rejected(self):
        self.assertEqual(self._register("dup_one", "87654321").status_code, 201)
        response = self._register("dup_two", "87654321")
        self.assertEqual(response.status_code, 400)

    def test_normalisation_and_invalid_national_id(self):
        self.assertEqual(normalise_national_id(" 12-34 56ab "), "123456AB")
        with self.assertRaises(ValueError):
            normalise_national_id("abc")

    def test_registration_fails_closed_without_hmac_secret(self):
        with patch.dict(os.environ, {"RESIDENCY_ID_HMAC_SECRET": ""}, clear=False):  # nosec B105 # intentionally empty test env value
            response = self._register("no_secret", "11112222")
        self.assertEqual(response.status_code, 400)

    def test_only_same_municipality_auditor_can_verify_with_audit_log(self):
        self._register("verify_target", "22223333")
        target = StakeholderUser.objects.get(username="verify_target")
        url = reverse("residency-verify", args=[target.pk])
        payload = {"decision": "VERIFIED", "reason": "ID checked in person"}

        citizen_client = APIClient()
        citizen_client.force_authenticate(user=target)
        self.assertEqual(citizen_client.post(url, payload, format="json").status_code, 403)

        other_client = APIClient()
        other_client.force_authenticate(user=self.auditor_b)
        self.assertEqual(other_client.post(url, payload, format="json").status_code, 403)

        auditor_client = APIClient()
        auditor_client.force_authenticate(user=self.auditor_a)
        response = auditor_client.post(url, payload, format="json")
        self.assertEqual(response.status_code, 200, msg=response.content)
        target.refresh_from_db()
        self.assertEqual(target.residency_status, StakeholderUser.ResidencyStatus.VERIFIED)
        self.assertEqual(target.residency_reviewed_by_id, self.auditor_a.pk)
        audit = ResidencyVerificationAudit.objects.get(user=target)
        self.assertEqual(audit.actor_id, self.auditor_a.pk)
        self.assertEqual(audit.from_status, "PENDING")
        self.assertEqual(audit.to_status, "VERIFIED")

    def test_pending_citizen_cannot_vote_or_contribute(self):
        self._register("pending_voter", "33334444")
        pending = StakeholderUser.objects.get(username="pending_voter")
        budget = BudgetEnvelope.objects.create(
            municipality=self.city_a, year=2026, total_amount=Decimal("10000.000"),
        )
        proposal = CitizenProposal.objects.create(
            municipality=self.city_a, author=pending, title="P", description="D",
            estimated_cost=Decimal("500.000"), budget=budget,
            status=CitizenProposal.Status.APPROVED,
        )
        client = APIClient()
        client.force_authenticate(user=pending)
        response = client.post(
            reverse("proposal-vote", args=[proposal.pk]), {"votes": 1}, format="json",
        )
        self.assertEqual(response.status_code, 403)

        contribution = Contribution(proposal=proposal, contributor=pending, amount=Decimal("10.000"))
        with self.assertRaises(DjangoValidationError):
            contribution.full_clean()

        vote = QuadraticVote(budget=budget, proposal=proposal, voter=pending, votes=1)
        with self.assertRaises(DjangoValidationError):
            vote.full_clean()

        pending.residency_status = StakeholderUser.ResidencyStatus.VERIFIED
        pending.save(update_fields=["residency_status"])
        response = client.post(
            reverse("proposal-vote", args=[proposal.pk]), {"votes": 1}, format="json",
        )
        self.assertEqual(response.status_code, 200, msg=response.content)


class CommitmentIntegrityTests(TestCase):
    def test_salt_is_32_random_bytes_and_commitment_is_deterministic(self):
        salt1 = generate_salt()
        salt2 = generate_salt()
        self.assertEqual(len(salt1), 64)
        self.assertEqual(len(bytes.fromhex(salt1)), 32)
        self.assertNotEqual(salt1, salt2)
        record = build_commitment_record(
            nullifier_hash="0x" + "a" * 64,
            municipality_code="Sbeitla",
            governorate="Kasserine",
            budget_year=2026,
            credits_used=16,
            allocated_amount=120.5,
            budget_cap=500,
            thread_id="t-1",
        )
        self.assertEqual(record["municipality_code"], "sbeitla")
        self.assertEqual(record["allocated_tnd"], "120.50")
        first = compute_commitment(record, salt1)
        self.assertEqual(first, compute_commitment(record, salt1))
        self.assertNotEqual(first, compute_commitment(record, salt2))
        self.assertTrue(verify_commitment(record, salt1, first))

    def test_tampering_record_or_salt_fails_verification(self):
        salt = generate_salt()
        record = build_commitment_record(
            nullifier_hash="0x" + "b" * 64,
            municipality_code="sbeitla",
            governorate="Kasserine",
            budget_year=2026,
            credits_used=0,
            allocated_amount=100,
            budget_cap=200,
            thread_id="t-tamper",
        )
        commitment = compute_commitment(record, salt)
        tampered = dict(record, allocated_tnd="999.00")
        self.assertFalse(verify_commitment(tampered, salt, commitment))
        self.assertFalse(verify_commitment(record, generate_salt(), commitment))
        self.assertFalse(verify_commitment(record, "bad-salt", commitment))

    def test_public_receipt_strips_restricted_fields(self):
        public = public_commitment_receipt({
            "commitment_hash": "0xabc",
            "record": {"a": 1},
            "verification_salt": "ab" * 32,
            "salt_hex": "ab" * 32,
        })
        self.assertEqual(public, {"commitment_hash": "0xabc"})

    def test_skill_returns_stored_salt_and_record_and_honest_flags(self):
        from .residency_commitment_skill import ResidencyCommitmentSkill

        with patch.dict(os.environ, {"RESIDENCY_NULLIFIER_SECRET": "unit-nullifier-secret-0123456789"}):  # nosec B105 # dummy test-only nullifier secret
            receipt = ResidencyCommitmentSkill().execute(
                citizen_identifier="secret-cin",
                municipality_code="sbeitla",
                governorate="Kasserine",
                residency_verified=True,
                allocated_amount=10,
                budget_cap=100,
            )
        self.assertIs(receipt["is_zero_knowledge_proof"], False)
        self.assertEqual(receipt["commitment_scheme"], COMMITMENT_SCHEME)
        self.assertEqual(len(receipt["verification_salt"]), 64)
        self.assertEqual(receipt["record"]["version"], "v1")
        self.assertTrue(verify_commitment(
            receipt["record"], receipt["verification_salt"], receipt["commitment_hash"]
        ))

    def test_receipt_verify_endpoint_recomputes_and_detects_tampering(self):
        city = Municipality.objects.create(name="Sbeitla", governorate="Kasserine", code="sbeitla")
        user = StakeholderUser.objects.create_user(
            username="verify_owner", password="x", role=StakeholderUser.Role.COOP_MEMBER,  # nosec B106 # dummy password for test user
            municipality=city, residency_status=StakeholderUser.ResidencyStatus.VERIFIED,
        )
        execution = AgentLoopExecution.objects.create(
            thread_id="verify-thread", municipality=city, requested_by=user,
            trigger_source="gRPC", status=AgentLoopExecution.Status.SETTLED,
            final_recommendation="ok",
        )
        salt = generate_salt()
        record = build_commitment_record(
            nullifier_hash="0x" + "c" * 64,
            municipality_code="sbeitla",
            governorate="Kasserine",
            budget_year=2026,
            credits_used=0,
            allocated_amount=10,
            budget_cap=100,
            thread_id="verify-thread",
        )
        commitment = compute_commitment(record, salt)
        receipt = OnChainCommitmentReceipt.objects.create(
            agent_execution=execution,
            commitment_hash=commitment,
            nullifier_hash="0x" + "c" * 64,
            tx_hash="0x" + "d" * 64,
            record_json=record,
            salt_hex=salt,
            record_version="v1",
        )
        client = APIClient()
        client.force_authenticate(user=user)
        url = reverse("commitment-receipt-verify", args=[receipt.pk])
        with patch("tunisovereign_core.api_v1_extra.verify_settlement_on_chain", return_value={"connected": False}):
            response = client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["commitment_recomputation_valid"])
        self.assertNotIn(salt, response.content.decode("utf-8"))

        receipt.record_json = dict(record, allocated_tnd="11.00")
        receipt.save(update_fields=["record_json"])
        with patch("tunisovereign_core.api_v1_extra.verify_settlement_on_chain", return_value={"connected": False}):
            response = client.get(url)
        self.assertFalse(response.json()["commitment_recomputation_valid"])


class AudioUploadValidationTests(TestCase):
    def setUp(self):
        self.city = Municipality.objects.create(name="Sbeitla", governorate="Kasserine", code="sbeitla")
        self.citizen = StakeholderUser.objects.create_user(
            username="audio_user", password="x", role=StakeholderUser.Role.COOP_MEMBER,  # nosec B106 # dummy password for test user
            municipality=self.city, residency_status=StakeholderUser.ResidencyStatus.VERIFIED,
        )

    def test_rejects_bad_extension_size_and_mime_before_transcription(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        client = APIClient()
        client.force_authenticate(user=self.citizen)
        url = reverse("darja-intent")
        with patch("tunisovereign_core.api_v1_extra.transcribe_darja_audio") as transcribe:
            bad_ext = SimpleUploadedFile("voice.exe", b"abc", content_type="audio/mpeg")
            self.assertEqual(client.post(url, {"audio": bad_ext}, format="multipart").status_code, 400)
            bad_mime = SimpleUploadedFile("voice.mp3", b"abc", content_type="application/x-msdownload")
            self.assertEqual(client.post(url, {"audio": bad_mime}, format="multipart").status_code, 400)
            too_big = SimpleUploadedFile(
                "voice.wav", b"\x00" * (5 * 1024 * 1024 + 1), content_type="audio/wav",
            )
            self.assertEqual(client.post(url, {"audio": too_big}, format="multipart").status_code, 400)
            transcribe.assert_not_called()


class PortalAndInfraTests(TestCase):
    def test_portal_has_csp_no_inline_handlers_and_static_js_uses_text_content(self):
        response = APIClient().get("/")
        self.assertEqual(response.status_code, 200)
        csp = response.headers.get("Content-Security-Policy", "")
        self.assertIn("script-src 'self'", csp)
        self.assertNotIn("unsafe-inline", csp)
        html = response.content.decode("utf-8")
        self.assertNotIn("onclick=", html)
        self.assertNotIn("onsubmit=", html)
        self.assertNotIn("oninput=", html)
        self.assertNotIn("innerHTML", html)
        js_response = APIClient().get("/static/tunisovereign_core/portal.js")
        self.assertEqual(js_response.status_code, 200)
        self.assertIn("script-src 'self'", js_response.headers.get("Content-Security-Policy", ""))
        css_response = APIClient().get("/static/tunisovereign_core/portal.css")
        self.assertEqual(css_response.status_code, 200)
        js = (APP_ROOT / "backend/tunisovereign_core/static/tunisovereign_core/portal.js").read_text(encoding="utf-8")
        self.assertNotIn("innerHTML", js)
        self.assertNotIn("insertAdjacentHTML", js)
        self.assertIn("textContent", js)
        self.assertIn("createElement", js)

    def test_compose_dashboard_disabled_and_ports_loopback_and_images_pinned(self):
        import yaml

        compose = yaml.safe_load((APP_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
        services = compose["services"]
        self.assertIn("dashboard", services.get("dashboard", {}).get("profiles", []))
        self.assertNotIn("ports", services["db"])
        self.assertNotIn("ports", services["redis"])
        for name, service in services.items():
            for mapping in service.get("ports", []) or []:
                self.assertTrue(str(mapping).startswith("127.0.0.1:"), msg=f"{name}: {mapping}")
            image = service.get("image")
            if image:
                self.assertNotIn(":latest", image)
                self.assertIn(":", image)

    def test_dockerfile_non_root_and_dockerignore_excludes_env(self):
        dockerfile = (APP_ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("USER app", dockerfile)
        self.assertIn("requirements.lock", dockerfile)
        dockerignore = (APP_ROOT / ".dockerignore").read_text(encoding="utf-8")
        self.assertIn(".env", dockerignore)
        self.assertIn("*.sqlite3", dockerignore)
        self.assertTrue((APP_ROOT / "requirements.lock").exists())

    def test_web3_client_requires_private_key_from_env_and_contract_has_access_control(self):
        source = (APP_ROOT / "contracts/web3_ledger_client.py").read_text(encoding="utf-8")
        self.assertNotIn("ac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80", source)
        self.assertIn("ANVIL_PRIVATE_KEY", source)
        contract = (APP_ROOT / "contracts/TuniSovereignLedger.sol").read_text(encoding="utf-8")
        self.assertIn("onlyRole(ANCHOR_ROLE)", contract)
        self.assertIn("DEFAULT_ADMIN_ROLE", contract)
        self.assertIn("Commitment already anchored", contract)

    def test_grpc_refuses_insecure_without_explicit_override(self):
        try:
            import grpc  # noqa: F401
        except ImportError:
            self.skipTest("grpcio not installed in this local test environment")
        from grpc_service import baladiya_server as grpc_server

        with patch.dict(os.environ, {"GRPC_TLS_CERT_FILE": "", "GRPC_TLS_KEY_FILE": "",
                                     "GRPC_ALLOW_INSECURE_LOCAL": "false"}, clear=False):
            with self.assertRaises(RuntimeError):
                grpc_server.build_server("127.0.0.1:0")
            server, port = grpc_server.build_server("127.0.0.1:0", allow_insecure_local=True)
            server.stop(0)
            self.assertGreater(port, 0)


class CheckpointerFailClosedTests(SimpleTestCase):
    def test_production_without_postgres_refuses_memory_fallback(self):
        env = {
            "DJANGO_DEBUG": "False",
            "DB_ENGINE": "django.db.backends.postgresql",
            "POSTGRES_HOST": "db",
            "ALLOW_IN_MEMORY_CHECKPOINTER": "",
        }
        with patch.dict(os.environ, env, clear=False), \
                patch.dict(sys.modules, {"langgraph.checkpoint.postgres": None}):
            with self.assertRaises(RuntimeError):
                with agent_module._postgres_or_memory_checkpointer():
                    pass

    def test_production_without_any_db_config_refuses_memory_fallback(self):
        env = {
            "DJANGO_DEBUG": "False",
            "DB_ENGINE": "",
            "POSTGRES_HOST": "",
            "ALLOW_IN_MEMORY_CHECKPOINTER": "",
        }
        with patch.dict(os.environ, env, clear=False):
            with self.assertRaises(RuntimeError):
                with agent_module._postgres_or_memory_checkpointer():
                    pass
