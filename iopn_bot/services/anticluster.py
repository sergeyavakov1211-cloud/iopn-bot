"""Anti-sybil helpers: active-hours gate, proxy URL extraction."""
from __future__ import annotations

import asyncio
import random
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from core.config import settings
from core.logger import info


async def wait_for_active_hours(*, wallet: str = "", wallet_id: int = 0) -> None:
    """Sleep until the configured local-time window opens (Belgrade by default).

    Residential users in Serbia rarely farm at 3 AM — spreading runs into
    08:00–23:00 Europe/Belgrade reduces temporal clustering without skipping
    wallets entirely.
    """
    if not getattr(settings, "active_hours_enabled", True):
        return

    tz_name = getattr(settings, "active_hours_timezone", "Europe/Belgrade") or "Europe/Belgrade"
    start_h = max(0, min(23, int(getattr(settings, "active_hours_start", 8) or 8)))
    end_h = max(1, min(24, int(getattr(settings, "active_hours_end", 23) or 23)))

    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        # Windows without `tzdata` package — Serbia is UTC+2 (CEST) in summer,
        # UTC+1 (CET) in winter; close enough for active-hours gating.
        tz = timezone(timedelta(hours=2))

    now = datetime.now(tz)

    def _in_window(hour: int) -> bool:
        if start_h < end_h:
            return start_h <= hour < end_h
        # overnight window, e.g. 22 → 06
        return hour >= start_h or hour < end_h

    if _in_window(now.hour):
        return

    if now.hour < start_h:
        target = now.replace(hour=start_h, minute=0, second=0, microsecond=0)
    else:
        target = (now + timedelta(days=1)).replace(
            hour=start_h, minute=0, second=0, microsecond=0,
        )

    wait_sec = max(0.0, (target - now).total_seconds())
    wait_sec += random.uniform(30, 180)
    # Spread wallets across up to 45 min after the window opens — otherwise
    # every account wakes at 08:00:30 and fires together.
    if wallet_id:
        wait_sec += (wallet_id * 7919) % 2700
    info(
        f"outside active hours ({now.strftime('%H:%M')} {tz_name}) — "
        f"waiting {wait_sec / 60:.1f} min until {start_h:02d}:00",
        source="runner", wallet=wallet,
    )
    await asyncio.sleep(wait_sec)


def wallet_stagger_extra(wallet_id: int) -> float:
    """Deterministic per-wallet spread layered on top of random stagger."""
    base = (wallet_id * 7919) % 90
    return float(base) + random.uniform(5, 35)
