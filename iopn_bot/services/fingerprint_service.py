"""Per-wallet HTTP fingerprint generator.

Goal: make each wallet look like a different human user behind a Serbian
residential proxy, and look the same *consistently* across sessions (so the
backend's anti-cluster heuristics see a stable "person", not a random bot).

Design:
  * Each wallet gets a fingerprint ONCE (generated on first use) and that
    fingerprint is saved in `accounts.fingerprint` (JSON) plus the raw UA in
    `accounts.user_agent` for backward compatibility.
  * The fingerprint is fully HTTP-level (no TLS/JA3 here) — what a backend
    can see are: UA, Sec-CH-UA family, Accept-*, Sec-Fetch-*, viewport,
    timezone, platform. All must be internally consistent.
  * All accounts are tuned for **Serbia** (residential proxies):
        - Accept-Language: sr-RS primary, en-US fallback
        - Timezone: Europe/Belgrade
        - Geo-ish platform distribution similar to real SR web traffic
          (Chrome/Win 10/11 dominates, some Edge, a bit of Firefox, Safari/mac minority)

The dict stored in `accounts.fingerprint` has the following keys:
    {
      "ua":           "Mozilla/5.0 ...",
      "ua_brand":     "Chrome" | "Edge" | "Firefox" | "Safari",
      "ua_version":   "120",
      "platform":     "Windows" | "macOS",
      "platform_ver": "15.0.0",
      "sec_ch_ua":         '"Not_A Brand";v="8", "Chromium";v="120", "Google Chrome";v="120"',
      "sec_ch_ua_mob":     "?0",
      "sec_ch_ua_platform":'"Windows"',
      "accept_language":   "sr-RS,sr;q=0.9,en-US;q=0.8,en;q=0.7",
      "timezone":          "Europe/Belgrade",
      "viewport":          [1920, 1080],
      "color_depth":       24,
      "device_memory":     8,
      "hw_concurrency":    8,
      "created_at":        "2026-04-21T...",
      "version":           1
    }
"""
from __future__ import annotations

import random
from datetime import datetime
from typing import Any

from sqlalchemy import select

from core.db import get_session
from core.logger import debug
from core.models import Account


FP_VERSION = 1

# ---------------------------------------------------------------------------
# Pools of realistic values (weighted — Serbia / mainstream desktop 2025-2026)
# ---------------------------------------------------------------------------

# Weighted: (weight, brand, version, platform, platform_ver)
_BROWSER_POOL: list[tuple[int, str, str, str, str]] = [
    # Chrome on Windows — overwhelming majority
    (22, "Chrome",  "120", "Windows", "10.0.0"),
    (20, "Chrome",  "121", "Windows", "10.0.0"),
    (18, "Chrome",  "122", "Windows", "15.0.0"),
    (12, "Chrome",  "123", "Windows", "15.0.0"),
    # Edge on Windows
    ( 8, "Edge",    "121", "Windows", "10.0.0"),
    ( 6, "Edge",    "122", "Windows", "15.0.0"),
    # Firefox on Windows
    ( 4, "Firefox", "121", "Windows", "10.0.0"),
    ( 3, "Firefox", "122", "Windows", "10.0.0"),
    # macOS minority
    ( 3, "Chrome",  "122", "macOS",   "14.2.1"),
    ( 2, "Safari",  "17.2","macOS",   "14.2.1"),
    ( 2, "Chrome",  "121", "macOS",   "13.6.3"),
]

_VIEWPORT_POOL: list[tuple[int, tuple[int, int]]] = [
    (28, (1920, 1080)),
    (18, (1536,  864)),
    (14, (1440,  900)),
    (10, (1366,  768)),
    ( 9, (1600,  900)),
    ( 7, (2560, 1440)),
    ( 6, (1680, 1050)),
    ( 5, (1280,  720)),
    ( 3, (3840, 2160)),
]

_HW_CONCURRENCY_POOL = [(50, 8), (25, 12), (15, 16), (7, 4), (3, 6)]
_DEVICE_MEMORY_POOL  = [(55, 8), (25, 16), (12, 4), (5, 32), (3, 2)]


def _weighted_choice(pool: list[tuple[int, Any]]) -> Any:
    total = sum(w for w, _ in pool)
    r = random.uniform(0, total)
    acc = 0.0
    for w, val in pool:
        acc += w
        if r <= acc:
            return val
    return pool[-1][1]


# ---------------------------------------------------------------------------
# UA + Sec-CH-UA builders
# ---------------------------------------------------------------------------

def _ua_string(brand: str, version: str, platform: str, platform_ver: str) -> str:
    if brand == "Chrome":
        if platform == "Windows":
            return (f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    f"AppleWebKit/537.36 (KHTML, like Gecko) "
                    f"Chrome/{version}.0.0.0 Safari/537.36")
        return (f"Mozilla/5.0 (Macintosh; Intel Mac OS X {platform_ver.replace('.', '_')}) "
                f"AppleWebKit/537.36 (KHTML, like Gecko) "
                f"Chrome/{version}.0.0.0 Safari/537.36")
    if brand == "Edge":
        return (f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                f"AppleWebKit/537.36 (KHTML, like Gecko) "
                f"Chrome/{version}.0.0.0 Safari/537.36 Edg/{version}.0.0.0")
    if brand == "Firefox":
        return (f"Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:{version}.0) "
                f"Gecko/20100101 Firefox/{version}.0")
    if brand == "Safari":
        return (f"Mozilla/5.0 (Macintosh; Intel Mac OS X {platform_ver.replace('.', '_')}) "
                f"AppleWebKit/605.1.15 (KHTML, like Gecko) "
                f"Version/{version} Safari/605.1.15")
    return "Mozilla/5.0"


def _sec_ch_ua(brand: str, version: str) -> str:
    """Build Client-Hints brand list that matches the UA."""
    if brand == "Chrome":
        return (f'"Not_A Brand";v="8", "Chromium";v="{version}", '
                f'"Google Chrome";v="{version}"')
    if brand == "Edge":
        return (f'"Not_A Brand";v="8", "Chromium";v="{version}", '
                f'"Microsoft Edge";v="{version}"')
    # Firefox / Safari don't send Sec-CH-UA — return empty string
    return ""


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def generate_fingerprint() -> dict:
    """Create a fresh, internally-consistent fingerprint for a Serbian user."""
    brand, version, platform, platform_ver = _weighted_choice(
        [(w, (b, v, pl, plv)) for w, b, v, pl, plv in _BROWSER_POOL]
    )
    viewport = _weighted_choice(_VIEWPORT_POOL)
    hw = _weighted_choice(_HW_CONCURRENCY_POOL)
    mem = _weighted_choice(_DEVICE_MEMORY_POOL)

    from services.http_session import tls_profile_from_fp as _tls_for

    fp = {
        "version": FP_VERSION,
        "ua": _ua_string(brand, version, platform, platform_ver),
        "ua_brand": brand,
        "ua_version": version,
        "platform": platform,
        "platform_ver": platform_ver,
        "sec_ch_ua": _sec_ch_ua(brand, version),
        "sec_ch_ua_mob": "?0",
        "sec_ch_ua_platform": f'"{platform}"',
        "accept_language": "sr-RS,sr;q=0.9,en-US;q=0.8,en;q=0.7",
        "timezone": "Europe/Belgrade",
        "viewport": list(viewport),
        "color_depth": 24,
        "device_memory": mem,
        "hw_concurrency": hw,
        "created_at": datetime.utcnow().isoformat(timespec="seconds") + "Z",
    }
    fp["tls_impersonate"] = _tls_for(fp)
    return fp


def build_headers(fp: dict, *, referer: str = "https://learn.iopn.tech/",
                  origin: str | None = None) -> dict[str, str]:
    """Convert a fingerprint dict into a complete HTTP header set."""
    if not fp:
        # emergency fallback so callers never crash
        return {
            "User-Agent": "Mozilla/5.0",
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "sr-RS,sr;q=0.9,en-US;q=0.8,en;q=0.7",
            "Referer": referer,
        }

    hdrs: dict[str, str] = {
        "User-Agent": fp.get("ua", "Mozilla/5.0"),
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": fp.get("accept_language",
                                  "sr-RS,sr;q=0.9,en-US;q=0.8,en;q=0.7"),
        "Accept-Encoding": "gzip, deflate, br, zstd",
        "Referer": referer,
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": "same-origin",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
    }

    if origin is None:
        # derive origin from referer if caller didn't give one
        try:
            from urllib.parse import urlparse
            u = urlparse(referer)
            if u.scheme and u.netloc:
                origin = f"{u.scheme}://{u.netloc}"
        except Exception:
            origin = None
    if origin:
        hdrs["Origin"] = origin

    sec_ch_ua = fp.get("sec_ch_ua") or ""
    if sec_ch_ua:
        hdrs["sec-ch-ua"] = sec_ch_ua
        hdrs["sec-ch-ua-mobile"] = fp.get("sec_ch_ua_mob", "?0")
        hdrs["sec-ch-ua-platform"] = fp.get("sec_ch_ua_platform", '"Windows"')

    return hdrs


def ensure_fingerprint(account_id: int) -> dict:
    """Return the fingerprint for an account, generating+saving one if missing."""
    with get_session() as s:
        acct = s.get(Account, account_id)
        if not acct:
            return generate_fingerprint()
        fp = acct.fingerprint or {}
        if fp and fp.get("version") == FP_VERSION and fp.get("ua"):
            return dict(fp)
        fp = generate_fingerprint()
        acct.fingerprint = fp
        acct.user_agent = fp["ua"]
        acct.updated_at = datetime.utcnow()
        debug(f"new fingerprint for account {account_id}: {fp['ua_brand']} {fp['ua_version']} / {fp['platform']}",
              source="fingerprint")
        return dict(fp)


def ensure_fingerprints_for_all() -> int:
    """Backfill fingerprints for every account that doesn't have one.
    Returns the number of fingerprints newly generated."""
    created = 0
    with get_session() as s:
        accts = s.execute(select(Account)).scalars().all()
        for a in accts:
            fp = a.fingerprint or {}
            if fp and fp.get("version") == FP_VERSION and fp.get("ua"):
                continue
            fp = generate_fingerprint()
            a.fingerprint = fp
            a.user_agent = fp["ua"]
            a.updated_at = datetime.utcnow()
            created += 1
    if created:
        debug(f"backfilled {created} fingerprints", source="fingerprint")
    return created
