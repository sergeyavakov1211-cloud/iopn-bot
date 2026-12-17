"""OnChainGM OPN task reconstructed from onchaingm.OPN.har.

Flow observed in HAR:
  1. Supabase Edge Function nonce + SIWE verify for onchaingm.com.
  2. OPN testnet onChainGM(address) transaction.
  3. OPN testnet deploy() transaction.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from functools import partial
from typing import Any

from sqlalchemy import select

from core.db import get_session
from core.logger import info, warn
from core.models import TaskRun
from services.onchain_service import send_contract_call, web3_client
from services.wallet_service import sign_message

from .base import RunContext, build_session, get_proxy_url, post_json, with_retries


TASK_NAME = "onchaingm:opn"
ONCHAINGM_BASE = "https://onchaingm.com"
SUPABASE_AUTH_URL = (
    "https://zevzyzupcazraidfuegn.supabase.co/functions/v1/ethereum-auth"
)
SUPABASE_ANON_KEY = (
    "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
    "eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6Inpldnp5enVwY2F6cmFpZGZ1ZWduIiwicm9sZSI6"
    "ImFub24iLCJpYXQiOjE3NTQxMzEwNzEsImV4cCI6MjA2OTcwNzA3MX0."
    "FOoTuTzLq8Wg62fKHiBzRM7cPG3NgR8yrxbsOAvrW6k"
)

# SIWE message from HAR uses Base (8453), even when the selected action is OPN.
SIWE_CHAIN_ID = 8453

OPN_GM_CONTRACT = "0x178f55FaA0845Ae2e6348d53B9Ff3E869916b939"
OPN_DEPLOY_FACTORY = "0xC21dF1Bb620ebe7f5aE0144df50DE28ce0D47ae7"

GM_FEE_WEI = 300_000_000_000_000_000
DEPLOY_FEE_WEI = 200_000_000_000_000_000
MIN_GM_BALANCE_WEI = 350_000_000_000_000_000
MIN_DEPLOY_BALANCE_WEI = 250_000_000_000_000_000

DATA_SUFFIX = "62635f6238337a73676e300b0080218021802180218021802180218021"
ZERO_ADDRESS_ARG = "0" * 64
TIME_UNTIL_NEXT_GM_SELECTOR = "0x6bb6979f"


def _addr_arg(address: str) -> str:
    return address.lower().removeprefix("0x").rjust(64, "0")


def _issued_at() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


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


def _time_until_next_gm(address: str, *, proxy_url: str | None = None) -> int:
    w3 = web3_client(proxy_url)
    data = TIME_UNTIL_NEXT_GM_SELECTOR + _addr_arg(address)
    raw = w3.eth.call({"to": OPN_GM_CONTRACT, "data": data})
    return int.from_bytes(raw, "big")


async def _authenticate(session, ctx: RunContext) -> dict[str, Any]:
    addr = ctx.wallet.address
    headers = {
        "Referer": f"{ONCHAINGM_BASE}/",
        "Origin": ONCHAINGM_BASE,
        "apikey": SUPABASE_ANON_KEY,
        "Authorization": f"Bearer {SUPABASE_ANON_KEY}",
    }

    nonce_resp = await with_retries(
        lambda: post_json(
            session,
            ctx,
            SUPABASE_AUTH_URL,
            {"action": "nonce", "address": addr},
            headers=headers,
        ),
        source="onchaingm", wallet=addr, retries=3,
    )
    nonce = nonce_resp.get("nonce") if isinstance(nonce_resp, dict) else None
    if not nonce:
        raise RuntimeError(f"onchaingm nonce response invalid: {nonce_resp}")

    message = (
        "onchaingm.com wants you to sign in with your Ethereum account:\n"
        f"{addr}\n\n"
        "Sign in to OnChainGM with Ethereum.\n\n"
        f"URI: {ONCHAINGM_BASE}\n"
        "Version: 1\n"
        f"Chain ID: {SIWE_CHAIN_ID}\n"
        f"Nonce: {nonce}\n"
        f"Issued At: {_issued_at()}"
    )
    signature = sign_message(ctx.wallet.id, message)

    verify = await with_retries(
        lambda: post_json(
            session,
            ctx,
            SUPABASE_AUTH_URL,
            {"action": "verify", "message": message, "signature": signature},
            headers=headers,
        ),
        source="onchaingm", wallet=addr, retries=3,
    )
    token = verify.get("token") if isinstance(verify, dict) else None
    if not token:
        raise RuntimeError(f"onchaingm verify response invalid: {verify}")
    info("onchaingm wallet verified", source="onchaingm", wallet=addr)
    return verify


async def _send_onchaingm_step(ctx: RunContext, step: dict[str, Any]) -> dict[str, Any]:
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
            min_balance_wei=int(step["min_balance_wei"]),
            source="onchaingm",
            fallback_gas_range=step["fallback_gas"],
            proxy_url=proxy_url,
        ),
    )
    if result.status != 1:
        err = result.error or f"status={result.status}"
        raise RuntimeError(f"onchaingm {step['name']} failed: {err}")
    return {
        "step": step["name"],
        "contract": step["contract"],
        "tx_hash": result.tx_hash,
        "gas_used": result.gas_used,
        "value_wei": int(step["value_wei"]),
    }


async def run_onchaingm_opn(ctx: RunContext) -> dict:
    """Authenticate onchaingm.com and run the OPN GM + deploy flow."""
    addr = ctx.wallet.address
    if _already_completed(ctx.account.id):
        info("onchaingm:opn already completed locally - skipping",
             source="onchaingm", wallet=addr)
        return {"skipped": True, "reason": "already_completed"}

    async with build_session(ctx, referer=f"{ONCHAINGM_BASE}/") as session:
        auth_state = await _authenticate(session, ctx)

    loop = asyncio.get_event_loop()
    proxy_url = get_proxy_url(ctx)
    try:
        cooldown = await loop.run_in_executor(
            None, partial(_time_until_next_gm, addr, proxy_url=proxy_url),
        )
    except Exception as ex:
        warn(f"could not read OnChainGM cooldown, continuing: {ex}",
             source="onchaingm", wallet=addr)
        cooldown = 0

    txs: list[dict[str, Any]] = []
    if cooldown > 0:
        warn(f"GM cooldown is active ({cooldown}s), skipping GM tx",
             source="onchaingm", wallet=addr)
    else:
        gm_step = {
            "name": "gm",
            "contract": OPN_GM_CONTRACT,
            "calldata": "0x84a3bb6b" + ZERO_ADDRESS_ARG + DATA_SUFFIX,
            "value_wei": GM_FEE_WEI,
            "min_balance_wei": MIN_GM_BALANCE_WEI,
            "fallback_gas": (140_000, 220_000),
        }
        info("onchaingm step 1/2: gm", source="onchaingm", wallet=addr)
        txs.append(await _send_onchaingm_step(ctx, gm_step))
        await asyncio.sleep(2.0)

    deploy_step = {
        "name": "deploy",
        "contract": OPN_DEPLOY_FACTORY,
        "calldata": "0x775c300c" + DATA_SUFFIX,
        "value_wei": DEPLOY_FEE_WEI,
        "min_balance_wei": MIN_DEPLOY_BALANCE_WEI,
        "fallback_gas": (220_000, 360_000),
    }
    info("onchaingm step 2/2: deploy", source="onchaingm", wallet=addr)
    txs.append(await _send_onchaingm_step(ctx, deploy_step))

    last_tx = txs[-1]["tx_hash"] if txs else ""
    return {
        "tx_hash": last_tx,
        "transactions": txs,
        "count": len(txs),
        "gm_skipped": cooldown > 0,
        "auth": bool(auth_state),
        "wallet": addr,
    }


run_onchaingm = run_onchaingm_opn
