"""On-chain interactions with the IOPN reward contract (chain 984).

Builds, signs and sends the claimQuizReward() transaction reconstructed from HAR.
Runs synchronously but is invoked from a thread pool in the runner.
"""
from __future__ import annotations

import random
import time
from dataclasses import dataclass
from typing import Any

import requests
from eth_abi import encode as abi_encode
from eth_account import Account
from web3 import HTTPProvider, Web3
from web3.middleware import ExtraDataToPOAMiddleware

from core.config import CHAIN_ID, REWARD_CONTRACT, RPC_URL, settings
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

# Real selector observed in claim.iopn.tech.har tx
# 0xb70bb34a8fa0d619956abc727ed03f603d76472519f8bce5fdce6b15901f3c93.
# Calldata decodes as:
#   0x7b850328 + abi.encode(
#       string achievementId,
#       uint256 rewardAmount,
#       bytes32 nonce,
#       uint256 expiry,
#       bytes signature,
#   )
ACHIEVEMENT_CLAIM_SELECTOR = bytes.fromhex("7b850328")
ACHIEVEMENT_CLAIM_ARG_TYPES = [
    "string",   # achievementId
    "uint256",  # rewardAmount
    "bytes32",  # nonce
    "uint256",  # expiry
    "bytes",    # signature
]


_w3_cache: dict[str, Web3] = {}


def _rpc_cache_key(proxy_url: str | None) -> str:
    return proxy_url or "__direct__"


def _build_requests_session(proxy_url: str | None) -> requests.Session:
    sess = requests.Session()
    sess.trust_env = False
    if proxy_url:
        sess.proxies = {"http": proxy_url, "https": proxy_url}
    return sess


def web3_client(proxy_url: str | None = None) -> Web3:
    """Return a Web3 instance, optionally routing JSON-RPC through a wallet proxy.

    When ``proxy_rpc_enabled`` is on (default) and ``proxy_url`` is supplied,
    on-chain reads/sends appear from the same residential IP as HTTP traffic.
    """
    use_proxy = bool(
        proxy_url and getattr(settings, "proxy_rpc_enabled", True)
    )
    key = _rpc_cache_key(proxy_url if use_proxy else None)
    if key not in _w3_cache:
        sess = _build_requests_session(proxy_url if use_proxy else None)
        w = Web3(HTTPProvider(RPC_URL, session=sess, request_kwargs={"timeout": 25}))
        try:
            w.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)
        except Exception:
            pass
        _w3_cache[key] = w
    return _w3_cache[key]


@dataclass
class ClaimResult:
    tx_hash: str
    # status values:
    #   1  -> tx mined successfully
    #   0  -> tx mined but reverted
    #  -1  -> couldn't even send (no tx_hash / build error / RPC refusal)
    #  -2  -> tx WAS sent (tx_hash set) but we didn't see a receipt locally
    #         before the deadline. Callers should treat this as "maybe OK,
    #         ask the backend" rather than hard-fail.
    status: int
    gas_used: int = 0
    error: str = ""


def _to_bytes32(hex_str: str) -> bytes:
    h = hex_str.lower().removeprefix("0x")
    return bytes.fromhex(h.zfill(64))


def _to_bytes(hex_str: str) -> bytes:
    h = hex_str.lower().removeprefix("0x")
    return bytes.fromhex(h)


def _send_claim_calldata(
    acct: Any,
    w3: Web3,
    contract_addr: str,
    calldata_hex: str,
    *,
    value_wei: int = 0,
    source: str = "onchain",
    fallback_gas_range: tuple[int, int] = (480_000, 560_000),
) -> ClaimResult:
    """Sign/send one reward claim tx and wait for the receipt.

    Shared by quiz and achievement claims. It includes the gas-bump retry that
    fixes IOPN's intermittent "max fee per gas less than block base fee" RPC
    rejection under parallel claim load.
    """
    try:
        latest_block = w3.eth.get_block("latest")
        base_fee = int(latest_block.get("baseFeePerGas") or 0)
    except Exception:
        base_fee = 0
    try:
        suggested = int(w3.eth.gas_price)
    except Exception:
        suggested = 0

    try:
        try:
            gas_est = w3.eth.estimate_gas({
                "from": acct.address, "to": contract_addr,
                "data": calldata_hex, "value": value_wei,
            })
            gas_limit = int(gas_est * random.uniform(1.10, 1.30))
        except Exception as ex:
            lo, hi = fallback_gas_range
            debug(
                f"gas estimation failed, using fallback {lo}..{hi}: {ex}",
                source=source,
            )
            gas_limit = random.randint(lo, hi)
    except Exception as ex:
        return ClaimResult(tx_hash="", status=-1, error=f"build tx: {ex}")

    def _price_floor(bump: float) -> int:
        floor = max(base_fee, suggested)
        if floor <= 0:
            floor = 1_000_000_000  # 1 gwei fallback
        return max(1, int(floor * (bump + random.uniform(0.0, 0.05))))

    bump_ladder = (1.15, 1.50, 2.00)
    last_err = ""
    tx_hash = ""
    for bump in bump_ladder:
        try:
            gas_price = _price_floor(bump)
            tx = {
                "from": acct.address,
                "to": contract_addr,
                "data": calldata_hex,
                "nonce": w3.eth.get_transaction_count(acct.address),
                "chainId": CHAIN_ID,
                "gas": gas_limit,
                "gasPrice": gas_price,
                "value": value_wei,
            }
            signed = acct.sign_transaction(tx)
            raw_hash = w3.eth.send_raw_transaction(signed.raw_transaction).hex()
            tx_hash = raw_hash if raw_hash.startswith("0x") else "0x" + raw_hash
            break
        except Exception as ex:
            last_err = str(ex)
            low = last_err.lower()
            if ("max fee per gas less than block base fee" in low
                    or "transaction underpriced" in low
                    or "max priority fee per gas higher than max fee" in low):
                debug(
                    f"gas bump retry @x{bump:.2f}: {last_err[:200]}",
                    source=source,
                )
                try:
                    latest_block = w3.eth.get_block("latest")
                    base_fee = int(latest_block.get("baseFeePerGas") or base_fee)
                    suggested = int(w3.eth.gas_price) or suggested
                except Exception:
                    pass
                continue
            return ClaimResult(tx_hash="", status=-1, error=f"send: {last_err}")

    if not tx_hash:
        return ClaimResult(
            tx_hash="", status=-1,
            error=f"send: exhausted gas-bump retries; last={last_err[:300]}",
        )

    info(f"tx sent: {tx_hash}", source=source)

    wait_sec = max(30, int(getattr(settings, "onchain_receipt_timeout_sec", 420) or 420))
    deadline = time.time() + wait_sec
    poll_interval = 2.5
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
        time.sleep(poll_interval)
        poll_interval = min(6.0, poll_interval * 1.05)
    return ClaimResult(tx_hash=tx_hash, status=-2, error="receipt timeout")


def send_contract_call(
    wallet_id: int,
    contract_addr: str,
    calldata_hex: str,
    *,
    value_wei: int = 0,
    min_balance_wei: int = 0,
    source: str = "onchain",
    fallback_gas_range: tuple[int, int] = (480_000, 560_000),
    proxy_url: str | None = None,
) -> ClaimResult:
    """Send an arbitrary contract call from one managed wallet."""
    pk = decrypt_pk(wallet_id)
    acct = Account.from_key(pk)
    w3 = web3_client(proxy_url)
    contract = Web3.to_checksum_address(contract_addr)

    if min_balance_wei > 0:
        try:
            bal_wei = w3.eth.get_balance(acct.address)
        except Exception as ex:
            return ClaimResult(tx_hash="", status=-1, error=f"balance check: {ex}")
        if bal_wei < min_balance_wei:
            return ClaimResult(
                tx_hash="", status=-1,
                error=(
                    f"insufficient gas/value balance: {bal_wei} wei "
                    f"(< {min_balance_wei}). Run the `faucet` task first."
                ),
            )

    return _send_claim_calldata(
        acct,
        w3,
        contract,
        calldata_hex,
        value_wei=value_wei,
        source=source,
        fallback_gas_range=fallback_gas_range,
    )


def claim_quiz_onchain(
    wallet_id: int,
    completion_proof: dict,
    *,
    proxy_url: str | None = None,
) -> ClaimResult:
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
    w3 = web3_client(proxy_url)

    contract_addr = Web3.to_checksum_address(REWARD_CONTRACT)

    # --- Pre-check native balance so we don't fire a doomed tx. RPC error
    # "failed to check sender balance" is the node's way of saying "you
    # don't have enough OPN for gas". Catching it here gives a cleaner log
    # and lets the runner mark the task as 'needs_faucet' rather than 'fail'.
    try:
        bal_wei = w3.eth.get_balance(acct.address)
    except Exception as ex:
        return ClaimResult(tx_hash="", status=-1, error=f"balance check: {ex}")
    # 0.002 OPN is enough for a ~500k gas tx at typical testnet gas price.
    MIN_GAS_WEI = 2 * 10**15
    if bal_wei < MIN_GAS_WEI:
        return ClaimResult(
            tx_hash="", status=-1,
            error=(f"insufficient gas balance: {bal_wei} wei "
                   f"(< {MIN_GAS_WEI}). Run the `faucet` task first."),
        )

    # Fetch current chain base fee once — we keep it around so the retry
    # loop below can bump the gas price relative to it if the first send
    # fails with "max fee per gas less than block base fee". IOPN testnet
    # raises the base fee quickly under load (many wallets claiming at the
    # same time), which is exactly when claims happen.
    try:
        latest_block = w3.eth.get_block("latest")
        base_fee = int(latest_block.get("baseFeePerGas") or 0)
    except Exception:
        base_fee = 0
    try:
        suggested = int(w3.eth.gas_price)
    except Exception:
        suggested = 0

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
    except Exception as ex:
        return ClaimResult(tx_hash="", status=-1, error=f"build tx: {ex}")

    def _price_floor(bump: float) -> int:
        """Compute a gas price strictly above the current base fee.

        `bump` is the multiplicative safety factor (e.g. 1.25 = 25% above the
        higher of baseFee and the node's suggested gas price). A small random
        jitter is added so two parallel claims never produce bit-identical
        txs.
        """
        floor = max(base_fee, suggested)
        if floor <= 0:
            floor = 1_000_000_000  # 1 gwei fallback
        return max(1, int(floor * (bump + random.uniform(0.0, 0.05))))

    # First attempt: +15..20% above base fee. Retry ladder bumps it to +50%,
    # then +100% (= 2x). Each bump also refreshes the nonce in case a racing
    # tx landed in the meantime.
    bump_ladder = (1.15, 1.50, 2.00)
    last_err = ""
    tx_hash = ""
    for bump in bump_ladder:
        try:
            gas_price = _price_floor(bump)
            tx = {
                "from": acct.address,
                "to": contract_addr,
                "data": calldata_hex,
                "nonce": w3.eth.get_transaction_count(acct.address),
                "chainId": CHAIN_ID,
                "gas": gas_limit,
                "gasPrice": gas_price,
                "value": 0,
            }
            signed = acct.sign_transaction(tx)
            raw_hash = w3.eth.send_raw_transaction(signed.raw_transaction).hex()
            tx_hash = raw_hash if raw_hash.startswith("0x") else "0x" + raw_hash
            break
        except Exception as ex:
            last_err = str(ex)
            low = last_err.lower()
            # Known-retriable: the RPC rejected the tx because our gas price
            # fell below the current base fee (node raised it between our
            # `gas_price` snapshot and the send). Bump and try again.
            if ("max fee per gas less than block base fee" in low
                    or "transaction underpriced" in low
                    or "max priority fee per gas higher than max fee" in low):
                debug(
                    f"gas bump retry @x{bump:.2f}: {last_err[:200]}",
                    source="onchain",
                )
                # Also refresh the chain snapshot in case base_fee moved.
                try:
                    latest_block = w3.eth.get_block("latest")
                    base_fee = int(latest_block.get("baseFeePerGas") or base_fee)
                    suggested = int(w3.eth.gas_price) or suggested
                except Exception:
                    pass
                continue
            # Anything else is non-retriable at this layer.
            return ClaimResult(tx_hash="", status=-1, error=f"send: {last_err}")

    if not tx_hash:
        return ClaimResult(
            tx_hash="", status=-1,
            error=f"send: exhausted gas-bump retries; last={last_err[:300]}",
        )

    info(f"claim tx sent: {tx_hash}", source="onchain")

    # Wait for receipt. IOPN testnet occasionally takes 3-5 min to include a
    # tx when the node is busy; 180s was too aggressive and produced false
    # "receipt timeout" errors while the tx actually landed. The real
    # safety-net is the backend's confirm-claim indexer — if we time out
    # here, the caller retries via that path instead of hard-failing.
    wait_sec = max(30, int(getattr(settings, "onchain_receipt_timeout_sec", 420) or 420))
    deadline = time.time() + wait_sec
    poll_interval = 2.5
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
        time.sleep(poll_interval)
        # gentle backoff so we don't hammer the RPC on a slow block
        poll_interval = min(6.0, poll_interval * 1.05)
    # Use status=-2 so callers can distinguish "tx is live, we just didn't
    # see the receipt" from "tx never left our node". The former is almost
    # always recoverable via the backend confirm-claim endpoint.
    return ClaimResult(tx_hash=tx_hash, status=-2, error="receipt timeout")


def claim_achievement_onchain(
    wallet_id: int,
    claim_proof: dict,
    *,
    proxy_url: str | None = None,
) -> ClaimResult:
    """Send achievement reward claim with proof from /api/achievements/{id}/claim.

    Expected HAR flow:
      POST /api/achievements/4/claim ->
        {
          "claimProof": {
            "achievementId": "first_quiz",
            "rewardAmount": "...",
            "nonce": "0x...",
            "expiry": 1777282126,
            "signature": "0x..."
          }
        }

    Contract calldata observed in HAR uses selector 0x7b850328 and ABI args:
      (string achievementId, uint256 rewardAmount, bytes32 nonce,
       uint256 expiry, bytes signature)
    """
    required = ("achievementId", "rewardAmount", "nonce", "expiry", "signature")
    missing = [k for k in required if k not in claim_proof]
    if missing:
        return ClaimResult(tx_hash="", status=-1, error=f"missing proof fields: {missing}")

    pk = decrypt_pk(wallet_id)
    acct = Account.from_key(pk)
    w3 = web3_client(proxy_url)
    contract_addr = Web3.to_checksum_address(REWARD_CONTRACT)

    try:
        bal_wei = w3.eth.get_balance(acct.address)
    except Exception as ex:
        return ClaimResult(tx_hash="", status=-1, error=f"balance check: {ex}")
    MIN_GAS_WEI = 2 * 10**15
    if bal_wei < MIN_GAS_WEI:
        return ClaimResult(
            tx_hash="", status=-1,
            error=(f"insufficient gas balance: {bal_wei} wei "
                   f"(< {MIN_GAS_WEI}). Run the `faucet` task first."),
        )

    try:
        args = (
            str(claim_proof["achievementId"]),
            int(claim_proof["rewardAmount"]),
            _to_bytes32(claim_proof["nonce"]),
            int(claim_proof["expiry"]),
            _to_bytes(claim_proof["signature"]),
        )
        calldata = ACHIEVEMENT_CLAIM_SELECTOR + abi_encode(
            ACHIEVEMENT_CLAIM_ARG_TYPES, args
        )
        calldata_hex = "0x" + calldata.hex()
    except Exception as ex:
        return ClaimResult(tx_hash="", status=-1, error=f"build tx: {ex}")

    return _send_claim_calldata(acct, w3, contract_addr, calldata_hex)
