"""Base helpers for task modules: HTTP session with proxy, retries, delays.

Design points:
  * Each session carries the per-wallet fingerprint headers (see fingerprint_service).
  * `referer` is configurable per session (faucet vs learn use different hosts).
  * HTTP proxy errors (407/417/502/503 from the proxy itself, or connector errors)
    are raised as ProxyError so the runner can react (and retries don't mask
    a permanently broken proxy).
  * `Expect: 100-continue` is explicitly disabled to avoid 417 from strict proxies.
"""
from __future__ import annotations

import asyncio
import random
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import aiohttp
from aiohttp_socks import ProxyConnector

from core.config import (
    DEFAULT_RETRIES, DEFAULT_RETRY_BASE_DELAY, DEFAULT_TIMEOUT,
)
from core.logger import debug, warn
from core.models import Account, Proxy, Wallet


@dataclass
class RunContext:
    """Single-wallet execution context passed down through task modules."""
    wallet: Wallet
    account: Account
    proxy: Proxy | None
    master_password: str


# ---------------------------------------------------------------------------
# Typed errors
# ---------------------------------------------------------------------------

class ProxyError(RuntimeError):
    """Raised when the failure is attributable to the proxy, not to IOPN backend.

    Includes: 407 (proxy auth), 417 (proxy doesn't support request), 502/503/504
    from the proxy itself, and any low-level connector errors (DNS / TLS / reset).
    """


# HTTP statuses that are almost always emitted by the proxy itself, not by the
# real backend. 417 in particular is raised by quality.proxywing.com when it
# doesn't like a header it sees.
_PROXY_STATUS_CODES = {407, 417, 502, 503, 504}


# ---------------------------------------------------------------------------
# HTTP session factory (per account, rebuilt on UA change)
# ---------------------------------------------------------------------------

def build_session(ctx: RunContext, *,
                  referer: str = "https://learn.iopn.tech/") -> aiohttp.ClientSession:
    """Create an aiohttp session that already routes through the bound proxy,
    with a stable, per-wallet fingerprint (headers tuned for Serbian users).
    """
    from services.fingerprint_service import build_headers, ensure_fingerprint
    from services.proxy_service import build_url_from_row

    fp = ensure_fingerprint(ctx.account.id)
    ctx.__dict__["_fingerprint"] = fp

    headers = build_headers(fp, referer=referer)
    # Always keep Expect cleared so proxies like quality.proxywing don't 417.
    headers["Expect"] = ""
    ctx.account.user_agent = fp["ua"]

    timeout = aiohttp.ClientTimeout(total=DEFAULT_TIMEOUT)
    kwargs: dict[str, Any] = {"timeout": timeout, "headers": headers,
                              "trust_env": False}

    if ctx.proxy:
        url = build_url_from_row(ctx.proxy)
        if url.startswith("socks"):
            kwargs["connector"] = ProxyConnector.from_url(url)
            ctx.__dict__["_http_proxy"] = None
        else:
            ctx.__dict__["_http_proxy"] = url

    jar = aiohttp.CookieJar(unsafe=True)
    if ctx.account.cookies:
        for name, val in ctx.account.cookies.items():
            try:
                jar.update_cookies({name: val})
            except Exception:
                pass
    kwargs["cookie_jar"] = jar
    return aiohttp.ClientSession(**kwargs)


def http_proxy_arg(ctx: RunContext) -> str | None:
    """HTTP-style proxy URL (for session.request(..., proxy=...)) or None for SOCKS / direct."""
    cached = ctx.__dict__.get("_http_proxy", _SENTINEL)
    if cached is not _SENTINEL:
        return cached
    from services.proxy_service import build_url_from_row
    if not ctx.proxy:
        return None
    url = build_url_from_row(ctx.proxy)
    return None if url.startswith("socks") else url


_SENTINEL: Any = object()


# ---------------------------------------------------------------------------
# Mark proxy as dead in the DB (so further tasks in the run don't reuse it)
# ---------------------------------------------------------------------------

def _mark_proxy_dead(ctx: RunContext, reason: str) -> None:
    if not ctx.proxy:
        return
    try:
        from core.db import get_session
        from core.models import Proxy as ProxyRow
        with get_session() as s:
            p = s.get(ProxyRow, ctx.proxy.id)
            if p:
                p.status = "dead"
                p.last_checked = datetime.utcnow()
        ctx.proxy.status = "dead"
        warn(f"proxy {ctx.proxy.host}:{ctx.proxy.port} marked DEAD ({reason})",
             source="proxy", wallet=ctx.wallet.address)
    except Exception as ex:
        debug(f"could not mark proxy dead: {ex}", source="proxy")


def _mark_proxy_dead_by_wallet(wallet_address: str, reason: str) -> None:
    """Fallback marker used when we only have the wallet address in scope
    (inside with_retries). Looks up the wallet -> account -> proxy chain."""
    if not wallet_address:
        return
    try:
        from core.db import get_session
        from core.models import Account as AccountRow
        from core.models import Proxy as ProxyRow
        from core.models import Wallet as WalletRow
        from sqlalchemy import select
        with get_session() as s:
            w = s.execute(select(WalletRow).where(
                WalletRow.address == wallet_address)).scalar_one_or_none()
            if not w:
                return
            acc = s.execute(select(AccountRow).where(
                AccountRow.wallet_id == w.id)).scalar_one_or_none()
            if not acc or not acc.proxy_id:
                return
            p = s.get(ProxyRow, acc.proxy_id)
            if p and p.status != "dead":
                p.status = "dead"
                p.last_checked = datetime.utcnow()
                warn(f"proxy {p.host}:{p.port} marked DEAD ({reason})",
                     source="proxy", wallet=wallet_address)
    except Exception as ex:
        debug(f"could not mark proxy dead by wallet: {ex}", source="proxy")


# ---------------------------------------------------------------------------
# Retry wrapper
# ---------------------------------------------------------------------------

_PROXY_ERROR_MARKERS = (
    "Expectation Failed",     # 417
    "Proxy Authentication",   # 407
    "Bad Gateway",            # 502
    "Service Unavailable",    # 503
    "Gateway Timeout",        # 504
    "Cannot connect to host",
    "ClientHttpProxyError",
    "ClientProxyConnectionError",
)


def _looks_like_proxy_error(ex: Exception) -> bool:
    if isinstance(ex, ProxyError):
        return True
    if isinstance(ex, (aiohttp.ClientProxyConnectionError,
                       aiohttp.ClientHttpProxyError)):
        return True
    msg = str(ex)
    return any(m in msg for m in _PROXY_ERROR_MARKERS)


async def with_retries(coro_factory, *, retries: int = DEFAULT_RETRIES,
                       base_delay: float = DEFAULT_RETRY_BASE_DELAY,
                       source: str = "task", wallet: str = "") -> Any:
    """Retry the given coroutine factory on transient errors with exponential backoff.

    Anything that looks like a proxy failure short-circuits after a single retry —
    there's no point hitting a broken proxy 3 times, the caller should move on.
    """
    last_exc: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            return await coro_factory()
        except Exception as ex:
            last_exc = ex
            # HTTP 404 is deterministic — retrying won't bring the lesson back.
            # 400 "already claimed" / "already claimed recently" is also final —
            # the backend will never change its mind by being asked again.
            # 429 "already claimed recently" likewise.
            msg = str(ex)
            low = msg.lower()
            if " 404:" in msg:
                raise
            if ("already claimed" in low) or (
                " 429:" in msg and "wait" in low
            ):
                raise
            is_proxy = _looks_like_proxy_error(ex)
            # proxy problems: 1 retry max, then give up fast
            max_for_this = 2 if is_proxy else retries
            if attempt >= max_for_this:
                # wrap in ProxyError so the runner / caller knows it's transport
                if is_proxy and not isinstance(ex, ProxyError):
                    _mark_proxy_dead_by_wallet(wallet, f"{ex.__class__.__name__}: {str(ex)[:100]}")
                    raise ProxyError(str(ex)) from ex
                raise
            if is_proxy:
                delay = base_delay + random.uniform(0, 1.0)
                warn(f"proxy retry {attempt}/{max_for_this - 1} in {delay:.1f}s: {ex}",
                     source=source, wallet=wallet)
            else:
                delay = base_delay * (2 ** (attempt - 1)) + random.uniform(0, 1.5)
                warn(f"retry {attempt}/{retries} in {delay:.1f}s: {ex}",
                     source=source, wallet=wallet)
            await asyncio.sleep(delay)
    if last_exc:
        raise last_exc


async def human_delay(min_s: float, max_s: float) -> None:
    await asyncio.sleep(random.uniform(min_s, max_s))


# ---------------------------------------------------------------------------
# JSON POST / GET helpers (respect SOCKS vs HTTP proxy semantics)
# ---------------------------------------------------------------------------

def _merge_headers(session: aiohttp.ClientSession, extra: dict | None) -> dict:
    merged = dict(session.headers)
    if extra:
        merged.update(extra)
    # Make sure Expect is not sent (prevents 417 from strict proxies)
    merged["Expect"] = ""
    return merged


async def _request_json(session: aiohttp.ClientSession, ctx: RunContext, method: str,
                        url: str, *, json_body: Any = None,
                        headers: dict | None = None, **kw) -> Any:
    proxy = http_proxy_arg(ctx)
    merged = _merge_headers(session, headers)
    if json_body is not None:
        merged.setdefault("Content-Type", "application/json")

    try:
        async with session.request(method, url, json=json_body, headers=merged,
                                   proxy=proxy, **kw) as resp:
            text = await resp.text()
            debug(f"{method} {url} -> {resp.status}",
                  source="http", wallet=ctx.wallet.address)
            if resp.status in _PROXY_STATUS_CODES:
                # looks like the proxy itself complained, not the backend
                _mark_proxy_dead(ctx, f"HTTP {resp.status}")
                raise ProxyError(
                    f"{method} {url} -> {resp.status} (proxy issue): {text[:200]}"
                )
            if resp.status >= 400:
                raise RuntimeError(f"{method} {url} {resp.status}: {text[:300]}")
            try:
                return await resp.json(content_type=None)
            except Exception:
                return {"_raw": text}
    except ProxyError:
        raise
    except (aiohttp.ClientProxyConnectionError,
            aiohttp.ClientHttpProxyError) as ex:
        _mark_proxy_dead(ctx, f"connector: {ex}")
        raise ProxyError(f"proxy connection failed: {ex}") from ex
    except aiohttp.ClientConnectorError as ex:
        # DNS or TLS to either proxy or backend; if there IS a proxy, blame it
        if ctx.proxy:
            _mark_proxy_dead(ctx, f"connector: {ex}")
            raise ProxyError(f"connector via proxy failed: {ex}") from ex
        raise
    except asyncio.TimeoutError:
        raise RuntimeError(f"{method} {url} timeout")


async def get_json(session: aiohttp.ClientSession, ctx: RunContext,
                   url: str, *, headers: dict | None = None, **kw) -> Any:
    return await _request_json(session, ctx, "GET", url,
                               headers=headers, **kw)


async def post_json(session: aiohttp.ClientSession, ctx: RunContext,
                    url: str, payload: dict | None = None, *,
                    headers: dict | None = None, **kw) -> Any:
    return await _request_json(session, ctx, "POST", url,
                               json_body=(payload or {}),
                               headers=headers, **kw)
