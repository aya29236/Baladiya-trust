"""Web3.py client for the TuniSovereignLedger.sol salted-commitment registry.

The ledger anchors a salted SHA-256 hash commitment and allocation bounds.
It is **not** a zero-knowledge verifier: no proof is generated or checked by
the contract.  It runs against Foundry Anvil (ChainID 31337) or a configured
EVM RPC.

The commitment hash is computed once by
``tunisovereign_core.commitments.compute_commitment``; this module never
invents a second hashing formula.
"""

import json
import logging
import os
from functools import lru_cache
from pathlib import Path

from solcx import compile_standard, get_installed_solc_versions, install_solc
from web3 import Web3

LOGGER = logging.getLogger("baladiya.ledger")
SOLC_VERSION = "0.8.20"
CONTRACT_PATH = Path(__file__).resolve().parent / "TuniSovereignLedger.sol"
DEPLOYED_CACHE_PATH = Path(__file__).resolve().parent / ".deployed_ledger.json"


@lru_cache(maxsize=1)
def compile_ledger_contract() -> tuple[list, str]:
    """Compile TuniSovereignLedger.sol and return (abi, bytecode)."""
    installed = [str(v) for v in get_installed_solc_versions()]
    if SOLC_VERSION not in installed:
        install_solc(SOLC_VERSION)

    source = CONTRACT_PATH.read_text(encoding="utf-8")
    compiled = compile_standard(
        {
            "language": "Solidity",
            "sources": {"TuniSovereignLedger.sol": {"content": source}},
            "settings": {
                "outputSelection": {
                    "*": {"*": ["abi", "metadata", "evm.bytecode", "evm.bytecode.object"]}
                }
            },
        },
        solc_version=SOLC_VERSION,
    )
    contract_data = compiled["contracts"]["TuniSovereignLedger.sol"]["TuniSovereignLedger"]
    return contract_data["abi"], contract_data["evm"]["bytecode"]["object"]


_DEPLOYED_CACHE: dict[str, str] = {}


def _load_persisted_address(rpc_url: str) -> str:
    if rpc_url in _DEPLOYED_CACHE:
        return _DEPLOYED_CACHE[rpc_url]
    if DEPLOYED_CACHE_PATH.exists():
        try:
            data = json.loads(DEPLOYED_CACHE_PATH.read_text(encoding="utf-8"))
            addr = data.get(rpc_url, "")
            if addr:
                _DEPLOYED_CACHE[rpc_url] = addr
                return addr
        except (OSError, ValueError) as exc:
            LOGGER.warning("Could not read persisted ledger address cache: %s", exc)
    return ""


def _save_persisted_address(rpc_url: str, address: str) -> None:
    _DEPLOYED_CACHE[rpc_url] = address
    try:
        existing = {}
        if DEPLOYED_CACHE_PATH.exists():
            existing = json.loads(DEPLOYED_CACHE_PATH.read_text(encoding="utf-8"))
        existing[rpc_url] = address
        DEPLOYED_CACHE_PATH.write_text(json.dumps(existing, indent=2), encoding="utf-8")
    except (OSError, ValueError) as exc:
        LOGGER.warning("Could not persist ledger address cache: %s", exc)


def _required_private_key() -> str:
    private_key = os.getenv("ANVIL_PRIVATE_KEY", "").strip()
    if not private_key:
        raise RuntimeError("ANVIL_PRIVATE_KEY must be provided via the environment.")
    return private_key


def _send_tx(w3: Web3, tx_dict: dict, private_key: str):
    account = w3.eth.account.from_key(private_key)
    tx_dict.setdefault("from", account.address)
    tx_dict.setdefault("nonce", w3.eth.get_transaction_count(account.address))
    tx_dict.setdefault("chainId", w3.eth.chain_id)
    if "maxFeePerGas" not in tx_dict and "gasPrice" not in tx_dict:
        tx_dict["gasPrice"] = w3.eth.gas_price
    if "gas" not in tx_dict:
        tx_dict["gas"] = w3.eth.estimate_gas(tx_dict)

    signed = w3.eth.account.sign_transaction(tx_dict, private_key=private_key)
    raw_tx = getattr(signed, "raw_transaction", None) or signed.rawTransaction
    tx_hash = w3.eth.send_raw_transaction(raw_tx)
    return w3.eth.wait_for_transaction_receipt(tx_hash, timeout=30)


def get_or_deploy_contract(w3: Web3, private_key: str) -> tuple[object, str]:
    """Return a Web3 Contract instance for TuniSovereignLedger, deploying if needed."""
    abi, bytecode = compile_ledger_contract()
    rpc_url = getattr(w3.provider, "endpoint_uri", "default")

    env_addr = os.getenv("LEDGER_CONTRACT_ADDRESS", "").strip()
    candidate_addr = env_addr or _load_persisted_address(rpc_url)
    if candidate_addr and w3.eth.get_code(Web3.to_checksum_address(candidate_addr)):
        checksum_addr = Web3.to_checksum_address(candidate_addr)
        return w3.eth.contract(address=checksum_addr, abi=abi), checksum_addr

    factory = w3.eth.contract(abi=abi, bytecode=bytecode)
    deploy_tx = factory.constructor().build_transaction({"gas": 1_500_000})
    receipt = _send_tx(w3, deploy_tx, private_key)
    if int(receipt.status) != 1 or not receipt.contractAddress:
        raise RuntimeError("TuniSovereignLedger deployment transaction failed.")
    contract_address = Web3.to_checksum_address(receipt.contractAddress)
    _save_persisted_address(rpc_url, contract_address)
    return w3.eth.contract(address=contract_address, abi=abi), contract_address


def _confirmed_receipt(commitment_hash: str, contract_address: str, record, network: str) -> dict:
    return {
        "commitment_hash": commitment_hash,
        "tx_hash": "",
        "block_number": 0,
        "contract_address": contract_address,
        "network": network,
        "is_verified_on_chain": True,
        "already_anchored": True,
        "public_inputs": {
            "governorate": record[1],
            "allocated_units": int(record[3]),
            "max_quota_units": int(record[4]),
            "allocated_within_cap": int(record[3]) <= int(record[4]),
        },
    }


def anchor_commitment_on_anvil(
    commitment_hash: str,
    governorate: str,
    agent_thread_id: str,
    approved_units: float,
    max_quota: float,
) -> dict:
    """Anchor an already-computed commitment on TuniSovereignLedger.sol.

    Idempotent: if the commitment is already stored on-chain, the existing
    settlement is returned instead of sending a second transaction.  If the
    RPC node is unreachable or the transaction fails, no receipt is fabricated:
    ``is_verified_on_chain`` is False and ``tx_hash`` is empty.
    """
    if not commitment_hash or len(commitment_hash) != 66 or not commitment_hash.startswith("0x"):
        raise ValueError("A 32-byte hex commitment_hash is required.")
    if approved_units < 0 or max_quota < 0 or approved_units > max_quota:
        raise ValueError("Allocation out of bounds.")
    private_key = _required_private_key()
    commitment_bytes32 = bytes.fromhex(commitment_hash.removeprefix("0x"))

    alloc_int = max(0, int(round(approved_units)))
    quota_int = max(0, int(round(max_quota)))

    rpc_url = os.getenv("WEB3_RPC_URL", "http://localhost:8545")
    w3 = Web3(Web3.HTTPProvider(rpc_url, request_kwargs={"timeout": 5}))
    try:
        connected = w3.is_connected()
    except Exception as exc:  # pragma: no cover - depends on external RPC
        LOGGER.warning("EVM RPC connection check failed: %s", exc)
        connected = False

    public_inputs = {
        "governorate": governorate,
        "allocated_units": alloc_int,
        "max_quota_units": quota_int,
        "allocated_within_cap": alloc_int <= quota_int,
    }
    if not connected:
        return {
            "commitment_hash": commitment_hash,
            "tx_hash": "",
            "block_number": 0,
            "contract_address": "",
            "network": "Offline (EVM RPC unreachable; nothing anchored)",
            "status": "OFFLINE",
            "is_verified_on_chain": False,
            "error": "EVM RPC unreachable",
            "public_inputs": public_inputs,
        }

    try:
        network = f"Foundry-Anvil-Live (ChainID {w3.eth.chain_id})"
        contract, contract_address = get_or_deploy_contract(w3, private_key)
        # Idempotency: a retried anchoring must not create a second record/tx.
        existing = contract.functions.settlements(commitment_bytes32).call()
        if int(existing[5]) > 0:
            return _confirmed_receipt(commitment_hash, contract_address, existing, network)

        fn_call = contract.functions.anchorSettlement(
            commitment_bytes32,
            governorate,
            agent_thread_id,
            alloc_int,
            quota_int,
        )
        tx = fn_call.build_transaction({"gas": 350_000})
        receipt = _send_tx(w3, tx, private_key)
        tx_hash_hex = "0x" + receipt.transactionHash.hex().removeprefix("0x")
        confirmed = int(receipt.status) == 1
        return {
            "commitment_hash": commitment_hash,
            "tx_hash": tx_hash_hex if confirmed else "",
            "block_number": int(receipt.blockNumber) if confirmed else 0,
            "contract_address": contract_address,
            "network": network,
            "status": "CONFIRMED" if confirmed else "FAILED",
            "is_verified_on_chain": confirmed,
            "public_inputs": public_inputs,
        }
    except Exception as exc:
        LOGGER.warning("On-chain anchoring failed for %s: %s", commitment_hash, exc)
        return {
            "commitment_hash": commitment_hash,
            "tx_hash": "",
            "block_number": 0,
            "contract_address": "",
            "network": "Anchoring failed (no confirmed receipt)",
            "status": "FAILED",
            "is_verified_on_chain": False,
            "error": str(exc),
            "public_inputs": public_inputs,
        }


def verify_settlement_on_chain(
    commitment_hash: str,
    contract_address: str | None = None,
) -> dict:
    """Read back an anchored commitment directly from TuniSovereignLedger.sol."""
    rpc_url = os.getenv("WEB3_RPC_URL", "http://localhost:8545")
    w3 = Web3(Web3.HTTPProvider(rpc_url, request_kwargs={"timeout": 5}))
    if not w3.is_connected():
        return {"connected": False, "verified": False}

    abi, _ = compile_ledger_contract()
    rpc_url = getattr(w3.provider, "endpoint_uri", "default")
    addr = contract_address or os.getenv("LEDGER_CONTRACT_ADDRESS", "") or _load_persisted_address(rpc_url)
    if not addr:
        return {"connected": True, "verified": False, "detail": "No deployed contract address."}

    contract = w3.eth.contract(address=Web3.to_checksum_address(addr), abi=abi)
    try:
        key = bytes.fromhex(commitment_hash.removeprefix("0x"))
        record = contract.functions.settlements(key).call()
    except (ValueError, Exception) as exc:  # web3 raises various provider errors
        return {"connected": True, "verified": False, "detail": str(exc)}
    # AnchoredSettlement tuple: (hash, governorate, agentThreadId, allocatedUnits, maxQuotaUnits, timestamp, verifierAgent)
    return {
        "connected": True,
        "verified": int(record[5]) > 0,
        "contract_address": addr,
        "governorate": record[1],
        "agent_thread_id": record[2],
        "allocated_units": int(record[3]),
        "max_quota_units": int(record[4]),
        "timestamp": int(record[5]),
        "verifier_agent": record[6],
    }


if __name__ == "__main__":
    import sys

    ROOT = Path(__file__).resolve().parents[1]
    if str(ROOT / "backend") not in sys.path:
        sys.path.insert(0, str(ROOT / "backend"))
    from tunisovereign_core.commitments import (
        build_commitment_record,
        compute_commitment,
        generate_salt,
    )

    salt = generate_salt()
    record = build_commitment_record(
        nullifier_hash="0x" + "11" * 32,
        municipality_code="sbeitla",
        governorate="Kasserine",
        budget_year=2026,
        credits_used=0,
        allocated_amount=3150.0,
        budget_cap=4200.0,
        thread_id="baladiya-test-001",
    )
    res = anchor_commitment_on_anvil(
        commitment_hash=compute_commitment(record, salt),
        governorate="Kasserine",
        agent_thread_id="baladiya-test-001",
        approved_units=3150.0,
        max_quota=4200.0,
    )
    print("Anchored Commitment Receipt:", res)
    if res["is_verified_on_chain"]:
        print("On-Chain Readback:", verify_settlement_on_chain(res["commitment_hash"], res["contract_address"]))
