"""Faucet claim module.

Flow (observed in HAR on faucet.iopn.tech):
  1. GET  /api/faucet/info                          -> { canClaim, hoursUntilNextClaim }
  2. GET  /api/faucet/captcha                       -> { captchaId, captcha (SVG XML) }
  3. solve captcha via 2captcha / anticaptcha        -> "b7qumf"
  4. POST /api/faucet/claim { address, captchaId, captchaAnswer }
                                                    -> { success, txHash, amount }
"""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select

from core.config import FAUCET_BASE
from core.db import get_session
from core.logger import info, warn
from core.models import TaskRun
from services.captcha_service import solve_svg_captcha

from services.github_link_service import fetch_github_status

from .base import RunContext, build_session, get_json, get_proxy_url, post_json, with_retries


# Faucet returns 429 "already claimed, wait 23 hours" per address. Remember
# that locally so we don't waste a captcha solve on the next run.
_FAUCET_COOLDOWN_HOURS = 23


def _address_from_task_run(tr: TaskRun) -> str:
    """Return the address the faucet actually credited (authoritative) or
    the one we asked it to credit. Falls back to "" if neither present."""
    rd = tr.response_data if isinstance(tr.response_data, dict) else {}
    # backend echoes this field in the claim response
    for k in ("recipient", "address", "to"):
        v = rd.get(k)
        if isinstance(v, str) and v.startswith("0x"):
            return v.lower()
    return ""


def _recent_faucet_success(wallet_address: str) -> TaskRun | None:
    """Return the most recent faucet TaskRun that PROVES THIS wallet (by its
    0x… address) got OPN from the faucet in the last 23h.

    We key on the address, NOT on account.id / wallet.id — because those get
    re-used when the user re-imports wallets.txt (old wallet removed, new
    wallet gets the same id=1, inheriting the old TaskRun rows). The faucet
    cooldown belongs to the *address* on-chain, so that's what we trust.

    Proof accepted:
      * status='ok' AND tx_hash set AND response.recipient == this address
      * response_data.success == True AND response.recipient == this address

    We DO NOT treat 429 / "already claimed recently" as proof — that's a
    shared-IP rate limit, not a per-address cooldown.
    """
    target = (wallet_address or "").lower()
    if not target:
        return None
    cutoff = datetime.utcnow() - timedelta(hours=_FAUCET_COOLDOWN_HOURS)
    with get_session() as s:
        rows = s.execute(
            select(TaskRun)
            .where(TaskRun.task_name == "faucet",
                   TaskRun.executed_at >= cutoff)
            .order_by(TaskRun.executed_at.desc())
        ).scalars().all()
    for r in rows:
        recipient = _address_from_task_run(r)
        if recipient and recipient != target:
            # this success belongs to a different wallet — ignore
            continue
        if r.status == "ok" and r.tx_hash:
            # if recipient is missing we still accept it, BUT only if the
            # TaskRun explicitly has success=true AND we have no evidence it
            # was for another wallet. Otherwise we'd lock out a freshly
            # re-imported wallet that reuses an old account.id.
            if recipient == target or (not recipient and
                                       isinstance(r.response_data, dict) and
                                       r.response_data.get("success") is True):
                return r
    return None


async def run_faucet(ctx: RunContext) -> dict:
    addr = ctx.wallet.address

    # 0. local cooldown check — only skip if we can PROVE this wallet got OPN
    # from the faucet in the last 23h. Shared-IP 429s do NOT count (a proxy
    # rate limit from a neighbour wallet would otherwise lock this one out).
    prior = _recent_faucet_success(addr)
    if prior is not None:
        age = datetime.utcnow() - prior.executed_at
        hours_left = max(0.0, _FAUCET_COOLDOWN_HOURS - age.total_seconds() / 3600)
        info(f"faucet: local cooldown (successful claim ~{age.total_seconds()/3600:.1f}h ago, "
             f"{hours_left:.1f}h left) — skipping",
             source="faucet", wallet=addr)
        return {"skipped": True, "reason": "local_cooldown",
                "hours_left": round(hours_left, 2)}

    # Faucet lives on its own subdomain — use a matching Referer/Origin so the
    # anti-abuse layer on both the proxy and the faucet sees consistent headers.
    async with build_session(ctx, referer=f"{FAUCET_BASE}/") as session:
        # 0. GitHub must be linked before claim (skip captcha if not).
        try:
            gh = await fetch_github_status(session, ctx)
            if not gh.get("linked"):
                info("faucet: GitHub not linked — run github:link first",
                     source="faucet", wallet=addr)
                return {"skipped": True, "reason": "github_required"}
        except Exception as ex:
            warn(f"github status check failed (continuing): {ex}",
                 source="faucet", wallet=addr)

        # 1. info
        try:
            info_r = await get_json(session, ctx, f"{FAUCET_BASE}/api/faucet/info")
            if isinstance(info_r, dict) and info_r.get("canClaim") is False:
                hours = info_r.get("hoursUntilNextClaim")
                warn(f"faucet cooldown, {hours}h left", source="faucet", wallet=addr)
                return {"skipped": True, "reason": "cooldown",
                        "hoursUntilNextClaim": hours}
        except Exception as ex:
            warn(f"faucet info failed (continuing): {ex}", source="faucet", wallet=addr)

        # 2. captcha
        cap = await with_retries(
            lambda: get_json(session, ctx, f"{FAUCET_BASE}/api/faucet/captcha"),
            source="faucet", wallet=addr,
        )
        captcha_id = cap.get("captchaId")
        svg = cap.get("captcha")
        if not captcha_id or not svg:
            raise RuntimeError(f"captcha response invalid: {cap}")

        # 3. solve (remote) — provider API via wallet proxy + Chrome TLS
        fp = ctx.__dict__.get("_fingerprint") or {}
        answer = await solve_svg_captcha(
            svg,
            proxy_url=get_proxy_url(ctx),
            fingerprint=fp,
        )

        # 4. claim — no retries: captcha answers are single-use, and 429
        # ("already claimed recently") is an informational cooldown, not a
        # failure to retry. Retrying with the same captchaId always fails
        # with 400 "CAPTCHA expired or invalid".
        try:
            resp = await post_json(session, ctx, f"{FAUCET_BASE}/api/faucet/claim", {
                "address": addr, "captchaId": captcha_id, "captchaAnswer": answer,
            })
        except Exception as ex:
            msg = str(ex)
            low = msg.lower()
            if " 429:" in msg and "already claimed" in low:
                info(f"faucet cooldown (already claimed recently) — skipping",
                     source="faucet", wallet=addr)
                return {"skipped": True, "reason": "already_claimed"}
            if " 403:" in msg and "github" in low:
                info("faucet requires linked GitHub account — skipping",
                     source="faucet", wallet=addr)
                return {"skipped": True, "reason": "github_required"}
            # Faucet's own backend sometimes answers 500 "Transaction failed"
            # when its internal signer/RPC hiccups. The captcha we just paid
            # for is already consumed so there's nothing to retry here — the
            # user can simply re-run the `faucet` task, which will solve a
            # fresh captcha. Raise with a clearer, actionable message.
            if (" 500:" in msg or " 502:" in msg or " 503:" in msg) and (
                "transaction failed" in low or "internal" in low or "bad gateway" in low
            ):
                raise RuntimeError(
                    "faucet backend is currently failing to send the tx "
                    "(server responded 5xx). Your captcha was consumed; "
                    "just re-run the `faucet` task — it will get a fresh "
                    "captcha and try again. Original: " + msg[:200]
                ) from ex
            raise
        tx_hash = resp.get("txHash", "")
        amount = resp.get("amount", "0")
        info(f"faucet claim OK: tx={tx_hash}, amount={amount} OPN",
             source="faucet", wallet=addr)
        # Record the recipient so future cooldown checks can authoritatively
        # tell which wallet this success actually belonged to (the faucet
        # sometimes echoes this back as `recipient`; if not, we pin it here
        # ourselves using the address we asked for).
        recipient = resp.get("recipient") or addr
        return {"tx_hash": tx_hash, "amount": amount,
                "captcha_answer": answer,
                "recipient": recipient,
                "success": bool(resp.get("success"))}
