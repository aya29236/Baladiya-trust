import os
from unittest.mock import patch

from django.test import SimpleTestCase

from .residency_commitment_skill import ResidencyCommitmentSkill

TEST_SECRET = "unit-test-nullifier-secret-0123456789"  # nosec B105 # dummy test-only nullifier secret


class ResidencyCommitmentSkillTests(SimpleTestCase):
    def setUp(self):
        self.skill = ResidencyCommitmentSkill()
        self.env_patcher = patch.dict(
            os.environ,
            {"RESIDENCY_NULLIFIER_SECRET": TEST_SECRET},
        )
        self.env_patcher.start()
        self.addCleanup(self.env_patcher.stop)

    def test_valid_commitment_is_honestly_labelled_as_non_zk(self):
        res = self.skill.execute(
            citizen_identifier="cin-secret-998877",
            municipality_code="sbeitla",
            governorate="Kasserine",
            budget_year=2026,
            residency_verified=True,
            credits_used=36,
            allocated_amount=320.0,
            budget_cap=10000.0,
            anchor_on_chain=False,
        )
        self.assertTrue(res["commitment_hash"].startswith("0x"))
        self.assertEqual(len(res["commitment_hash"]), 66)
        self.assertTrue(res["nullifier_hash"].startswith("0x"))
        self.assertEqual(res["nullifier_hash"][2:], res["nullifier_hash"][2:].lower())
        self.assertIs(res["is_zero_knowledge_proof"], False)
        self.assertEqual(res["commitment_scheme"], "SHA-256 salted hash commitment")
        self.assertEqual(res["public_inputs"]["proof_type"], "hash_commitment_not_zk_proof")
        self.assertIs(res["public_inputs"]["is_zero_knowledge_proof"], False)
        self.assertNotIn("cin-secret-998877", str(res))
        self.assertNotIn("cin-secret-998877", str(res["public_inputs"]))
        self.assertTrue(res["public_inputs"]["allocated_within_cap"])
        self.assertTrue(res["public_inputs"]["credits_within_limit"])
        self.assertTrue(res["public_inputs"]["residency_verified_offchain"])
        # There is no range proof or ZK circuit in this design; do not fake flags.
        self.assertNotIn("range_proof_valid", res["public_inputs"])
        self.assertNotIn("soulbound_residency_valid", res["public_inputs"])

    def test_nullifier_is_deterministic_per_municipality_and_year(self):
        n1 = self.skill.compute_residency_nullifier("user-42", "sbeitla", 2026)
        n2 = self.skill.compute_residency_nullifier("user-42", "sbeitla", 2026)
        n3 = self.skill.compute_residency_nullifier("user-42", "gafsa", 2026)
        n4 = self.skill.compute_residency_nullifier("user-42", "sbeitla", 2027)
        n5 = self.skill.compute_residency_nullifier("user-42", "sbeitla", 2026, salt="other-secret")
        self.assertEqual(n1, n2)
        self.assertNotEqual(n1, n3)
        self.assertNotEqual(n1, n4)
        self.assertNotEqual(n1, n5)

    def test_missing_signing_secret_fails_closed(self):
        with patch.dict(os.environ, {"RESIDENCY_NULLIFIER_SECRET": ""}, clear=False):  # nosec B105 # intentionally empty test env value
            with self.assertRaises(RuntimeError):
                self.skill.compute_residency_nullifier("user-42", "sbeitla", 2026)

    def test_rejects_unverified_residency_and_over_credit_cap(self):
        with self.assertRaises(ValueError):
            self.skill.execute(
                citizen_identifier="user-42",
                municipality_code="sbeitla",
                governorate="Kasserine",
                residency_verified=False,
            )
        with self.assertRaises(ValueError):
            self.skill.execute(
                citizen_identifier="user-42",
                municipality_code="sbeitla",
                governorate="Kasserine",
                residency_verified=True,
                credits_used=101,
            )

    def test_rejects_budget_cap_violation(self):
        with self.assertRaises(ValueError):
            self.skill.execute(
                citizen_identifier="user-42",
                municipality_code="sbeitla",
                governorate="Kasserine",
                residency_verified=True,
                allocated_amount=15000.0,
                budget_cap=10000.0,
            )
