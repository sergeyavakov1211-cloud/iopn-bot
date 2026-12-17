"""On-chain interactions with the IOPN reward contract (chain 984).

Builds, signs and sends the claimQuizReward() transaction reconstructed from HAR.
Runs synchronously but is invoked from a thread pool in the runner.
"""
from __future__ import annotations

import random
import time
from dataclasses import dataclass
from typing import Any

from eth_abi import encode as abi_encode
from eth_account import Account
from web3 import HTTPProvider, Web3
from web3.middleware import ExtraDataToPOAMiddleware

from core.config import CHAIN_ID, REWARD_CONTRACT, RPC_URL
from core.logger import debug, error, info
from services.wallet_service import decrypt_pk


# Real selector observed in HAR tx 0x8f58...ddd9.
# The contract function name is unknown (not in 4byte.directory), so we build
# calldata manually: selector + ABI-encoded args.
QUIZ_CLAIM_SELECTOR = bytes.fromhex("32f31876")
QUIZ_CLAIM_ARG_TYPES = [
    "string",   # lessonId
    "uint256",  # score
    "uint256",  # totalQuestions
    "uint256",  # percentage
    "bool",     # passed
    "uint256",  # rewardAmount
    "uint256",  # bonusAmount
    "bytes32",  # nonce
    "uint256",  # expiry
    "bytes",    # signature
]


_w3: Web3 | None = None


def web3_client() -> Web3:
    global _w3
    if _w3 is None:
        w = Web3(HTTPProvider(RPC_URL, request_kwargs={"timeout": 25}))
        # IOPN is Cosmos/BFT based; extra data may exceed 32 bytes
        try:
            w.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)
        except Exception:
            pass
        _w3 = w
    return _w3


@dataclass
class ClaimResult:
    tx_hash: str
    status: int  # 1 = ok, 0 = reverted, -1 = unknown/timeout
    gas_used: int = 0
    error: str = ""


def _to_bytes32(hex_str: str) -> bytes:
    h = hex_str.lower().removeprefix("0x")
    return bytes.fromhex(h.zfill(64))


def _to_bytes(hex_str: str) -> bytes:
    h = hex_str.lower().removeprefix("0x")
    return bytes.fromhex(h)


def claim_quiz_onchain(wallet_id: int, completion_proof: dict) -> ClaimResult:
    """Send claimQuizReward() with proof from /api/quiz/submit response.

    Expected keys in `completion_proof`:
      lessonId, score, totalQuestions, percentage, passed,
      rewardAmount, bonusAmount, nonce, expiry, signature.
    """
    required = ("lessonId", "score", "totalQuestions", "percentage",
                "passed", "rewardAmount", "bonusAmount", "nonce",
                "expiry", "signature")
    missing = [k for k in required if k not in completion_proof]
    if missing:
        return ClaimResult(tx_hash="", status=-1, error=f"missing proof fields: {missing}")

    pk = decrypt_pk(wallet_id)
    acct = Account.from_key(pk)
    w3 = web3_client()

    contract_addr = Web3.to_checksum_address(REWARD_CONTRACT)

    try:
        args = (
            str(completion_proof["lessonId"]),
            int(completion_proof["score"]),
            int(completion_proof["totalQuestions"]),
            int(completion_proof["percentage"]),
            bool(completion_proof["passed"]),
            int(completion_proof["rewardAmount"]),
            int(completion_proof["bonusAmount"]),
            _to_bytes32(completion_proof["nonce"]),
            int(completion_proof["expiry"]),
            _to_bytes(completion_proof["signature"]),
        )
        calldata = QUIZ_CLAIM_SELECTOR + abi_encode(QUIZ_CLAIM_ARG_TYPES, args)
        calldata_hex = "0x" + calldata.hex()

        nonce = w3.eth.get_transaction_count(acct.address)

        # --- Randomised gas so two wallets never send bit-identical txs ---
        base_gas_price = w3.eth.gas_price
        # jitter gas price by +/-10% (clamped to >= 1 wei)
        gas_price = max(1, int(base_gas_price * random.uniform(0.90, 1.10)))

        try:
            gas_est = w3.eth.estimate_gas({
                "from": acct.address, "to": contract_addr,
                "data": calldata_hex, "value": 0,
            })
            # random buffer 10..30% above estimate
            gas_limit = int(gas_est * random.uniform(1.10, 1.30))
        except Exception as ex:
            debug(f"gas estimation failed, using fallback ~500000: {ex}", source="onchain")
            gas_limit = random.randint(480_000, 560_000)

        tx = {
            "from": acct.address,
            "to": contract_addr,
            "data": calldata_hex,
            "nonce": nonce,
            "chainId": CHAIN_ID,
            "gas": gas_limit,
            "gasPrice": gas_price,
            "value": 0,
        }
    except Exception as ex:
        return ClaimResult(tx_hash="", status=-1, error=f"build tx: {ex}")

    try:
        signed = acct.sign_transaction(tx)
        tx_hash = w3.eth.send_raw_transaction(signed.raw_transaction).hex()
        if not tx_hash.startswith("0x"):
            tx_hash = "0x" + tx_hash
    except Exception as ex:
        return ClaimResult(tx_hash="", status=-1, error=f"send: {ex}")

    info(f"claim tx sent: {tx_hash}", source="onchain")

    # wait for receipt (up to 60s)
    deadline = time.time() + 60
    while time.time() < deadline:
        try:
            rec = w3.eth.get_transaction_receipt(tx_hash)
            if rec is not None:
                return ClaimResult(
                    tx_hash=tx_hash,
                    status=int(rec.get("status", 0)),
                    gas_used=int(rec.get("gasUsed", 0)),
                )
        except Exception:
            pass
        time.sleep(2.5)
    return ClaimResult(tx_hash=tx_hash, status=-1, error="receipt timeout")
