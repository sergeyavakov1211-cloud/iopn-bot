"""OPNswap (swap.iopn.tech) on-chain swaps with anti-sybil randomisation.

Router is a Pancake/Uniswap V2 fork customised for native OPN:
  * swapExactOPNForTokens   — native OPN -> ERC20
  * swapExactTokensForOPN   — ERC20 -> native OPN
  * swapExactTokensForTokens — ERC20 -> ERC20 (via wOPN path)

Primary liquid testnet pair discovered on-chain: wOPN / tBNB.
"""
from __future__ import annotations

import random
import time
from dataclasses import dataclass
from typing import Literal

from eth_abi import encode
from eth_account import Account
from web3 import Web3

from core.config import settings
from core.logger import debug, info, warn
from services.onchain_service import ClaimResult, send_contract_call, web3_client
from services.wallet_service import decrypt_pk

SWAP_BASE = "https://swap.iopn.tech/"

ROUTER = Web3.to_checksum_address("0xB489bce5c9c9364da2D1D1Bc5CE4274F63141885")
WOPN = Web3.to_checksum_address("0xBc022C9dEb5AF250A526321d16Ef52E39b4DBD84")
TBNB = Web3.to_checksum_address("0x92cF36713a5622351c9489D5556B90B321873607")

SEL_GET_AMOUNTS_OUT = "d06ca61f"
SEL_APPROVE = "095ea7b3"
SEL_BALANCE_OF = "70a08231"
SEL_ALLOWANCE = "dd62ed3e"
SEL_SWAP_OPN_FOR_TOKENS = "a24fefef"
SEL_SWAP_TOKENS_FOR_OPN = "e0f44df2"

MIN_OPN_SWAP_WEI = 5 * 10**15          # 0.005 OPN
MIN_TBNB_SWAP_WEI = 10**14             # dust on 18-dec token
MIN_GAS_RESERVE_WEI = 3 * 10**15       # keep gas headroom


@dataclass
class SwapPlan:
    direction: Literal["opn_to_tbnb", "tbnb_to_opn"]
    amount_in: int
    amount_out_min: int
    path: list[str]
    value_wei: int
    calldata_hex: str
    label: str


def _call(w3: Web3, to: str, sel: str, types: list, args: list, outtypes: list):
    data = "0x" + sel + encode(types, args).hex()
    raw = w3.eth.call({"to": Web3.to_checksum_address(to), "data": data})
    from eth_abi import decode
    return decode(outtypes, raw)


def _erc20_balance(w3: Web3, token: str, owner: str) -> int:
    return int(_call(w3, token, SEL_BALANCE_OF, ["address"], [owner], ["uint256"])[0])


def _allowance(w3: Web3, token: str, owner: str, spender: str) -> int:
    return int(_call(w3, token, SEL_ALLOWANCE, ["address", "address"], [owner, spender], ["uint256"])[0])


def _amounts_out(w3: Web3, amount_in: int, path: list[str]) -> list[int]:
    path_cs = [Web3.to_checksum_address(p) for p in path]
    return list(_call(
        w3, ROUTER, SEL_GET_AMOUNTS_OUT,
        ["uint256", "address[]"], [amount_in, path_cs], ["uint256[]"],
    )[0])


def _slippage_bps() -> int:
    lo = max(10, int(getattr(settings, "swap_slippage_min_bps", 50) or 50))
    hi = max(lo, int(getattr(settings, "swap_slippage_max_bps", 300) or 300))
    return random.randint(lo, hi)


def _swap_fraction() -> float:
    lo = max(1, int(getattr(settings, "swap_percent_min", 5) or 5))
    hi = max(lo, int(getattr(settings, "swap_percent_max", 25) or 25))
    return random.uniform(lo, hi) / 100.0


def _deadline() -> int:
    mins = random.randint(12, 25)
    return int(time.time()) + mins * 60


def _min_out(expected: int, bps: int) -> int:
    return max(1, expected * (10_000 - bps) // 10_000)


def build_swap_plan(w3: Web3, address: str) -> SwapPlan | None:
    """Pick a randomised swap direction and size for this wallet."""
    opn_bal = int(w3.eth.get_balance(address))
    tbnb_bal = _erc20_balance(w3, TBNB, address)

    spendable_opn = max(0, opn_bal - MIN_GAS_RESERVE_WEI)
    frac = _swap_fraction()
    bps = _slippage_bps()
    to = Web3.to_checksum_address(address)
    dl = _deadline()

    can_opn = spendable_opn >= MIN_OPN_SWAP_WEI
    can_tbnb = tbnb_bal >= MIN_TBNB_SWAP_WEI

    if not can_opn and not can_tbnb:
        return None

    if can_opn and can_tbnb:
        direction: Literal["opn_to_tbnb", "tbnb_to_opn"] = random.choice(
            ["opn_to_tbnb", "tbnb_to_opn"],
        )
    elif can_opn:
        direction = "opn_to_tbnb"
    else:
        direction = "tbnb_to_opn"

    if direction == "opn_to_tbnb":
        amount_in = max(MIN_OPN_SWAP_WEI, int(spendable_opn * frac))
        path = [WOPN, TBNB]
        expected = _amounts_out(w3, amount_in, path)[-1]
        amount_out_min = _min_out(int(expected), bps)
        calldata = "0x" + SEL_SWAP_OPN_FOR_TOKENS + encode(
            ["uint256", "address[]", "address", "uint256"],
            [amount_out_min, path, to, dl],
        ).hex()
        return SwapPlan(
            direction=direction,
            amount_in=amount_in,
            amount_out_min=amount_out_min,
            path=path,
            value_wei=amount_in,
            calldata_hex=calldata,
            label=f"OPN->{amount_out_min} tBNB (slip {bps/100:.1f}%)",
        )

    amount_in = max(MIN_TBNB_SWAP_WEI, int(tbnb_bal * frac))
    path = [TBNB, WOPN]
    expected = _amounts_out(w3, amount_in, path)[-1]
    amount_out_min = _min_out(int(expected), bps)
    calldata = "0x" + SEL_SWAP_TOKENS_FOR_OPN + encode(
        ["uint256", "uint256", "address[]", "address", "uint256"],
        [amount_in, amount_out_min, path, to, dl],
    ).hex()
    return SwapPlan(
        direction=direction,
        amount_in=amount_in,
        amount_out_min=amount_out_min,
        path=path,
        value_wei=0,
        calldata_hex=calldata,
        label=f"tBNB->{amount_out_min} OPN (slip {bps/100:.1f}%)",
    )


def _ensure_approve(
    wallet_id: int,
    token: str,
    amount: int,
    *,
    proxy_url: str | None,
) -> ClaimResult | None:
    pk = decrypt_pk(wallet_id)
    acct = Account.from_key(pk)
    w3 = web3_client(proxy_url)
    if _allowance(w3, token, acct.address, ROUTER) >= amount:
        return None
    calldata = "0x" + SEL_APPROVE + encode(
        ["address", "uint256"], [ROUTER, amount],
    ).hex()
    info(f"swap: approving router for {amount} wei token", source="swap")
    return send_contract_call(
        wallet_id, token, calldata,
        value_wei=0, min_balance_wei=MIN_GAS_RESERVE_WEI,
        source="swap", fallback_gas_range=(60_000, 120_000),
        proxy_url=proxy_url,
    )


def execute_swap(wallet_id: int, *, proxy_url: str | None = None) -> dict:
    """Build and send one anti-sybil randomised swap for a wallet."""
    skip = max(0, min(100, int(getattr(settings, "swap_skip_percent", 15) or 15)))
    if skip > 0 and random.random() * 100 < skip:
        return {"skipped": True, "reason": "swap_skip_percent"}

    pk = decrypt_pk(wallet_id)
    acct = Account.from_key(pk)
    w3 = web3_client(proxy_url)

    plan = build_swap_plan(w3, acct.address)
    if not plan:
        return {"skipped": True, "reason": "insufficient_balance_for_swap"}

    debug(f"swap plan: {plan.label} amount_in={plan.amount_in}", source="swap")

    if plan.direction == "tbnb_to_opn":
        appr = _ensure_approve(wallet_id, TBNB, plan.amount_in, proxy_url=proxy_url)
        if appr and appr.status not in (1, -2):
            return {"skipped": True, "reason": f"approve_failed: {appr.error}"}

    result = send_contract_call(
        wallet_id,
        ROUTER,
        plan.calldata_hex,
        value_wei=plan.value_wei,
        min_balance_wei=MIN_GAS_RESERVE_WEI if plan.value_wei == 0 else plan.value_wei + MIN_GAS_RESERVE_WEI,
        source="swap",
        fallback_gas_range=(180_000, 320_000),
        proxy_url=proxy_url,
    )

    if result.status not in (1, -2):
        warn(f"swap failed: {result.error}", source="swap")
        return {"skipped": True, "reason": result.error or f"status={result.status}"}

    info(
        f"swap ok {plan.label} tx={result.tx_hash}",
        source="swap",
    )
    return {
        "tx_hash": result.tx_hash,
        "direction": plan.direction,
        "amount_in": str(plan.amount_in),
        "amount_out_min": str(plan.amount_out_min),
        "gas_used": result.gas_used,
        "label": plan.label,
    }
