"""SIWE-style authentication for learn.iopn.tech.

Flow (observed in HAR):
  1. POST /api/auth/nonce   { walletAddress }       -> { nonce, message }
  2. personal_sign(message) with wallet key         -> 65-byte signature
  3. POST /api/auth/verify  { walletAddress, signature, nonce } -> { token, user }
  4. Store JWT in accounts.auth_token (cache ~7 days).
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

import aiohttp

from core.config import LEARN_BASE
from core.db import get_session
from core.logger import info, warn
from core.models import Account as AccountRow
from services.wallet_service import sign_message

from .base import RunContext, persist_cookies, post_json, with_retries
from .warmup import warmup_learn


_JWT_TTL_DAYS = 6  # tokens expire in 7d, refresh a day early


async def ensure_auth_token(session: aiohttp.ClientSession, ctx: RunContext) -> str:
    """Return a valid JWT for this wallet, performing full SIWE login if needed."""
    # use cached token if still fresh
    if ctx.account.auth_token and ctx.account.auth_token_exp:
        if ctx.account.auth_token_exp > datetime.utcnow() + timedelta(hours=1):
            return ctx.account.auth_token

    addr = ctx.wallet.address

    # Auth runs from the /connect page in the real dApp — mirror that exactly.
    auth_hdrs = {"Referer": f"{LEARN_BASE}/connect"}

    nonce_resp = await with_retries(
        lambda: post_json(session, ctx, f"{LEARN_BASE}/api/auth/nonce",
                          {"walletAddress": addr}, headers=auth_hdrs),
        source="auth", wallet=addr,
    )
    nonce = nonce_resp.get("nonce")
    message = nonce_resp.get("message")
    if not nonce or not message:
        raise RuntimeError(f"nonce response invalid: {nonce_resp}")

    # Sign the *exact* server-provided message
    signature = sign_message(ctx.wallet.id, message)

    verify = await with_retries(
        lambda: post_json(session, ctx, f"{LEARN_BASE}/api/auth/verify", {
            "walletAddress": addr, "signature": signature, "nonce": nonce,
        }, headers=auth_hdrs),
        source="auth", wallet=addr,
    )
    token = verify.get("token")
    if not token:
        raise RuntimeError(f"verify response has no token: {verify}")

    # persist
    with get_session() as s:
        a = s.get(AccountRow, ctx.account.id)
        if a:
            a.auth_token = token
            a.auth_token_exp = datetime.utcnow() + timedelta(days=_JWT_TTL_DAYS)
            a.updated_at = datetime.utcnow()
            ctx.account.auth_token = token
            ctx.account.auth_token_exp = a.auth_token_exp

    info(f"logged in, JWT len={len(token)}", source="auth", wallet=addr)
    return token


async def run_auth(ctx: RunContext) -> dict:
    """Standalone entry point (returns {token_len, cached})."""
    from .base import build_session
    async with build_session(ctx) as session:
        was_cached = bool(ctx.account.auth_token and ctx.account.auth_token_exp
                          and ctx.account.auth_token_exp > datetime.utcnow() + timedelta(hours=1))
        if not was_cached:
            await warmup_learn(session, ctx)
        token = await ensure_auth_token(session, ctx)
        persist_cookies(session, ctx)
    return {"token_len": len(token), "cached": was_cached}
