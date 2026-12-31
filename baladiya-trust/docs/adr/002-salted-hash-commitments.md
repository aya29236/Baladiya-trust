# ADR 002 — Salted SHA-256 Commitments and On-Chain Access Control (F7/F8)

## Context
Earlier revisions described the ledger as a zero-knowledge proof system, used
two competing commitment formulas, generated salts that were not stored (making
verification impossible), and allowed any account to write to
`TuniSovereignLedger.sol`.

## Decision
- The project is **not** a ZK system. `ResidencyCommitmentSkill` computes:
  - a deterministic HMAC-style SHA-256 nullifier per
    `(citizen, municipality, year)` with server secret
    `RESIDENCY_NULLIFIER_SECRET`; and
  - a salted SHA-256 hash commitment over a versioned canonical JSON record
    (`commitments.py` is the single implementation; `version = "v1"`,
    32-byte random salt via `secrets.token_bytes(32)`).
- Public payloads always carry `is_zero_knowledge_proof: false` and
  `commitment_scheme: "SHA-256 salted hash commitment"`.
- The salt and canonical record are stored off-chain on
  `OnChainCommitmentReceipt` (`salt_hex`, `record_json`, `record_version`) for
  restricted recomputation; `commitments.public_commitment_receipt` strips them
  from API responses.
- `GET /api/v1/commitment-receipts/<id>/verify/` recomputes the commitment in
  constant time (`hmac.compare_digest`) and reads the chain back directly.
- `TuniSovereignLedger.sol` enforces role-based access control:
  `DEFAULT_ADMIN_ROLE` manages roles, only `ANCHOR_ROLE` may call
  `anchorSettlement`; duplicate commitment hashes are rejected. The deployer
  receives both roles in the constructor and can grant `ANCHOR_ROLE` to a
  dedicated anchoring account.
- `contracts/web3_ledger_client.py` takes `ANVIL_PRIVATE_KEY` from the
  environment only (no hardcoded default) and anchors idempotently: if the
  commitment already exists on-chain it returns that settlement instead of
  sending a second transaction.

## Consequences
- Verification requires the restricted off-chain salt/record; without them a
  verifier can only confirm the on-chain record bounds, not recompute the hash.
- The ledger keeps no PII or raw GPS; only hash, municipality text, thread id
  and allocation units.
