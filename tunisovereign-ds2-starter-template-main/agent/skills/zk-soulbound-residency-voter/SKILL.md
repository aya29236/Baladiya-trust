---
name: zk-soulbound-residency-voter
description: Generates privacy-preserving salted SHA-256 commitments, anti-Sybil soulbound residency nullifiers, and Foundry Anvil on-chain anchors.
---

# ZKSoulboundResidencyVoterSkill

- **Implementation**: `backend/tunisovereign_core/zk_voter_skill.py` + `contracts/web3_zk_client.py` + `contracts/TuniSovereignLedger.sol`
- **Unit Tests**: `backend/tunisovereign_core/test_zk_voter.py`

## When to Use
Use before anchoring a quadratic vote eligibility proof or public-works tranche disbursement on Foundry Anvil (`TuniSovereignLedger.sol`).

## Contract
- `execute(citizen_identifier, municipality_code, governorate, budget_year=2026, residency_verified=True, credits_used=0, allocated_amount=0.0, budget_cap=10000.0, thread_id=..., anchor_on_chain=False) -> dict`
- Enforces `residency_verified == True`, `credits_used <= 100`, and `allocated_amount <= budget_cap`.
- Emits deterministic `voter_nullifier_hash` and salted `zk_commitment_hash` without revealing citizen identity or GPS coordinates on-chain.
