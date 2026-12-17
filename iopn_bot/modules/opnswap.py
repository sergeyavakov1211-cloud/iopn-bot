"""OPNswap task — smart randomised DEX swap with anti-sybil delays."""
from __future__ import annotations

import asyncio
import random

from core.config import settings
from core.logger import info
from services.swap_service import SWAP_BASE

from .base import RunContext, build_session, get_json, get_proxy_url, human_delay


async def run_opnswap(ctx: RunContext) -> dict:
    """Execute one humanised swap on swap.iopn.tech (on-chain only)."""
    addr = ctx.wallet.address

    async with build_session(ctx, referer=f"{SWAP_BASE}/") as session:
        try:
            await get_json(session, ctx, SWAP_BASE)
        except Exception:
            pass

    jmin = max(0, int(getattr(settings, "swap_delay_min", 45) or 45))
    jmax = max(jmin, int(getattr(settings, "swap_delay_max", 180) or 180))
    if jmax > 0:
        pause = random.uniform(jmin, jmax)
        info(f"swap: pre-trade pause {pause:.1f}s", source="swap", wallet=addr)
        await human_delay(jmin, jmax)

    proxy_url = get_proxy_url(ctx)
    loop = asyncio.get_event_loop()
    result = await loop.run_in_executor(
        None,
        lambda: __import__(
            "services.swap_service", fromlist=["execute_swap"]
        ).execute_swap(ctx.wallet.id, proxy_url=proxy_url),
    )
    return result
