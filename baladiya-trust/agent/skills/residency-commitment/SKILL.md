---
name: residency-commitment
description: Generates salted SHA-256 allocation commitments, deterministic anti-Sybil residency nullifiers, and Foundry Anvil on-chain anchors. This is NOT a zero-knowledge proof system.
---

# ResidencyCommitmentSkill

- **Implementation**: `backend/tunisovereign_core/residency_commitment_skill.py` + `contracts/web3_ledger_client.py` + `contracts/TuniSovereignLedger.sol`
- **Unit Tests**: `backend/tunisovereign_core/test_residency_commitment.py`

## Honest Cryptographic Scope

This skill does **not** implement zero-knowledge proofs. There is no ZK circuit,
no Groth16/PLONK prover, and no on-chain proof verifier. What it provides:

1. A deterministic anti-Sybil **nullifier** scoped to `(citizen, municipality, year)`
   using a server-side secret (`RESIDENCY_NULLIFIER_SECRET`).
2. A **salted SHA-256 hash commitment** over off-chain allocation bounds.
   The public inputs expose only bounds (`allocated_units`, `max_quota_units`,
   municipality/governorate/year) and explicit metadata:
   `commitment_scheme = "SHA-256 salted hash commitment"` and
   `is_zero_knowledge_proof = False`.

## Interface

`execute(citizen_identifier, municipality_code, governorate, budget_year=2026, residency_verified=True, credits_used=0, allocated_amount=0.0, budget_cap=10000.0, thread_id=..., anchor_on_chain=False) -> dict`

- Enforces `residency_verified == True`, `credits_used <= 100`, and `allocated_amount <= budget_cap`.
- Emits `nullifier_hash`, `commitment_hash`, `commitment_scheme`, `is_zero_knowledge_proof: False`, `public_inputs`, plus restricted off-chain `verification_salt` (32 random bytes) and canonical `record` so the commitment can be recomputed later via `commitments.py`. API responses strip the salt and record (`public_commitment_receipt`).
- When `anchor_on_chain=True`, anchors through `contracts/web3_ledger_client.py` on `TuniSovereignLedger.sol` (`anchorSettlement`). If the RPC node is unreachable, nothing is anchored and `is_verified_on_chain` is `False`.
