"""Achievement reward claim flow for learn.iopn.tech.

Reconstructed from ``claim.iopn.tech.har``:
  1. Auth (JWT cached)
  2. GET  /api/achievements
  3. For each unlocked + unclaimed achievement:
     POST /api/achievements/{id}/claim       (empty JSON body)
       -> { claimProof: { achievementId, rewardAmount, nonce, expiry, signature } }
     send on-chain achievement claim (selector 0x7b850328)
     POST /api/achievements/{id}/confirm-claim { txHash }
"""
from __future__ import annotations

import asyncio
import random
import time
from functools import partial
from typing import Any

from core.config import LEARN_BASE, settings
from core.logger import error, info, warn
from services.onchain_service import claim_achievement_onchain

from .auth import ensure_auth_token
from .base import (
    RunContext, build_session, get_json, get_proxy_url, human_delay,
    persist_cookies, post_empty_json, post_json, with_retries,
)
from .warmup import warmup_learn


def _achievement_db_id(row: dict[str, Any]) -> int | None:
    try:
        return int(row.get("id"))
    except Exception:
        return None


def _is_claimed(row: dict[str, Any]) -> bool:
    value = row.get("reward_claimed")
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return int(value) != 0
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes"}
    return False


async def _confirm_with_fallback(
    session, ctx: RunContext, achievement_id: int, tx_hash: str,
    headers: dict[str, str],
) -> dict:
    """Confirm achievement claim with bounded linear polling."""
    addr = ctx.wallet.address
    fallback_budget = max(30, int(
        getattr(settings, "onchain_confirm_fallback_sec", 300) or 300
    ))
    deadline = time.monotonic() + fallback_budget
    attempt = 0
    last_err = ""

    while True:
        attempt += 1
        try:
            return await post_json(
                session, ctx,
                f"{LEARN_BASE}/api/achievements/{achievement_id}/confirm-claim",
                {"txHash": tx_hash},
                headers=headers,
            )
        except Exception as ex:
            last_err = str(ex)
            low = last_err.lower()
            if "already claimed" in low or "reward already" in low:
                return {"success": True, "txHash": tx_hash, "alreadyClaimed": True}
            remaining = deadline - time.monotonic()
            if remaining <= 5:
                raise RuntimeError(
                    f"achievement:{achievement_id}: tx was not mined within "
                    f"{fallback_budget}s (tx={tx_hash}); last confirm error: "
                    f"{last_err[:180]}"
                ) from ex
            sleep_for = min(remaining, 25.0 + random.uniform(0, 10.0))
            warn(
                f"achievement:{achievement_id}: confirm-claim not ready "
                f"(attempt {attempt}) - waiting {sleep_for:.1f}s, "
                f"{remaining:.0f}s budget left",
                source="achievements", wallet=addr,
            )
            await asyncio.sleep(sleep_for)


async def run_achievements_claim(ctx: RunContext) -> dict:
    """Claim all unlocked, unclaimed achievements for this wallet."""
    addr = ctx.wallet.address
    referer = f"{LEARN_BASE}/achievements"

    async with build_session(ctx, referer=referer) as session:
        await warmup_learn(session, ctx)
        jwt = await ensure_auth_token(session, ctx)
        headers = {"Authorization": f"Bearer {jwt}", "Referer": referer}
        proxy_url = get_proxy_url(ctx)

        rows = await with_retries(
            lambda: get_json(session, ctx, f"{LEARN_BASE}/api/achievements",
                             headers=headers),
            source="achievements", wallet=addr,
        )
        if not isinstance(rows, list):
            raise RuntimeError(f"achievements response invalid: {rows}")

        claimable = [
            r for r in rows
            if bool(r.get("unlocked")) and not _is_claimed(r)
        ]
        if not claimable:
            info("no unlocked unclaimed achievements", source="achievements",
                 wallet=addr)
            return {"skipped": True, "reason": "no_claimable_achievements"}

        claimed: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []

        for row in claimable:
            ach_id = _achievement_db_id(row)
            slug = str(row.get("achievement_id") or ach_id or "unknown")
            if ach_id is None:
                skipped.append({"achievement": slug, "reason": "missing_id"})
                continue

            proof_resp = await with_retries(
                lambda aid=ach_id: post_empty_json(
                    session, ctx,
                    f"{LEARN_BASE}/api/achievements/{aid}/claim",
                    headers=headers,
                ),
                source="achievements", wallet=addr,
                retries=4, base_delay=3.0,
            )
            proof = proof_resp.get("claimProof") if isinstance(proof_resp, dict) else None
            if not isinstance(proof, dict):
                raise RuntimeError(
                    f"achievement:{slug}: claim response has no claimProof: "
                    f"{proof_resp}"
                )

            # Human-like pause before signing/sending tx, same as quiz claim.
            jmin = max(0, settings.claim_jitter_min)
            jmax = max(jmin, settings.claim_jitter_max)
            if jmax > 0:
                await human_delay(jmin, jmax)

            loop = asyncio.get_event_loop()
            claim = await loop.run_in_executor(
                None,
                partial(claim_achievement_onchain, ctx.wallet.id, proof,
                        proxy_url=proxy_url),
            )
            if claim.status not in (1, -2):
                err_text = claim.error or f"status={claim.status}"
                error(
                    f"achievement:{slug}: on-chain claim failed: "
                    f"status={claim.status} err={err_text}",
                    source="achievements", wallet=addr,
                )
                if "insufficient gas balance" in err_text.lower():
                    raise RuntimeError(
                        f"achievement:{slug}: insufficient gas - wallet needs "
                        f"OPN from faucet first"
                    )
                raise RuntimeError(
                    f"achievement:{slug}: on-chain claim failed: {err_text}"
                )

            if claim.status == -2:
                warn(
                    f"achievement:{slug}: local receipt poll timed out - "
                    f"falling back to backend confirm-claim (tx={claim.tx_hash})",
                    source="achievements", wallet=addr,
                )

            confirm = await _confirm_with_fallback(
                session, ctx, ach_id, claim.tx_hash, headers,
            )
            reward = str(proof.get("rewardAmount") or row.get("opn_reward") or "0")
            info(
                f"achievement:{slug}: confirmed reward={reward} tx={claim.tx_hash}",
                source="achievements", wallet=addr,
            )
            claimed.append({
                "id": ach_id,
                "achievement_id": slug,
                "tx_hash": claim.tx_hash,
                "reward": reward,
                "confirm": confirm,
            })
            await human_delay(1, 3)

        if not claimed:
            warn("achievement task finished with no successful claims",
                 source="achievements", wallet=addr)
            return {"skipped": True, "reason": "no_successful_achievement_claims"}

        persist_cookies(session, ctx)
        return {
            "claimed": claimed,
            "skipped": skipped,
            "count": len(claimed),
            "reward": str(sum(int(c.get("reward") or 0) for c in claimed)),
            "tx_hash": claimed[-1]["tx_hash"],
        }


run_achievements = run_achievements_claim
