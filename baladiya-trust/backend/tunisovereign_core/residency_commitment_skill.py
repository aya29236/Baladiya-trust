"""Skill 3: Privacy-preserving residency commitment and anti-Sybil nullifier.

IMPORTANT: this module does **not** implement a zero-knowledge proof system.
It computes:
  * a deterministic SHA-256 nullifier per (citizen, municipality, year), and
  * a salted SHA-256 commitment over a versioned canonical record.
These are hash commitments.  There is no ZK circuit, no Groth16/PLONK proof,
and no cryptographic range proof.  Any public-facing claim must say
"salted hash commitment", not "zero-knowledge proof".
"""

import hashlib
import os

from .base_skill import BaseAgentSkill
from .commitments import (
    COMMITMENT_SCHEME,
    COMMITMENT_VERSION,
    build_commitment_record,
    compute_commitment,
    generate_salt,
)


class ResidencyCommitmentSkill(BaseAgentSkill):
    """Creates salted SHA-256 commitments and deterministic anti-Sybil nullifiers.

    The privacy guarantee is limited to hiding the witness (citizen identifier
    and allocation details) behind a hash preimage protected by a secret salt.
    The salt and canonical record are returned in the internal receipt so the
    persistence layer can store them off-chain with restricted access; public
    API serializers must strip them with ``public_commitment_receipt``.
    """

    skill_name = "ResidencyCommitmentSkill"
    MAX_QUADRATIC_CREDITS = 100
    COMMITMENT_SCHEME = COMMITMENT_SCHEME
    PROOF_TYPE = "hash_commitment_not_zk_proof"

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
        secret = (salt or "").strip() or os.getenv("RESIDENCY_NULLIFIER_SECRET", "").strip()
        if not secret or secret in {
            "change-me-in-production",
            "replace-with-high-entropy-secret",
        }:
            raise RuntimeError(
                "RESIDENCY_NULLIFIER_SECRET must be configured with a high-entropy secret."
            )
        payload = (
            f"NULLIFIER|{citizen_identifier}|{municipality_code.lower()}|"
            f"{int(budget_year)}|{secret}"
        )
        return "0x" + hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def execute(
        self,
        *,
        citizen_identifier: str,
        municipality_code: str,
        governorate: str,
        budget_year: int = 2026,
        residency_verified: bool = False,
        credits_used: int = 0,
        allocated_amount: float = 0.0,
        budget_cap: float = 10000.0,
        thread_id: str = "baladiya-commitment-001",
        anchor_on_chain: bool = False,
        witness_salt: str | None = None,
    ) -> dict:
        if not residency_verified:
            raise ValueError(
                "Vérification de résidence municipale requise avant l'émission d'un engagement."
            )
        if credits_used < 0 or credits_used > self.MAX_QUADRATIC_CREDITS:
            raise ValueError(
                f"Crédits quadratiques hors limite ({credits_used} > {self.MAX_QUADRATIC_CREDITS})."
            )
        if budget_cap < 0:
            raise ValueError("Le plafond budgétaire ne peut pas être négatif.")
        if allocated_amount < 0 or allocated_amount > budget_cap:
            raise ValueError(
                f"Dépassement du plafond budgétaire ({allocated_amount} > {budget_cap})."
            )

        nullifier = self.compute_residency_nullifier(
            citizen_identifier=citizen_identifier,
            municipality_code=municipality_code,
            budget_year=budget_year,
        )
        effective_salt = witness_salt or generate_salt()
        record = build_commitment_record(
            nullifier_hash=nullifier,
            municipality_code=municipality_code,
            governorate=governorate,
            budget_year=budget_year,
            credits_used=credits_used,
            allocated_amount=allocated_amount,
            budget_cap=budget_cap,
            thread_id=thread_id,
        )
        commitment_hash = compute_commitment(record, effective_salt)

        result = {
            "skill": self.skill_name,
            "nullifier_hash": nullifier,
            "commitment_hash": commitment_hash,
            "commitment_scheme": self.COMMITMENT_SCHEME,
            "record_version": COMMITMENT_VERSION,
            "is_zero_knowledge_proof": False,
            "tx_hash": "",
            "block_number": 0,
            "contract_address": "",
            "network": "Off-Chain-Commitment",
            "is_verified_on_chain": False,
            # Restricted verification material, stripped from public APIs.
            "record": record,
            "verification_salt": effective_salt,
            "public_inputs": {
                "municipality_code": record["municipality_code"],
                "governorate": record["governorate"],
                "budget_year": record["budget_year"],
                "allocated_units": int(round(allocated_amount)),
                "max_quota_units": int(round(budget_cap)),
                "allocated_within_cap": allocated_amount <= budget_cap,
                "credits_within_limit": credits_used <= self.MAX_QUADRATIC_CREDITS,
                "residency_verified_offchain": True,
                "commitment_scheme": self.COMMITMENT_SCHEME,
                "is_zero_knowledge_proof": False,
                "proof_type": self.PROOF_TYPE,
            },
        }

        if anchor_on_chain:
            from contracts.web3_ledger_client import anchor_commitment_on_anvil

            chain_receipt = anchor_commitment_on_anvil(
                commitment_hash=commitment_hash,
                governorate=governorate,
                agent_thread_id=thread_id,
                approved_units=allocated_amount,
                max_quota=max(0.0, budget_cap),
            )
            if chain_receipt.get("commitment_hash") != commitment_hash:
                raise RuntimeError("Anchoring client returned a different commitment hash.")
            result.update({
                "tx_hash": chain_receipt.get("tx_hash", ""),
                "block_number": chain_receipt.get("block_number", 0),
                "contract_address": chain_receipt.get("contract_address", ""),
                "network": chain_receipt["network"],
                "is_verified_on_chain": chain_receipt.get("is_verified_on_chain", False),
                "anchor_error": chain_receipt.get("error"),
            })

        return result
