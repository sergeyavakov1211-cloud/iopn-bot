"""Light-weight Telegram notifier (no aiogram dep — plain HTTP to Bot API).

Supports:
  * HTML or MarkdownV2 parse modes
  * optional proxy (HTTP/HTTPS/SOCKS5) — so notifications can route through
    the same proxy pool used by the wallets, avoiding `api.telegram.org`
    being blocked on the host network
"""
from __future__ import annotations

import asyncio
from typing import Any

import aiohttp
from aiohttp_socks import ProxyConnector

from core.config import settings
from core.logger import debug


# Characters that MUST be escaped for Telegram MarkdownV2.
# See https://core.telegram.org/bots/api#markdownv2-style
_MDV2_SPECIALS = r"_*[]()~`>#+-=|{}.!\\"


def escape_markdown_v2(text: str) -> str:
    """Escape special characters for Telegram MarkdownV2 parse mode."""
    if not text:
        return ""
    out_chars: list[str] = []
    for ch in text:
        if ch in _MDV2_SPECIALS:
            out_chars.append("\\")
        out_chars.append(ch)
    return "".join(out_chars)


def _build_connector(proxy_url: str | None):
    """Return an aiohttp connector honouring the given proxy URL (if any).

    For SOCKS we need `aiohttp_socks.ProxyConnector`; for HTTP/HTTPS proxies
    aiohttp can handle them natively via the `proxy=` argument on the request,
    so we return `None` here and pass the URL through later.
    """
    if not proxy_url:
        return None, None
    url = proxy_url.strip()
    low = url.lower()
    if low.startswith("socks4") or low.startswith("socks5"):
        try:
            return ProxyConnector.from_url(url), None
        except Exception as ex:
            debug(f"telegram: bad socks url {url}: {ex}", source="telegram")
            return None, None
    # http / https proxy — aiohttp supports it natively via `proxy=...`
    return None, url


async def notify_async(
    text: str,
    *,
    parse_mode: str = "HTML",
    proxy: str | None = None,
) -> None:
    """Send a message to the configured Telegram chat.

    Silently no-ops if token or chat id are missing. Never raises — network
    issues are logged at debug level so one broken notification cannot kill
    a wallet run.
    """
    token = settings.telegram_bot_token
    chat_id = settings.telegram_chat_id
    if not token or not chat_id:
        return

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload: dict[str, Any] = {
        "chat_id": chat_id,
        "text": text[:4000],
        "disable_web_page_preview": True,
    }
    if parse_mode:
        payload["parse_mode"] = parse_mode

    connector, http_proxy = _build_connector(proxy)
    try:
        async with aiohttp.ClientSession(
            connector=connector,
            timeout=aiohttp.ClientTimeout(total=20),
        ) as s:
            async with s.post(url, json=payload, proxy=http_proxy) as resp:
                if resp.status == 400 and parse_mode:
                    # Most 400s we see are MarkdownV2 escape mistakes. Retry
                    # once in plain text so the notification still arrives.
                    body = await resp.text()
                    debug(f"telegram 400 (parse_mode={parse_mode}) — retrying "
                          f"plain: {body[:200]}", source="telegram")
                    plain = {
                        "chat_id": chat_id,
                        "text": text[:4000],
                        "disable_web_page_preview": True,
                    }
                    async with s.post(url, json=plain, proxy=http_proxy) as resp2:
                        if resp2.status >= 400:
                            body2 = await resp2.text()
                            debug(f"telegram plain retry {resp2.status}: {body2[:300]}",
                                  source="telegram")
                elif resp.status >= 400:
                    body = await resp.text()
                    debug(f"telegram notify {resp.status}: {body[:300]}",
                          source="telegram")
    except Exception as ex:
        debug(f"telegram notify failed: {ex}", source="telegram")


def notify(text: str, *, parse_mode: str = "HTML", proxy: str | None = None) -> None:
    """Fire-and-forget notification. Safe to call from any thread."""
    try:
        loop = asyncio.get_event_loop()
        if loop.is_running():
            asyncio.create_task(notify_async(text, parse_mode=parse_mode, proxy=proxy))
            return
    except RuntimeError:
        pass
    try:
        asyncio.run(notify_async(text, parse_mode=parse_mode, proxy=proxy))
    except Exception:
        pass
