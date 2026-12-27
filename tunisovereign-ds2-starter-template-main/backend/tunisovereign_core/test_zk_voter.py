from django.test import SimpleTestCase

from .zk_voter_skill import ZKSoulboundResidencyVoterSkill


class ZKSoulboundResidencyVoterSkillTests(SimpleTestCase):
    def setUp(self):
        self.skill = ZKSoulboundResidencyVoterSkill()

    def test_valid_soulbound_proof_hides_identity(self):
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
        self.assertTrue(res["zk_commitment_hash"].startswith("0x"))
        self.assertEqual(len(res["zk_commitment_hash"]), 66)
        self.assertTrue(res["voter_nullifier_hash"].startswith("0x"))
        self.assertNotIn("cin-secret-998877", str(res["public_inputs"]))
        self.assertTrue(res["public_inputs"]["soulbound_residency_valid"])
        self.assertTrue(res["public_inputs"]["range_proof_valid"])

    def test_nullifier_is_deterministic_per_municipality_and_year(self):
        n1 = self.skill.compute_residency_nullifier("user-42", "sbeitla", 2026)
        n2 = self.skill.compute_residency_nullifier("user-42", "sbeitla", 2026)
        n3 = self.skill.compute_residency_nullifier("user-42", "gafsa", 2026)
        self.assertEqual(n1, n2)
        self.assertNotEqual(n1, n3)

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
                credits_used=121,
            )

    def test_rejects_budget_cap_violation(self):
        with self.assertRaises(ValueError):
            self.skill.execute(
                citizen_identifier="user-42",
                municipality_code="sbeitla",
                governorate="Kasserine",
                allocated_amount=15000.0,
                budget_cap=10000.0,
            )
