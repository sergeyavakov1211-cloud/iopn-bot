"""Captcha solver: 2captcha / anti-captcha for SVG faucet captcha.

Provider API calls are routed through the wallet's residential proxy when
``captcha_via_proxy`` is enabled, and use Chrome TLS impersonation so the
captcha submission path matches the rest of the wallet's traffic profile.
"""
from __future__ import annotations

import asyncio
import base64
import json

from core.config import settings
from core.logger import debug, error, info
from services.http_session import curl_request_json, parse_json_response, tls_profile_from_fp


class CaptchaError(RuntimeError):
    pass


def _svg_to_png(svg_bytes: bytes) -> bytes:
    last_err: Exception | None = None
    try:
        import resvg_py  # type: ignore
        raw = resvg_py.svg_to_bytes(svg_string=svg_bytes.decode("utf-8"))
        png = bytes(raw)
        if png[:8] == b"\x89PNG\r\n\x1a\n":
            return png
        last_err = RuntimeError("resvg_py returned non-PNG bytes")
    except Exception as ex:  # noqa: BLE001
        last_err = ex
    try:
        import cairosvg  # type: ignore
        png = cairosvg.svg2png(bytestring=svg_bytes, output_width=600, output_height=200)
        if png and png[:8] == b"\x89PNG\r\n\x1a\n":
            return png
        last_err = RuntimeError("cairosvg returned non-PNG bytes")
    except Exception as ex:  # noqa: BLE001
        last_err = ex
    raise CaptchaError(
        f"SVG->PNG rasterizer unavailable: {last_err}. "
        f"Install a rasterizer with:  pip install resvg-py"
    )


def _proxy_for_captcha(proxy_url: str | None) -> str | None:
    if not getattr(settings, "captcha_via_proxy", True):
        return None
    return proxy_url


def _2captcha_proxy_fields(proxy_url: str | None) -> dict[str, str]:
    """Optional proxy hint for 2captcha (ties task metadata to wallet egress)."""
    if not proxy_url:
        return {}
    from urllib.parse import urlparse

    try:
        u = urlparse(proxy_url)
    except Exception:
        return {}
    if not u.hostname or not u.port:
        return {}
    ptype = (u.scheme or "http").lower()
    if ptype.startswith("socks"):
        ptype = "SOCKS5" if "5" in ptype else "SOCKS4"
    else:
        ptype = "HTTP"
    fields = {
        "proxy": f"{u.username}:{u.password}@{u.hostname}:{u.port}"
        if u.username else f"{u.hostname}:{u.port}",
        "proxytype": ptype,
    }
    return fields


async def _solve_2captcha(
    api_key: str,
    png_b64: str,
    *,
    proxy_url: str | None,
    impersonate: str,
) -> str:
    proxy_url = _proxy_for_captcha(proxy_url)
    submit_data = {
        "key": api_key,
        "method": "base64",
        "body": png_b64,
        "json": 1,
        "regsense": 0,
        "numeric": 4,
        "min_len": 6,
        "max_len": 6,
        **_2captcha_proxy_fields(proxy_url),
    }
    status, text = await curl_request_json(
        "POST",
        "https://2captcha.com/in.php",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        proxy_url=proxy_url,
        impersonate=impersonate,
        form_data=submit_data,
    )
    j = parse_json_response(text)
    if status >= 400 or str(j.get("status")) != "1":
        raise CaptchaError(f"2captcha submit ({status}): {j}")
    req_id = j["request"]

    for _ in range(40):
        await asyncio.sleep(5)
        status, text = await curl_request_json(
            "GET",
            f"https://2captcha.com/res.php?key={api_key}&action=get&id={req_id}&json=1",
            headers={},
            proxy_url=proxy_url,
            impersonate=impersonate,
        )
        j = parse_json_response(text)
        if str(j.get("status")) == "1":
            return j["request"]
        if j.get("request") and j["request"] != "CAPCHA_NOT_READY":
            raise CaptchaError(f"2captcha error: {j['request']}")
    raise CaptchaError("2captcha timeout")


def _anticaptcha_proxy_task(proxy_url: str | None) -> dict:
    if not proxy_url:
        return {}
    from urllib.parse import urlparse

    try:
        u = urlparse(proxy_url)
    except Exception:
        return {}
    if not u.hostname or not u.port:
        return {}
    ptype = (u.scheme or "http").upper()
    if ptype.startswith("SOCKS"):
        ptype = "socks5" if "5" in ptype.lower() else "socks4"
    else:
        ptype = "http"
    task: dict = {
        "proxyType": ptype,
        "proxyAddress": u.hostname,
        "proxyPort": u.port,
    }
    if u.username:
        task["proxyLogin"] = u.username
    if u.password:
        task["proxyPassword"] = u.password
    return task


async def _solve_anticaptcha(
    api_key: str,
    png_b64: str,
    *,
    proxy_url: str | None,
    impersonate: str,
) -> str:
    proxy_url = _proxy_for_captcha(proxy_url)
    task_body: dict = {
        "type": "ImageToTextTask",
        "body": png_b64,
        "phrase": False,
        "case": False,
        "numeric": 0,
        "math": False,
        "minLength": 6,
        "maxLength": 6,
    }
    task_body.update(_anticaptcha_proxy_task(proxy_url))

    status, text = await curl_request_json(
        "POST",
        "https://api.anti-captcha.com/createTask",
        headers={"Content-Type": "application/json"},
        proxy_url=proxy_url,
        impersonate=impersonate,
        json_body={"clientKey": api_key, "task": task_body},
    )
    j = parse_json_response(text)
    if status >= 400 or j.get("errorId"):
        raise CaptchaError(f"anticaptcha createTask ({status}): {j}")
    task_id = j["taskId"]

    for _ in range(40):
        await asyncio.sleep(5)
        status, text = await curl_request_json(
            "POST",
            "https://api.anti-captcha.com/getTaskResult",
            headers={"Content-Type": "application/json"},
            proxy_url=proxy_url,
            impersonate=impersonate,
            json_body={"clientKey": api_key, "taskId": task_id},
        )
        j = parse_json_response(text)
        if j.get("errorId"):
            raise CaptchaError(f"anticaptcha poll: {j}")
        if j.get("status") == "ready":
            return j.get("solution", {}).get("text") or ""
    raise CaptchaError("anticaptcha timeout")


async def solve_svg_captcha(
    svg_text: str,
    *,
    proxy_url: str | None = None,
    fingerprint: dict | None = None,
) -> str:
    """Submit SVG captcha to the configured provider; return plaintext answer."""
    api_key = settings.captcha_api_key
    if not api_key:
        raise CaptchaError("captcha API key not configured (Settings tab)")
    png = _svg_to_png(svg_text.encode("utf-8"))
    png_b64 = base64.b64encode(png).decode("ascii")
    impersonate = tls_profile_from_fp(fingerprint)
    via = "proxy+tls" if _proxy_for_captcha(proxy_url) else "tls-only"
    debug(
        f"captcha: submitting {len(png)} bytes to {settings.captcha_provider} ({via})",
        source="captcha",
    )

    if settings.captcha_provider == "anticaptcha":
        text = await _solve_anticaptcha(
            api_key, png_b64, proxy_url=proxy_url, impersonate=impersonate,
        )
    else:
        text = await _solve_2captcha(
            api_key, png_b64, proxy_url=proxy_url, impersonate=impersonate,
        )
    text = (text or "").strip()
    if not text:
        raise CaptchaError("empty captcha answer")
    info(f"captcha solved: {text}", source="captcha")
    return text
