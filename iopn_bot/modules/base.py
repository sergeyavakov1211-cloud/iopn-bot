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
                  referer: str = "https://learn.iopn.tech/"):
    """Create an HTTP session with wallet fingerprint + proxy + Chrome TLS.

    Uses curl_cffi (JA3/TLS impersonation) when ``tls_impersonate_enabled``.
    Falls back to aiohttp otherwise.
    """
    from core.config import settings as _settings
    from services.fingerprint_service import build_headers, ensure_fingerprint

    fp = ensure_fingerprint(ctx.account.id)
    ctx.__dict__["_fingerprint"] = fp

    headers = build_headers(fp, referer=referer)
    headers["Expect"] = ""
    ctx.account.user_agent = fp["ua"]
    proxy_url = get_proxy_url(ctx)

    if getattr(_settings, "tls_impersonate_enabled", True):
        from services.http_session import IopnHttpSession, tls_profile_from_fp

        ctx.__dict__["_http_proxy"] = None
        return IopnHttpSession(
            headers=headers,
            proxy_url=proxy_url,
            impersonate=tls_profile_from_fp(fp),
            cookies=ctx.account.cookies,
        )

    from services.proxy_service import build_url_from_row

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


def get_proxy_url(ctx: RunContext) -> str | None:
    """Return the bound proxy URL for this wallet, or None if direct."""
    if not ctx.proxy:
        return None
    from services.proxy_service import build_url_from_row
    try:
        return build_url_from_row(ctx.proxy)
    except Exception:
        return None


def persist_cookies(session, ctx: RunContext) -> None:
    """Save session cookies back to accounts.cookies for session continuity."""
    try:
        from core.db import get_session
        from core.models import Account as AccountRow

        cookies: dict[str, str] = {}
        if hasattr(session, "export_cookies"):
            cookies = session.export_cookies()
        else:
            for cookie in session.cookie_jar:
                cookies[cookie.key] = cookie.value
        if not cookies:
            return
        if cookies == (ctx.account.cookies or {}):
            return
        with get_session() as s:
            row = s.get(AccountRow, ctx.account.id)
            if row:
                row.cookies = cookies
                ctx.account.cookies = cookies
    except Exception as ex:
        debug(f"persist cookies failed: {ex}", source="session",
              wallet=ctx.wallet.address)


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

    Special-cased backend responses:
      * `404`  -> deterministic, never retry.
      * 400/429 `"already claimed"` -> final, never retry.
      * `429` + `"wait"` -> hard cooldown (e.g. faucet "wait 23h"), never retry.
      * `429` + `"take more time"` -> quiz anti-bot throttle. RETRY, but with
        a long pause (60-90s) so we actually cross the server-side minimum
        read-time threshold.
    """
    last_exc: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            return await coro_factory()
        except Exception as ex:
            last_exc = ex
            msg = str(ex)
            low = msg.lower()
            if " 404:" in msg:
                raise
            if "already claimed" in low:
                raise
            # Hard cooldown: faucet-style "please wait X hours" 429.
            # We explicitly EXCLUDE the quiz-style "take more time" 429 here
            # since that one IS retryable (below).
            if " 429:" in msg and "wait" in low and "take more time" not in low:
                raise

            # Quiz anti-bot throttle: long pause before retry so the backend's
            # min-reading-time check is satisfied on the next attempt.
            is_take_more_time = (" 429:" in msg and "take more time" in low)

            is_proxy = _looks_like_proxy_error(ex)
            # proxy problems: 1 retry max, then give up fast
            max_for_this = 2 if is_proxy else retries
            if attempt >= max_for_this:
                # wrap in ProxyError so the runner / caller knows it's transport
                if is_proxy and not isinstance(ex, ProxyError):
                    _mark_proxy_dead_by_wallet(wallet, f"{ex.__class__.__name__}: {str(ex)[:100]}")
                    raise ProxyError(str(ex)) from ex
                raise
            if is_take_more_time:
                # 60-90s pause. Once the first 429 lands, we've already spent
                # ~30s reading; another 60s safely crosses any threshold the
                # backend might use.
                delay = 60.0 + random.uniform(0, 30.0)
                warn(
                    f"quiz throttle (take more time): waiting {delay:.1f}s "
                    f"before retry {attempt}/{retries}",
                    source=source, wallet=wallet,
                )
            elif is_proxy:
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

def _merge_headers(session, extra: dict | None) -> dict:
    merged = dict(session.headers)
    if extra:
        merged.update(extra)
    merged.pop("Expect", None)
    return merged


def _handle_http_status(
    ctx: RunContext, method: str, url: str, status: int, text: str,
) -> None:
    debug(f"{method} {url} -> {status}", source="http", wallet=ctx.wallet.address)
    if status in _PROXY_STATUS_CODES:
        _mark_proxy_dead(ctx, f"HTTP {status}")
        raise ProxyError(f"{method} {url} -> {status} (proxy issue): {text[:200]}")
    if status >= 400:
        raise RuntimeError(f"{method} {url} {status}: {text[:300]}")


_JSON_UNSET: Any = object()


async def _request_json(session, ctx: RunContext, method: str,
                        url: str, *, json_body: Any = _JSON_UNSET,
                        headers: dict | None = None, **kw) -> Any:
    from services.http_session import IopnHttpSession, parse_json_response

    if isinstance(session, IopnHttpSession):
        try:
            req_kw: dict[str, Any] = {"headers": headers}
            if json_body is not _JSON_UNSET:
                req_kw["json_body"] = json_body
            status, text = await session.request(method, url, **req_kw)
            _handle_http_status(ctx, method, url, status, text)
            return parse_json_response(text)
        except ProxyError:
            raise
        except RuntimeError:
            # Application-level HTTP errors (4xx/5xx from IOPN) — not proxy faults.
            raise
        except Exception as ex:
            if ctx.proxy:
                _mark_proxy_dead(ctx, f"curl: {ex}")
                raise ProxyError(f"{method} {url} via proxy failed: {ex}") from ex
            raise

    proxy = http_proxy_arg(ctx)
    merged = _merge_headers(session, headers)
    if json_body is not None:
        merged.setdefault("Content-Type", "application/json")

    try:
        async with session.request(method, url, json=json_body, headers=merged,
                                   proxy=proxy, **kw) as resp:
            text = await resp.text()
            _handle_http_status(ctx, method, url, resp.status, text)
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
        if ctx.proxy:
            _mark_proxy_dead(ctx, f"connector: {ex}")
            raise ProxyError(f"connector via proxy failed: {ex}") from ex
        raise
    except asyncio.TimeoutError:
        raise RuntimeError(f"{method} {url} timeout")


async def get_json(session, ctx: RunContext,
                   url: str, *, headers: dict | None = None, **kw) -> Any:
    return await _request_json(session, ctx, "GET", url,
                               headers=headers, **kw)


async def post_json(session, ctx: RunContext,
                    url: str, payload: dict | None = None, *,
                    headers: dict | None = None, **kw) -> Any:
    return await _request_json(session, ctx, "POST", url,
                               json_body=(payload or {}),
                               headers=headers, **kw)


async def post_form(session, ctx: RunContext,
                    url: str, payload: dict | None = None, *,
                    headers: dict | None = None, **kw) -> Any:
    """POST application/x-www-form-urlencoded and parse JSON when possible."""
    from services.http_session import IopnHttpSession, parse_json_response

    if isinstance(session, IopnHttpSession):
        merged = _merge_headers(session, headers)
        merged.setdefault("Content-Type", "application/x-www-form-urlencoded")
        try:
            status, text = await session.request(
                "POST", url, headers=merged, form_data=(payload or {}),
            )
            _handle_http_status(ctx, "POST", url, status, text)
            return parse_json_response(text)
        except ProxyError:
            raise
        except RuntimeError:
            raise
        except Exception as ex:
            if ctx.proxy:
                _mark_proxy_dead(ctx, f"curl: {ex}")
                raise ProxyError(f"POST {url} via proxy failed: {ex}") from ex
            raise

    proxy = http_proxy_arg(ctx)
    merged = _merge_headers(session, headers)
    merged.setdefault("Content-Type", "application/x-www-form-urlencoded")

    try:
        async with session.post(url, data=(payload or {}), headers=merged,
                                proxy=proxy, **kw) as resp:
            text = await resp.text()
            _handle_http_status(ctx, "POST", url, resp.status, text)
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
        if ctx.proxy:
            _mark_proxy_dead(ctx, f"connector: {ex}")
            raise ProxyError(f"connector via proxy failed: {ex}") from ex
        raise
    except asyncio.TimeoutError:
        raise RuntimeError(f"POST {url} timeout")


async def post_empty_json(session, ctx: RunContext,
                          url: str, *, headers: dict | None = None,
                          **kw) -> Any:
    """POST with Content-Type: application/json and a truly empty body.

    The achievements claim endpoint in the dApp sends exactly this shape:
    Content-Length: 0, Content-Type: application/json. Sending `{}` also tends
    to work, but matching HAR avoids backend edge cases.
    """
    merged = dict(headers or {})
    merged.setdefault("Content-Type", "application/json")
    return await _request_json(session, ctx, "POST", url,
                               json_body=None, headers=merged, **kw)
