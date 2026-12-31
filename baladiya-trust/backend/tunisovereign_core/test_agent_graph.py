from pathlib import Path
import sys
from unittest.mock import patch

from django.test import SimpleTestCase

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent import langgraph_agent as agent_module  # noqa: E402


class PolicyAndReplanTests(SimpleTestCase):
    def test_missing_telemetry_fails_policy_gate_honestly(self):
        state = {
            "anomaly_report": {
                "status": "NO_TELEMETRY",
                "latest_reading": None,
                "forecast_lag_next_horizon_pct": None,
            },
            "approved_amount_tnd": 100.0,
            "budget_cap_tnd": 500.0,
            "mcp_allocation": {},
        }
        result = agent_module.policy_gate_node(state)
        self.assertIn("MISSING_TELEMETRY", result["policy_violations"])
        self.assertFalse(result["compliance_ok"])

    def test_ml_audit_without_telemetry_does_not_fabricate_sensor_values(self):
        result = agent_module.ml_audit_node({"thread_id": "t-no-telemetry", "persist_to_db": False})
        report = result["anomaly_report"]
        self.assertEqual(report["status"], "NO_TELEMETRY")
        self.assertIsNone(report["latest_reading"])
        self.assertIsNone(report["forecast_lag_next_horizon_pct"])
        self.assertEqual(report["total_readings"], 0)
        self.assertFalse(report["ml_model_applied"])
        self.assertNotIn("observed_progress", str(report))

    def test_ml_audit_with_telemetry_keeps_real_anomaly_readings(self):
        readings = [
            {
                "observed_progress": 25.0,
                "simulated_disbursed_percent": 62.0,
                "latitude": 35.237,
                "longitude": 9.120,
            }
        ]
        result = agent_module.ml_audit_node({
            "thread_id": "t-real-telemetry",
            "telemetry_readings": readings,
            "persist_to_db": False,
        })
        report = result["anomaly_report"]
        self.assertEqual(report["status"], "AVAILABLE")
        self.assertEqual(report["latest_reading"]["observed_progress"], 25.0)
        self.assertEqual(report["latest_reading"]["disbursement_lag_pct"], 37.0)
        self.assertTrue(report["latest_reading"]["is_anomaly"])

    def test_replan_never_mutates_sensor_anomaly_report(self):
        anomaly_report = {
            "status": "AVAILABLE",
            "latest_reading": {
                "observed_progress": 25.0,
                "disbursement_lag_pct": 37.0,
                "geo_distance_km": 240.5,
                "is_anomaly": True,
                "severity": "CRITICAL",
            },
        }
        state = {
            "anomaly_report": anomaly_report,
            "approved_amount_tnd": 320.0,
            "budget_cap_tnd": 500.0,
            "policy_violations": [
                "PROGRESS_LAG (37.0% > 20.0%)",
                "LOCATION_OUTLIER (240.50km > 5.0km)",
            ],
            "retry_count": 0,
            "max_retries": 1,
        }
        result = agent_module.replan_cap_node(state)

        # The anomaly report is not part of the update and the input object is untouched.
        self.assertNotIn("anomaly_report", result)
        self.assertNotIn("latest_reading", result)
        self.assertNotIn("disbursement_lag_pct", result)
        self.assertNotIn("geo_distance_km", result)
        self.assertEqual(anomaly_report["latest_reading"]["disbursement_lag_pct"], 37.0)
        self.assertEqual(anomaly_report["latest_reading"]["geo_distance_km"], 240.5)
        self.assertEqual(result["approved_amount_tnd"], 0.0)
        self.assertTrue(result["tranche_frozen_by_agent"])
        self.assertEqual(result["retry_count"], 1)

        # After self-correction the policy gate must still see the real violation.
        next_state = {**state, **result}
        gate = agent_module.policy_gate_node({
            **next_state,
            "telemetry_readings": None,
        })
        # policy_gate_node reads the original anomaly_report from state.
        self.assertFalse(gate["compliance_ok"])
        self.assertIn("PROGRESS_LAG (37.0% > 20.0%)", gate["policy_violations"])
        self.assertEqual(
            agent_module._route_after_policy_gate({**next_state, **gate}),
            "blocked_policy",
        )

    def test_budget_only_violation_self_corrects_action_without_touching_report(self):
        anomaly_report = {
            "status": "AVAILABLE",
            "latest_reading": {
                "observed_progress": 50.0,
                "disbursement_lag_pct": 2.0,
                "geo_distance_km": 0.1,
                "is_anomaly": False,
                "severity": "LOW",
            },
        }
        state = {
            "anomaly_report": anomaly_report,
            "approved_amount_tnd": 900.0,
            "budget_cap_tnd": 500.0,
            "policy_violations": ["BUDGET_CAP_EXCEEDED (900.00 > 500.00 TND)"],
            "retry_count": 0,
            "max_retries": 1,
        }
        result = agent_module.replan_cap_node(state)
        self.assertEqual(result["approved_amount_tnd"], 500.0)
        self.assertFalse(result["tranche_frozen_by_agent"])
        self.assertNotIn("anomaly_report", result)

    def test_human_gate_routes(self):
        self.assertEqual(
            agent_module._route_after_policy_gate({
                "compliance_ok": True,
                "require_human_approval": True,
                "human_approved": False,
            }),
            "await_human",
        )
        self.assertEqual(
            agent_module._route_after_human_gate({
                "awaiting_approval": True,
                "human_approved": False,
                "compliance_ok": True,
            }),
            "end",
        )
        self.assertEqual(
            agent_module._route_after_human_gate({
                "awaiting_approval": False,
                "human_approved": True,
                "compliance_ok": True,
            }),
            "anchor_settlement",
        )


class HumanGateInvariantTests(SimpleTestCase):
    def test_run_loop_ignores_client_supplied_approval_flags(self):
        captured = {}

        class FakeGraph:
            def invoke(self, state, config=None):
                captured.update(state)
                return state

        with patch.object(
            agent_module, "build_baladiya_graph", return_value=FakeGraph()
        ), patch.object(
            agent_module,
            "_postgres_or_memory_checkpointer",
            side_effect=lambda: _null_context(),
        ):
            result = agent_module.run_sovereign_agent_loop({
                "thread_id": "client-approval-attempt",
                "darja_input": "test",
                "human_approved": True,
                "require_human_approval": False,
                "human_approver": "attacker",
                "persist_to_db": False,
            })

        self.assertTrue(captured["require_human_approval"])
        self.assertFalse(captured["human_approved"])
        self.assertEqual(captured["human_approver"], "")
        self.assertFalse(result["human_approved"])

    def test_confidence_score_is_not_hardcoded(self):
        self.assertIsNone(agent_module.BaladiyaAgentState.__annotations__.get("confidence_score"))
        result = agent_module.synthesize_report_node.__code__.co_consts
        # No literal 0.92 should remain in the agent module source.
        source = Path(agent_module.__file__).read_text(encoding="utf-8")
        self.assertNotIn("0.92", source)
        self.assertIsNotNone(result)

    def test_resume_requires_awaiting_thread_and_records_decision(self):
        snapshot = type("Snapshot", (), {
            "values": {
                "execution_status": "AWAITING_APPROVAL",
                "awaiting_approval": True,
                "persist_to_db": False,
                "thread_id": "thread-awaiting",
            }
        })()

        class FakeGraph:
            def __init__(self):
                self.updates = []
                self.invoked = False

            def get_state(self, config):
                return snapshot

            def update_state(self, config, update, as_node=None):
                self.updates.append((update, as_node))

            def invoke(self, value, config):
                self.invoked = True
                return {
                    **snapshot.values,
                    **self.updates[-1][0],
                    "execution_status": "SETTLED",
                }

        fake = FakeGraph()
        with patch.object(
            agent_module, "build_baladiya_graph", return_value=fake
        ), patch.object(
            agent_module,
            "_postgres_or_memory_checkpointer",
            side_effect=lambda: _null_context(),
        ):
            result = agent_module.resume_sovereign_agent_loop(
                thread_id="thread-awaiting",
                approver_username="auditor1",
                approved=True,
                note="checked",
            )

        self.assertTrue(fake.invoked)
        self.assertEqual(fake.updates[-1][0]["human_approver"], "auditor1")
        self.assertTrue(fake.updates[-1][0]["human_approved"])
        self.assertEqual(fake.updates[-1][0]["human_decision"], "APPROVED")
        self.assertEqual(result["execution_status"], "SETTLED")

    def test_resume_rejects_non_awaiting_thread(self):
        snapshot = type("Snapshot", (), {
            "values": {"execution_status": "SETTLED", "awaiting_approval": False}
        })()
        fake = type("FakeGraph", (), {"get_state": lambda self, config: snapshot})()
        with patch.object(
            agent_module, "build_baladiya_graph", return_value=fake
        ), patch.object(
            agent_module,
            "_postgres_or_memory_checkpointer",
            side_effect=lambda: _null_context(),
        ):
            with self.assertRaises(ValueError):
                agent_module.resume_sovereign_agent_loop(
                    thread_id="thread-done",
                    approver_username="auditor1",
                    approved=True,
                )


    def test_persistence_skips_incomplete_anomaly_instead_of_writing_zero_lag(self):
        fake_event_model = type("EventModel", (), {})()
        from unittest.mock import MagicMock

        fake_event_model.objects = MagicMock()
        fake_execution_model = MagicMock()
        fake_execution_model.objects.filter.return_value.order_by.return_value.first.return_value = None
        fake_muni_model = MagicMock()
        fake_muni_model.objects.filter.return_value.first.return_value = None
        state = {
            "thread_id": "thread-incomplete-anomaly",
            "municipality_code": "sbeitla",
            "anomaly_report": {
                "status": "AVAILABLE",
                "latest_reading": {
                    "is_anomaly": True,
                    "anomaly_type": "PROGRESS_LAG",
                    "severity": "CRITICAL",
                    # Missing disbursement_lag_pct/geo_distance_km must not become 0.0.
                },
                "forecast_lag_next_horizon_pct": None,
            },
            "execution_status": "BLOCKED",
        }
        with patch("tunisovereign_core.models.AnomalyAndForecastEvent", fake_event_model), \
                patch("tunisovereign_core.models.AgentLoopExecution", fake_execution_model), \
                patch("tunisovereign_core.models.Municipality", fake_muni_model), \
                patch("tunisovereign_core.models.CitizenProposal", MagicMock()), \
                patch("tunisovereign_core.models.OnChainCommitmentReceipt", MagicMock()), \
                patch.object(agent_module, "broadcast_live_event"), \
                patch.object(agent_module, "notify_n8n_boundary"):
            agent_module._persist_execution_and_notify(state, "blocked")
        fake_event_model.objects.create.assert_not_called()


class _null_context:
    def __enter__(self):
        return object()

    def __exit__(self, exc_type, exc, tb):
        return False
