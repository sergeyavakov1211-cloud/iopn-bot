"""GitHub OAuth linking for faucet.iopn.tech (browser automation)."""
from __future__ import annotations

import asyncio
import re
from urllib.parse import parse_qs, urlparse

from core.config import FAUCET_BASE, settings
from core.logger import debug, info, warn
from services.github_account_service import (
    get_github_for_wallet,
    mark_github_error,
    mark_github_linked,
)

from modules.base import RunContext, build_session, get_json, get_proxy_url


async def fetch_github_status(session, ctx: RunContext) -> dict:
    addr = ctx.wallet.address
    url = f"{FAUCET_BASE}/auth/github/status?wallet={addr}"
    data = await get_json(session, ctx, url)
    return data if isinstance(data, dict) else {}


async def fetch_github_eligibility(session, ctx: RunContext) -> dict:
    addr = ctx.wallet.address
    url = f"{FAUCET_BASE}/auth/github/eligibility?wallet={addr}"
    try:
        data = await get_json(session, ctx, url)
        return data if isinstance(data, dict) else {}
    except Exception as ex:
        return {"error": str(ex)}


def _playwright_proxy(proxy_url: str | None) -> dict | None:
    if not proxy_url:
        return None
    u = urlparse(proxy_url)
    if not u.hostname or not u.port:
        return None
    scheme = (u.scheme or "http").lower()
    if scheme.startswith("socks"):
        server = f"socks5://{u.hostname}:{u.port}"
    else:
        server = f"http://{u.hostname}:{u.port}"
    out: dict = {"server": server}
    if u.username:
        out["username"] = u.username
        out["password"] = u.password or ""
    return out


async def _run_oauth_browser(
    *,
    wallet_address: str,
    login: str,
    password: str,
    proxy_url: str | None,
) -> dict:
    """Drive GitHub OAuth in Chromium; return parsed callback query params."""
    from playwright.async_api import async_playwright

    start_url = f"{FAUCET_BASE}/auth/github/start?wallet={wallet_address}"
    headless = getattr(settings, "github_link_headless", True)
    timeout_ms = int(getattr(settings, "github_link_timeout_sec", 120)) * 1000

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=headless)
        try:
            ctx_kwargs: dict = {
                "viewport": {"width": 1280, "height": 800},
                "locale": "en-US",
            }
            px = _playwright_proxy(proxy_url)
            if px:
                ctx_kwargs["proxy"] = px
            context = await browser.new_context(**ctx_kwargs)
            page = await context.new_page()
            debug(f"github oauth: opening {start_url}", source="github")

            await page.goto(start_url, wait_until="domcontentloaded", timeout=timeout_ms)

            # GitHub credential form (skip if already on authorize page).
            if await page.locator("#login_field").count():
                await page.fill("#login_field", login)
                await page.fill("#password", password)
                await page.click('input[name="commit"], input[type="submit"]')
                await page.wait_for_load_state("domcontentloaded", timeout=timeout_ms)

            if await page.locator("#otp, input[name='otp']").count():
                raise RuntimeError("GitHub 2FA is enabled — use accounts without 2FA")

            err_box = page.locator(".flash-error, .js-flash-alert")
            if await err_box.count():
                txt = (await err_box.first.inner_text()).strip()
                if txt and "incorrect" in txt.lower():
                    raise RuntimeError(f"GitHub login failed: {txt[:200]}")

            if "/oauth/authorize" in page.url:
                authorize = page.locator(
                    '#oauth_authorize_btn, button[name="authorize"], '
                    'button:has-text("Authorize")'
                )
                if await authorize.count():
                    await authorize.first.click()
                    await page.wait_for_load_state("domcontentloaded", timeout=timeout_ms)

            await page.wait_for_url(re.compile(r"faucet\.iopn\.tech"), timeout=timeout_ms)
            final_url = page.url
            qs = parse_qs(urlparse(final_url).query)
            flat = {k: (v[0] if v else "") for k, v in qs.items()}
            debug(f"github oauth callback: {flat}", source="github")
            return flat
        finally:
            await browser.close()


async def link_github_for_wallet(ctx: RunContext) -> dict:
    """Link the wallet's assigned GitHub account via faucet OAuth."""
    addr = ctx.wallet.address

    async with build_session(ctx, referer=f"{FAUCET_BASE}/") as session:
        status = await fetch_github_status(session, ctx)
        if status.get("linked"):
            login = status.get("login", "")
            info(f"github already linked: {login}", source="github", wallet=addr)
            mark_github_linked(ctx.wallet.id, login=login,
                                 github_id=str(status.get("githubId", "")))
            return {
                "skipped": True,
                "reason": "already_linked",
                "login": login,
                "github_id": status.get("githubId"),
            }

    creds = get_github_for_wallet(ctx.wallet.id)
    if not creds:
        return {
            "skipped": True,
            "reason": "no_github_account",
            "detail": "Import github_accounts.txt and bind 1:1 to wallets",
        }

    login, password = creds
    proxy_url = get_proxy_url(ctx)
    info(f"github oauth start for {login}", source="github", wallet=addr)

    try:
        callback = await _run_oauth_browser(
            wallet_address=addr,
            login=login,
            password=password,
            proxy_url=proxy_url,
        )
    except Exception as ex:
        mark_github_error(ctx.wallet.id, str(ex))
        raise RuntimeError(f"GitHub OAuth failed: {ex}") from ex

    if callback.get("github") != "linked":
        err = callback.get("error") or callback.get("github") or "unknown"
        mark_github_error(ctx.wallet.id, str(err))
        raise RuntimeError(f"GitHub link rejected: {err}")

    gh_login = callback.get("login") or login

    # Poll status + eligibility (frontend polls up to ~60s).
    async with build_session(ctx, referer=f"{FAUCET_BASE}/") as session:
        linked = False
        for attempt in range(15):
            status = await fetch_github_status(session, ctx)
            if status.get("linked"):
                linked = True
                gh_login = status.get("login") or gh_login
                break
            await asyncio.sleep(2.0)

        if not linked:
            mark_github_error(ctx.wallet.id, "status still unlinked after OAuth")
            raise RuntimeError("GitHub OAuth finished but wallet status is still unlinked")

        eligibility = await fetch_github_eligibility(session, ctx)
        if eligibility.get("eligible") is False:
            reasons = eligibility.get("reasons") or [eligibility.get("reason", "ineligible")]
            mark_github_error(ctx.wallet.id, str(reasons))
            raise RuntimeError(f"GitHub account ineligible: {reasons}")

    mark_github_linked(
        ctx.wallet.id,
        login=gh_login,
        github_id=str(status.get("githubId", "")),
    )
    info(f"github linked: {gh_login}", source="github", wallet=addr)
    return {
        "login": gh_login,
        "github_id": status.get("githubId"),
        "eligible": eligibility.get("eligible", True),
    }
