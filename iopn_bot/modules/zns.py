"""ZNS OPN task reconstructed from zns.bio HAR.

Flow observed in ``zns.bioOPN.har``:
  1. NextAuth credentials sign-in on zns.bio using a personal_sign message.
  2. Five OPN testnet contract calls from the connected wallet.
"""
from __future__ import annotations

import asyncio
import secrets
import time
from functools import partial
from typing import Any

from sqlalchemy import select

from core.db import get_session
from core.logger import info, warn
from core.models import TaskRun
from services.onchain_service import send_contract_call
from services.wallet_service import sign_message

from .base import (
    RunContext, build_session, get_json, get_proxy_url, human_delay, post_form,
    with_retries,
)


TASK_NAME = "zns:opn"
ZNS_BASE = "https://zns.bio"
ZNS_REFERER = f"{ZNS_BASE}/gm-deploy?tab=7in1&network=testnet"

# The ZNS auth message in the HAR uses 4441 even though the on-chain txs are
# sent to OPN testnet chainId 984. Keep the signed message byte-for-byte
# compatible with the site flow.
ZNS_AUTH_CHAIN_ID = 4441

OPN_SMALL_FEE_WEI = 100_000_000_000_000       # 0.0001 OPN
OPN_MINT_FEE_WEI = 1_000_000_000_000_000      # 0.001 OPN
MIN_ZNS_BALANCE_WEI = 10_000_000_000_000_000  # 0.01 OPN

ZNS_REFERRER = "0x05BB279648e4E4CBCdECf2D4D6eC310999D444e7"


def _addr_arg(address: str) -> str:
    return address.lower().removeprefix("0x").rjust(64, "0")


def _selector_with_address(selector: str, address: str) -> str:
    return selector + _addr_arg(address)


_BADGE_CALL_WORDS = [
    "0000000000000000000000000000000000000000000000000000000000000020",
    "0000000000000000000000000000000000000000000000000000000000000100",
    "0000000000000000000000000000000000000000000000000000000000000140",
    "0000000000000000000000000000000000000000000000000000000000000180",
    "00000000000000000000000000000000000000000000000000000000000001c0",
    "0000000000000000000000000000000000000000000000000000000000002710",
    "0000000000000000000000000000000000000000000000000000000000000000",
    "0000000000000000000000000000000000000000000000000000000000000000",
    "0000000000000000000000000000000000000000000000000000000000000220",
    "0000000000000000000000000000000000000000000000000000000000000009",
    "5a4e532042616467650000000000000000000000000000000000000000000000",
    "0000000000000000000000000000000000000000000000000000000000000004",
    "5a4e534200000000000000000000000000000000000000000000000000000000",
    "000000000000000000000000000000000000000000000000000000000000001c",
    "5a4e5320436f6e6e65637420426164676520436f6c6c656374696f6e00000000",
    "0000000000000000000000000000000000000000000000000000000000000035",
    "697066733a2f2f516d524d664c7633426f474274543642464a335137716f7750",
    "57715662676e54664a525164615870704c536d6e4a0000000000000000000000",
    "0000000000000000000000000000000000000000000000000000000000000001",
    "0000000000000000000000000000000000000000000000000000000000000020",
    "00000000000000000000000000000000000000000000000000000000000000a0",
    "0000000000000000000000000000000000000000000000000000000000000000",
    "0000000000000000000000000000000000000000000000000000000000000000",
    "000000000000000000000000000000000000000000000000000000006be40d94",
    "0000000000000000000000000000000000000000000000000000000000000000",
    "0000000000000000000000000000000000000000000000000000000000000006",
    "5075626c69630000000000000000000000000000000000000000000000000000",
]


def _badge_collection_calldata() -> str:
    words = list(_BADGE_CALL_WORDS)
    # HAR captured this field as "now + 365 days"; refresh it at runtime so
    # the badge collection call does not expire with the sample capture.
    words[23] = f"{int(time.time()) + 365 * 24 * 60 * 60:064x}"
    return "0x3bb39bdb" + "".join(words)


def _zns_steps() -> list[dict[str, Any]]:
    return [
        {
            "name": "connect-a",
            "contract": "0x780Ae565a4104b3099dAb72d9610656b94F1389F",
            "calldata": _selector_with_address("0xd371cd50", ZNS_REFERRER),
            "value_wei": OPN_SMALL_FEE_WEI,
            "fallback_gas": (90_000, 140_000),
        },
        {
            "name": "connect-b",
            "contract": "0x780Ae565a4104b3099dAb72d9610656b94F1389F",
            "calldata": _selector_with_address("0x86770afc", ZNS_REFERRER),
            "value_wei": OPN_SMALL_FEE_WEI,
            "fallback_gas": (90_000, 140_000),
        },
        {
            "name": "mint-opn",
            "contract": "0xFdd4FAB233d9aaA78Be2f799DED2DE449d3e7333",
            "calldata": "0x1249c58b",
            "value_wei": OPN_MINT_FEE_WEI,
            "fallback_gas": (130_000, 190_000),
        },
        {
            "name": "profile",
            "contract": "0x5f2a4e81536A29814ef96602Bb5D3875C931AdF0",
            "calldata": _selector_with_address("0x4c96a389", ZNS_REFERRER),
            "value_wei": OPN_SMALL_FEE_WEI,
            "fallback_gas": (230_000, 330_000),
        },
        {
            "name": "badge-collection",
            "contract": "0xf518778A68c0646B8D52cCfE6440eC3B0fADdB1b",
            "calldata": _badge_collection_calldata(),
            "value_wei": OPN_SMALL_FEE_WEI,
            "fallback_gas": (850_000, 1_250_000),
        },
    ]


def _already_completed(account_id: int) -> bool:
    with get_session() as s:
        row = s.execute(
            select(TaskRun)
            .where(
                TaskRun.account_id == account_id,
                TaskRun.task_name == TASK_NAME,
                TaskRun.status == "ok",
            )
            .order_by(TaskRun.executed_at.desc())
            .limit(1)
        ).scalar_one_or_none()
    return row is not None


async def _zns_auth(session, ctx: RunContext) -> dict:
    addr = ctx.wallet.address
    headers = {"Referer": ZNS_REFERER}

    try:
        await with_retries(
            lambda: get_json(session, ctx, f"{ZNS_BASE}/api/auth/providers",
                             headers=headers),
            source="zns", wallet=addr, retries=2,
        )
    except Exception as ex:
        warn(f"zns providers probe failed, continuing: {ex}",
             source="zns", wallet=addr)

    csrf = await with_retries(
        lambda: get_json(session, ctx, f"{ZNS_BASE}/api/auth/csrf",
                         headers=headers),
        source="zns", wallet=addr, retries=3,
    )
    csrf_token = csrf.get("csrfToken") if isinstance(csrf, dict) else None
    if not csrf_token:
        raise RuntimeError(f"zns csrf response invalid: {csrf}")

    nonce = secrets.token_hex(32)
    message = (
        "Sign in to zns.bio\n\n"
        f"Wallet: {addr}\n"
        f"Chain ID: {ZNS_AUTH_CHAIN_ID}\n"
        f"Nonce: {nonce}\n\n"
        "This signature will be used to authenticate you on our platform."
    )
    signature = sign_message(ctx.wallet.id, message)

    callback = await with_retries(
        lambda: post_form(
            session,
            ctx,
            f"{ZNS_BASE}/api/auth/callback/credentials",
            {
                "message": message,
                "signature": signature,
                "address": addr,
                "redirect": "false",
                "csrfToken": csrf_token,
                "callbackUrl": ZNS_REFERER,
                "json": "true",
            },
            headers=headers,
        ),
        source="zns", wallet=addr, retries=3,
    )
    if isinstance(callback, dict) and callback.get("error"):
        raise RuntimeError(f"zns auth failed: {callback.get('error')}")

    session_info = await with_retries(
        lambda: get_json(session, ctx, f"{ZNS_BASE}/api/auth/session",
                         headers=headers),
        source="zns", wallet=addr, retries=3,
    )
    if not isinstance(session_info, dict) or not session_info:
        warn(f"zns session response is empty: {session_info}",
             source="zns", wallet=addr)
    else:
        info("zns wallet connected", source="zns", wallet=addr)
    return {"callback": callback, "session": session_info}


async def _probe_gm_state(session, ctx: RunContext, label: str) -> None:
    try:
        await with_retries(
            lambda: get_json(
                session,
                ctx,
                f"{ZNS_BASE}/api/gm/all-in-one?wallet={ctx.wallet.address}",
                headers={"Referer": ZNS_REFERER},
            ),
            source="zns", wallet=ctx.wallet.address, retries=2,
        )
        info(f"zns gm state probe OK ({label})",
             source="zns", wallet=ctx.wallet.address)
    except Exception as ex:
        warn(f"zns gm state probe failed ({label}), continuing: {ex}",
             source="zns", wallet=ctx.wallet.address)


async def _send_step(ctx: RunContext, step: dict[str, Any]) -> dict[str, Any]:
    loop = asyncio.get_event_loop()
    proxy_url = get_proxy_url(ctx)
    result = await loop.run_in_executor(
        None,
        partial(
            send_contract_call,
            ctx.wallet.id,
            step["contract"],
            step["calldata"],
            value_wei=int(step["value_wei"]),
            min_balance_wei=MIN_ZNS_BALANCE_WEI,
            source="zns",
            fallback_gas_range=step["fallback_gas"],
            proxy_url=proxy_url,
        ),
    )
    if result.status != 1:
        err = result.error or f"status={result.status}"
        raise RuntimeError(f"zns {step['name']} failed: {err}")
    return {
        "step": step["name"],
        "contract": step["contract"],
        "tx_hash": result.tx_hash,
        "gas_used": result.gas_used,
        "value_wei": int(step["value_wei"]),
    }


async def run_zns_opn(ctx: RunContext) -> dict:
    """Connect wallet to zns.bio and execute the OPN ZNS contract sequence."""
    addr = ctx.wallet.address
    if _already_completed(ctx.account.id):
        info("zns:opn already completed locally - skipping",
             source="zns", wallet=addr)
        return {"skipped": True, "reason": "already_completed"}

    async with build_session(ctx, referer=ZNS_REFERER) as session:
        await _probe_gm_state(session, ctx, "before")
        auth_state = await _zns_auth(session, ctx)

        txs: list[dict[str, Any]] = []
        for idx, step in enumerate(_zns_steps(), start=1):
            info(f"zns step {idx}/5: {step['name']}",
                 source="zns", wallet=addr)
            txs.append(await _send_step(ctx, step))
            if idx < 5:
                await human_delay(2, 6)

        await _probe_gm_state(session, ctx, "after")

    last_tx = txs[-1]["tx_hash"] if txs else ""
    return {
        "tx_hash": last_tx,
        "transactions": txs,
        "count": len(txs),
        "auth": bool(auth_state),
        "wallet": addr,
    }


run_zns = run_zns_opn
