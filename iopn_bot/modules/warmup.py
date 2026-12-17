"""Browser-like prefetch before auth / quiz — mimics opening learn.iopn.tech."""
from __future__ import annotations

from core.config import LEARN_BASE, settings
from core.logger import debug

from .base import RunContext, get_json, human_delay, persist_cookies


async def warmup_learn(session, ctx: RunContext) -> None:
    """Hit the same lightweight endpoints a real user loads before connecting."""
    if not getattr(settings, "warmup_enabled", True):
        return

    home = f"{LEARN_BASE}/"
    steps = [
        (home, home),
        (f"{LEARN_BASE}/api/config", home),
        (f"{LEARN_BASE}/api/lessons", home),
    ]
    for url, referer in steps:
        await human_delay(0.8, 2.5)
        try:
            await get_json(session, ctx, url, headers={"Referer": referer})
        except Exception as ex:
            debug(f"warmup GET {url} skipped: {ex}", source="warmup",
                  wallet=ctx.wallet.address)

    persist_cookies(session, ctx)
