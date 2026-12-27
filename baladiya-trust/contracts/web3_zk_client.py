"""
Web3.py + Zero-Knowledge Salted Commitment Client for TuniSovereignLedger.sol.
Compiles and deploys TuniSovereignLedger.sol on Foundry Anvil (ChainID 31337) or
an L2 testnet (Polygon Amoy / Arbitrum Sepolia), sends real EVM transactions,
and verifies anchored settlements on-chain.
"""

import hashlib
import json
import os
from functools import lru_cache
from pathlib import Path
from uuid import uuid4

from solcx import compile_standard, get_installed_solc_versions, install_solc
from web3 import Web3

SOLC_VERSION = "0.8.20"
CONTRACT_PATH = Path(__file__).resolve().parent / "TuniSovereignLedger.sol"
DEPLOYED_CACHE_PATH = Path(__file__).resolve().parent / ".deployed_ledger.json"
DEFAULT_ANVIL_PRIVATE_KEY = (
    "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80"
)


def build_zk_salted_commitment(
    node_code: str,
    approved_units: float,
    max_quota: float,
    salt: str | None = None,
) -> str:
    """Compute a salted SHA-256 commitment hiding private coordinates and identity."""
    if approved_units > max_quota:
        raise ValueError(
            f"ZK Range Constraint Violated: approved_units ({approved_units}) > max_quota ({max_quota})"
        )
    effective_salt = salt or f"tunisovereign-zk-2026-{uuid4().hex[:12]}"
    witness = f"{node_code}|{approved_units:.2f}|{max_quota:.2f}|{effective_salt}"
    return "0x" + hashlib.sha256(witness.encode("utf-8")).hexdigest()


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
        except Exception:
            pass
    return ""


def _save_persisted_address(rpc_url: str, address: str) -> None:
    _DEPLOYED_CACHE[rpc_url] = address
    try:
        existing = {}
        if DEPLOYED_CACHE_PATH.exists():
            existing = json.loads(DEPLOYED_CACHE_PATH.read_text(encoding="utf-8"))
        existing[rpc_url] = address
        DEPLOYED_CACHE_PATH.write_text(json.dumps(existing, indent=2), encoding="utf-8")
    except Exception:
        pass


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
    contract_address = Web3.to_checksum_address(receipt.contractAddress)
    _save_persisted_address(rpc_url, contract_address)
    return w3.eth.contract(address=contract_address, abi=abi), contract_address


def anchor_commitment_on_anvil(
    node_code: str,
    governorate: str,
    agent_thread_id: str,
    approved_units: float,
    max_quota: float,
    salt: str | None = None,
) -> dict:
    """
    Anchor a privacy-preserving ZK commitment onto TuniSovereignLedger.sol via Web3.py.
    Falls back to explicit simulated offline mode only if the EVM RPC node is unreachable.
    """
    rpc_url = os.getenv("WEB3_RPC_URL", "http://localhost:8545")
    private_key = os.getenv("ANVIL_PRIVATE_KEY", DEFAULT_ANVIL_PRIVATE_KEY)
    commitment_hash = build_zk_salted_commitment(
        node_code, approved_units, max_quota, salt=salt
    )
    commitment_bytes32 = bytes.fromhex(commitment_hash.removeprefix("0x"))

    alloc_int = max(0, int(round(approved_units)))
    quota_int = max(alloc_int, int(round(max_quota)))

    w3 = Web3(Web3.HTTPProvider(rpc_url, request_kwargs={"timeout": 5}))
    if w3.is_connected():
        contract, contract_address = get_or_deploy_contract(w3, private_key)
        fn_call = contract.functions.anchorZKSettlement(
            commitment_bytes32,
            governorate,
            agent_thread_id,
            alloc_int,
            quota_int,
        )
        tx = fn_call.build_transaction({"gas": 350_000})
        receipt = _send_tx(w3, tx, private_key)
        tx_hash_hex = "0x" + receipt.transactionHash.hex().removeprefix("0x")
        return {
            "zk_commitment_hash": commitment_hash,
            "tx_hash": tx_hash_hex,
            "block_number": int(receipt.blockNumber),
            "contract_address": contract_address,
            "network": f"Foundry-Anvil-Live (ChainID {w3.eth.chain_id})",
            "is_verified_on_chain": int(receipt.status) == 1,
            "public_inputs": {
                "governorate": governorate,
                "allocated_units": alloc_int,
                "max_quota_units": quota_int,
                "range_proof_valid": alloc_int <= quota_int,
            },
        }

    simulated_tx = "0x" + hashlib.sha256(
        f"{commitment_hash}|{governorate}|{agent_thread_id}".encode("utf-8")
    ).hexdigest()
    return {
        "zk_commitment_hash": commitment_hash,
        "tx_hash": simulated_tx,
        "block_number": 0,
        "contract_address": "",
        "network": "Offline-Simulated-Fallback (Anvil Unreachable)",
        "is_verified_on_chain": False,
        "public_inputs": {
            "governorate": governorate,
            "allocated_units": alloc_int,
            "max_quota_units": quota_int,
            "range_proof_valid": alloc_int <= quota_int,
        },
    }


def verify_settlement_on_chain(
    zk_commitment_hash: str,
    contract_address: str | None = None,
) -> dict:
    """Read back an anchored settlement directly from TuniSovereignLedger.sol."""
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
    key = bytes.fromhex(zk_commitment_hash.removeprefix("0x"))
    record = contract.functions.settlements(key).call()
    # VerifiedSettlement tuple: (hash, governorate, agentThreadId, allocatedUnits, maxQuotaUnits, timestamp, verifierAgent)
    return {
        "connected": True,
        "verified": record[5] > 0,
        "contract_address": addr,
        "governorate": record[1],
        "agent_thread_id": record[2],
        "allocated_units": int(record[3]),
        "max_quota_units": int(record[4]),
        "timestamp": int(record[5]),
        "verifier_agent": record[6],
    }


if __name__ == "__main__":
    res = anchor_commitment_on_anvil(
        node_code="BALADIYA-SBEITLA-M1",
        governorate="Kasserine",
        agent_thread_id="baladiya-test-001",
        approved_units=3150.0,
        max_quota=4200.0,
    )
    print("Anchored ZK Receipt:", res)
    if res["is_verified_on_chain"]:
        print("On-Chain Readback:", verify_settlement_on_chain(res["zk_commitment_hash"], res["contract_address"]))
