"""Canonical salted-hash commitment primitives (single source of truth).

This is **not** a zero-knowledge proof system.  A commitment is the SHA-256
hash of a versioned, canonically serialised record and a 32-byte random salt.
The salt and the record stay off-chain with restricted access; the commitment
hash and public allocation bounds are anchored on TuniSovereignLedger.sol.

Every caller (agent skill, persistence, verification endpoint, Web3 client)
must use ``compute_commitment`` below; do not implement a second commitment
formula anywhere else.
"""

import hashlib
import hmac
import json
import re
import secrets
from decimal import Decimal, InvalidOperation

COMMITMENT_VERSION = "v1"
COMMITMENT_SCHEME = "SHA-256 salted hash commitment"
_HEX_32_BYTES = re.compile(r"^[0-9a-f]{64}$")

# Fields that are never part of the public API response.
PRIVATE_RECEIPT_KEYS = frozenset({"verification_salt", "record", "salt_hex"})


def generate_salt() -> str:
    """Return a fresh 32-byte random salt encoded as lowercase hex."""
    return secrets.token_bytes(32).hex()


def _fixed_amount(value: str | int | float | Decimal) -> str:
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError(f"Invalid monetary amount for commitment: {value!r}") from exc
    if not amount.is_finite():
        raise ValueError("Commitment amounts must be finite.")
    return f"{amount.quantize(Decimal('0.01')):.2f}"


def build_commitment_record(
    *,
    nullifier_hash: str,
    municipality_code: str,
    governorate: str,
    budget_year: int,
    credits_used: int,
    allocated_amount: str | int | float | Decimal,
    budget_cap: str | int | float | Decimal,
    thread_id: str,
) -> dict:
    """Build the versioned canonical record that gets committed to."""
    if not nullifier_hash or not re.fullmatch(r"0x[0-9a-f]{64}", str(nullifier_hash)):
        raise ValueError("A 32-byte hex nullifier_hash is required.")
    if not municipality_code or not str(municipality_code).strip():
        raise ValueError("municipality_code is required.")
    return {
        "version": COMMITMENT_VERSION,
        "nullifier_hash": str(nullifier_hash),
        "municipality_code": str(municipality_code).strip().lower(),
        "governorate": str(governorate).strip(),
        "budget_year": int(budget_year),
        "credits_used": int(credits_used),
        "allocated_tnd": _fixed_amount(allocated_amount),
        "budget_cap_tnd": _fixed_amount(budget_cap),
        "thread_id": str(thread_id),
    }


def canonical_record_json(record: dict) -> str:
    """Deterministic JSON: sorted keys, no whitespace, UTF-8 text."""
    return json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def validate_salt(salt_hex: str) -> str:
    if not isinstance(salt_hex, str) or not _HEX_32_BYTES.fullmatch(salt_hex):
        raise ValueError("Commitment salt must be 32 random bytes encoded as 64 lowercase hex chars.")
    return salt_hex


def compute_commitment(record: dict, salt_hex: str) -> str:
    """The one and only commitment function: SHA-256(version|canonical record|salt)."""
    if not isinstance(record, dict) or record.get("version") != COMMITMENT_VERSION:
        raise ValueError(f"Commitment record must use version {COMMITMENT_VERSION}.")
    salt = validate_salt(salt_hex)
    payload = f"{COMMITMENT_VERSION}|{canonical_record_json(record)}|{salt}"
    return "0x" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def verify_commitment(record: dict, salt_hex: str, expected_commitment: str) -> bool:
    """Recompute a commitment and compare in constant time."""
    if not expected_commitment:
        return False
    try:
        recomputed = compute_commitment(record, salt_hex)
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(recomputed, str(expected_commitment))


def public_commitment_receipt(receipt: dict | None) -> dict:
    """Strip restricted verification material before sending to a client."""
    if not isinstance(receipt, dict):
        return {}
    return {k: v for k, v in receipt.items() if k not in PRIVATE_RECEIPT_KEYS}
