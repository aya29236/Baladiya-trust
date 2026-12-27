"""Skill 3: Privacy-preserving Soulbound Residency & Quadratic/Tranche ZK Prover."""

import hashlib
import os
from uuid import uuid4

from .base_skill import BaseAgentSkill


class ZKSoulboundResidencyVoterSkill(BaseAgentSkill):
    """
    Generates deterministic zero-knowledge salted commitments and anti-Sybil
    soulbound residency nullifiers without exposing citizen identity or GPS on-chain.
    """

    skill_name = "ZKSoulboundResidencyVoterSkill"
    MAX_QUADRATIC_CREDITS = 100

    def compute_residency_nullifier(
        self,
        citizen_identifier: str,
        municipality_code: str,
        budget_year: int,
        salt: str | None = None,
    ) -> str:
        """Compute deterministic anti-Sybil nullifier scoped to (municipality, year)."""
        if not citizen_identifier or not municipality_code:
            raise ValueError("Identifiant citoyen et code municipalité requis.")
        secret = salt or os.getenv("ZK_NULLIFIER_SALT", "baladiya-soulbound-2026")
        payload = f"SOULBOUND|{citizen_identifier}|{municipality_code.lower()}|{int(budget_year)}|{secret}"
        return "0x" + hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def execute(
        self,
        *,
        citizen_identifier: str,
        municipality_code: str,
        governorate: str,
        budget_year: int = 2026,
        residency_verified: bool = True,
        credits_used: int = 0,
        allocated_amount: float = 0.0,
        budget_cap: float = 10000.0,
        thread_id: str = "baladiya-zk-001",
        anchor_on_chain: bool = False,
        witness_salt: str | None = None,
    ) -> dict:
        if not residency_verified:
            raise ValueError("Preuve de résidence municipale requise (Soulbound check).")
        if credits_used < 0 or credits_used > self.MAX_QUADRATIC_CREDITS:
            raise ValueError(
                f"Crédits quadratiques hors limite ({credits_used} > {self.MAX_QUADRATIC_CREDITS})."
            )
        if allocated_amount < 0 or allocated_amount > budget_cap:
            raise ValueError(
                f"Dépassement du plafond budgétaire ({allocated_amount} > {budget_cap})."
            )

        nullifier = self.compute_residency_nullifier(
            citizen_identifier=citizen_identifier,
            municipality_code=municipality_code,
            budget_year=budget_year,
        )
        effective_salt = witness_salt or f"{thread_id}:{uuid4().hex[:8]}"
        witness = (
            f"{nullifier}|{municipality_code}|{governorate}|"
            f"{credits_used}|{allocated_amount:.2f}|{budget_cap:.2f}|{effective_salt}"
        )
        commitment_hash = "0x" + hashlib.sha256(witness.encode("utf-8")).hexdigest()

        result = {
            "skill": self.skill_name,
            "voter_nullifier_hash": nullifier,
            "zk_commitment_hash": commitment_hash,
            "tx_hash": "",
            "block_number": 0,
            "contract_address": "",
            "network": "Off-Chain-ZK-Witness",
            "is_verified_on_chain": False,
            "public_inputs": {
                "municipality_code": municipality_code,
                "governorate": governorate,
                "budget_year": int(budget_year),
                "allocated_units": int(round(allocated_amount)),
                "max_quota_units": int(round(budget_cap)),
                "range_proof_valid": allocated_amount <= budget_cap,
                "credit_cap_valid": credits_used <= self.MAX_QUADRATIC_CREDITS,
                "soulbound_residency_valid": True,
            },
        }

        if anchor_on_chain:
            from contracts.web3_zk_client import anchor_commitment_on_anvil

            chain_receipt = anchor_commitment_on_anvil(
                node_code=f"BALADIYA-{municipality_code.upper()}",
                governorate=governorate,
                agent_thread_id=thread_id,
                approved_units=allocated_amount,
                max_quota=max(1.0, budget_cap),
                salt=effective_salt,
            )
            result.update({
                "zk_commitment_hash": chain_receipt["zk_commitment_hash"],
                "tx_hash": chain_receipt["tx_hash"],
                "block_number": chain_receipt["block_number"],
                "contract_address": chain_receipt.get("contract_address", ""),
                "network": chain_receipt["network"],
                "is_verified_on_chain": chain_receipt["is_verified_on_chain"],
            })

        return result
