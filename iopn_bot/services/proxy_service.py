"""Proxy management: import (multiple formats), health check, 1:1 binding to wallets.

Supported input formats (one per line):
  - type://user:pass@host:port              e.g. socks5://u:p@1.2.3.4:1080
  - type://host:port                        e.g. http://1.2.3.4:8080
  - host:port:user:pass                     (type defaults to http)
  - host:port                               (type defaults to http)
  - user:pass@host:port                     (type defaults to http)
"""
from __future__ import annotations

import asyncio
import re
import threading
from datetime import datetime
from urllib.parse import urlparse

import aiohttp
from aiohttp_socks import ProxyConnector
from sqlalchemy import select

from core.config import IP_CHECK_URL, settings
from core.crypto import decrypt, encrypt
from core.db import get_session
from core.logger import debug, info
from core.models import Account, Proxy, Wallet


_VALID_TYPES = {"http", "https", "socks4", "socks5"}

# SQLite proxy binding is not safe under concurrent wallet workers without a lock.
_proxy_db_lock = threading.Lock()


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

def parse_line(line: str) -> tuple[str, str, int, str, str] | None:
    """Return (type, host, port, user, pass) or None if unparsable."""
    raw = (line or "").strip()
    if not raw or raw.startswith("#"):
        return None

    # scheme URL
    if "://" in raw:
        try:
            u = urlparse(raw)
        except Exception:
            return None
        scheme = (u.scheme or "http").lower()
        if scheme not in _VALID_TYPES:
            return None
        host = u.hostname or ""; port = u.port or 0
        user = u.username or ""; pw = u.password or ""
        if not host or not port:
            return None
        return scheme, host, port, user, pw

    # user:pass@host:port (no scheme)
    if "@" in raw:
        try:
            creds, hp = raw.split("@", 1)
            user, pw = creds.split(":", 1)
            host, port_s = hp.split(":", 1)
            return "http", host, int(port_s), user, pw
        except Exception:
            return None

    # host:port:user:pass OR host:port
    parts = raw.split(":")
    try:
        if len(parts) == 4:
            host, port_s, user, pw = parts
            return "http", host, int(port_s), user, pw
        if len(parts) == 2:
            host, port_s = parts
            return "http", host, int(port_s), "", ""
    except Exception:
        return None
    return None


def build_url(p: Proxy, password_plain: str = "") -> str:
    """Return aiohttp/aiohttp-socks friendly URL."""
    userinfo = ""
    if p.username:
        userinfo = f"{p.username}:{password_plain}@" if password_plain else f"{p.username}@"
    return f"{p.type}://{userinfo}{p.host}:{p.port}"


def build_url_from_row(p: Proxy) -> str:
    """Decrypt password and build URL for HTTP client."""
    pw_plain = ""
    if p.password_enc and settings.master_password:
        try:
            pw_plain = decrypt(p.password_enc, settings.master_password)
        except Exception:
            pw_plain = ""
    return build_url(p, pw_plain)


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------

def import_lines(lines: list[str]) -> dict:
    """Insert new proxies into DB (deduped by host+port+user)."""
    pw_master = settings.master_password
    if not pw_master:
        raise RuntimeError("Master password not set")

    added = 0; skipped = 0; bad: list[str] = []
    with get_session() as s:
        existing = {
            (p.host, p.port, p.username)
            for p in s.execute(select(Proxy)).scalars().all()
        }
        for line in lines:
            parsed = parse_line(line)
            if not parsed:
                if line.strip(): bad.append(line[:80])
                continue
            type_, host, port, user, password = parsed
            key = (host, port, user)
            if key in existing:
                skipped += 1; continue
            s.add(Proxy(
                type=type_, host=host, port=port,
                username=user,
                password_enc=encrypt(password, pw_master) if password else "",
                status="unknown",
            ))
            existing.add(key)
            added += 1
    info(f"Import proxies: added={added}, skipped={skipped}, bad={len(bad)}", source="proxy")
    return {"added": added, "skipped": skipped, "bad": bad}


def delete_proxies(ids: list[int]) -> int:
    if not ids: return 0
    with get_session() as s:
        for r in s.execute(select(Proxy).where(Proxy.id.in_(ids))).scalars().all():
            s.delete(r)
    return len(ids)


def delete_dead_proxies() -> int:
    with get_session() as s:
        rows = s.execute(select(Proxy).where(Proxy.status == "dead")).scalars().all()
        for r in rows:
            s.delete(r)
        return len(rows)


# ---------------------------------------------------------------------------
# Health check
# ---------------------------------------------------------------------------

async def _check_one(proxy_id: int, url: str, timeout: int = 20) -> tuple[int, bool, str]:
    """Returns (proxy_id, ok, external_ip_or_err)."""
    try:
        if url.startswith("socks"):
            connector = ProxyConnector.from_url(url)
            session_kwargs = {"connector": connector}
            proxy_arg = None
        else:
            session_kwargs = {}
            proxy_arg = url

        timeout_obj = aiohttp.ClientTimeout(total=timeout)
        async with aiohttp.ClientSession(timeout=timeout_obj, **session_kwargs) as sess:
            async with sess.get(IP_CHECK_URL, proxy=proxy_arg) as resp:
                if resp.status != 200:
                    return proxy_id, False, f"HTTP {resp.status}"
                data = await resp.json(content_type=None)
                ip = data.get("ip", "") if isinstance(data, dict) else ""
                return proxy_id, True, ip or "ok"
    except asyncio.TimeoutError:
        return proxy_id, False, "timeout"
    except Exception as ex:
        return proxy_id, False, f"{type(ex).__name__}: {str(ex)[:80]}"


async def check_all_async(ids: list[int] | None = None, concurrency: int = 20) -> dict:
    """Run health check against ipify over each proxy."""
    with get_session() as s:
        q = select(Proxy)
        if ids:
            q = q.where(Proxy.id.in_(ids))
        rows = s.execute(q).scalars().all()
        urls = {p.id: build_url_from_row(p) for p in rows}

    sem = asyncio.Semaphore(concurrency)

    async def _wrapped(pid: int, url: str):
        async with sem:
            return await _check_one(pid, url)

    tasks = [_wrapped(pid, url) for pid, url in urls.items()]
    results = await asyncio.gather(*tasks, return_exceptions=False)

    working = 0; dead = 0
    with get_session() as s:
        for pid, ok, payload in results:
            p = s.get(Proxy, pid)
            if not p:
                continue
            p.last_checked = datetime.utcnow()
            if ok:
                p.status = "working"; p.external_ip = payload; working += 1
            else:
                p.status = "dead"; p.external_ip = ""; dead += 1
            debug(f"proxy {p.host}:{p.port} {p.status} {payload}", source="proxy")

    info(f"Proxy check done: working={working}, dead={dead}", source="proxy")
    return {"working": working, "dead": dead, "total": len(urls)}


# ---------------------------------------------------------------------------
# Assignment 1:1 wallet <-> proxy
# ---------------------------------------------------------------------------

def assign_proxies_to_wallets(only_unassigned: bool = True,
                              include_unchecked: bool = True) -> int:
    """Bind each unassigned wallet to a free proxy (1:1). Returns count paired.

    By default also uses unchecked proxies (`status in {"working","unchecked"}`).
    Dead proxies are always skipped.
    """
    paired = 0
    with get_session() as s:
        q_w = select(Wallet)
        if only_unassigned:
            # wallets whose account has no proxy_id
            from core.models import Account as AccountRow
            from sqlalchemy import or_
            q_w = select(Wallet).join(AccountRow, AccountRow.wallet_id == Wallet.id, isouter=True).where(
                or_(AccountRow.proxy_id.is_(None), AccountRow.id.is_(None))
            )
        wallets = s.execute(q_w).scalars().all()

        taken_proxy_ids = {
            pid for (pid,) in s.execute(select(Proxy.assigned_wallet_id).where(Proxy.assigned_wallet_id.isnot(None))).all()
        }
        allowed_statuses = ["working"]
        if include_unchecked:
            allowed_statuses.extend(["unchecked", "unknown"])
        free_proxies = [
            p for p in s.execute(
                select(Proxy).where(Proxy.status.in_(allowed_statuses))
            ).scalars().all()
            if p.id not in taken_proxy_ids and p.assigned_wallet_id is None
        ]

        for w, p in zip(wallets, free_proxies):
            p.assigned_wallet_id = w.id
            # ensure account row exists and link it
            from core.models import Account as AccountRow
            acct = s.execute(select(AccountRow).where(AccountRow.wallet_id == w.id)).scalar_one_or_none()
            if not acct:
                from .wallet_service import random_user_agent
                acct = AccountRow(wallet_id=w.id, user_agent=random_user_agent())
                s.add(acct); s.flush()
            acct.proxy_id = p.id
            paired += 1
    info(f"Assigned proxies to {paired} wallets", source="proxy")
    return paired


def unassign_all() -> int:
    with get_session() as s:
        cnt = 0
        for p in s.execute(select(Proxy).where(Proxy.assigned_wallet_id.isnot(None))).scalars().all():
            p.assigned_wallet_id = None; cnt += 1
        from core.models import Account as AccountRow
        for a in s.execute(select(AccountRow).where(AccountRow.proxy_id.isnot(None))).scalars().all():
            a.proxy_id = None
        return cnt


def rotate_proxy_for_wallet(wallet_id: int, *, tried_proxy_ids: set[int] | None = None) -> int | None:
    """Swap wallet to another free alive/unknown proxy.

    Returns newly assigned proxy id, or None if no spare proxy is available.
    """
    tried = tried_proxy_ids or set()
    with _proxy_db_lock:
        with get_session() as s:
            acct = s.execute(select(Account).where(Account.wallet_id == wallet_id)).scalar_one_or_none()
            if not acct:
                return None

            current_id = acct.proxy_id
            # Drop every stale binding for this wallet before picking a new proxy.
            for row in s.execute(
                select(Proxy).where(Proxy.assigned_wallet_id == wallet_id)
            ).scalars():
                row.assigned_wallet_id = None
            if current_id:
                cur = s.get(Proxy, current_id)
                if cur:
                    cur.assigned_wallet_id = None

            # Flush clears before assigning — otherwise SQLite hits UNIQUE on
            # assigned_wallet_id when both UPDATEs land in one executemany batch.
            s.flush()

            candidates = s.execute(
                select(Proxy)
                .where(Proxy.status.in_(["working", "unknown", "unchecked"]))
                .order_by(Proxy.id.asc())
            ).scalars().all()

            for p in candidates:
                if p.id == current_id or p.id in tried or p.assigned_wallet_id is not None:
                    continue
                p.assigned_wallet_id = wallet_id
                acct.proxy_id = p.id
                return p.id
    return None
