"""Captcha solver: 2captcha / anti-captcha for SVG faucet captcha.

The faucet returns an SVG image with 6 distorted characters. We rasterize it
to PNG and send to the provider as image-text captcha.
"""
from __future__ import annotations

import asyncio
import base64
import io

import aiohttp

from core.config import settings
from core.logger import debug, error, info


class CaptchaError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# SVG -> PNG rasterization (no external binaries — use cairosvg if present, else Pillow fallback)
# ---------------------------------------------------------------------------

def _svg_to_png(svg_bytes: bytes) -> bytes:
    """Rasterize SVG -> PNG. We try resvg_py first (pure Rust binary, no native
    deps on Windows), then cairosvg (needs libcairo DLL, usually missing on
    Windows), and finally raise a loud error — 2captcha does NOT accept raw SVG,
    so silently falling through causes ERROR_IMAGE_TYPE_NOT_SUPPORTED.
    """
    last_err: Exception | None = None

    # 1) resvg_py — pure Rust binary, works out of the box on Windows
    try:
        import resvg_py  # type: ignore
        raw = resvg_py.svg_to_bytes(svg_string=svg_bytes.decode("utf-8"))
        png = bytes(raw)
        if png[:8] == b"\x89PNG\r\n\x1a\n":
            return png
        last_err = RuntimeError("resvg_py returned non-PNG bytes")
    except Exception as ex:  # noqa: BLE001
        last_err = ex

    # 2) cairosvg — only if native libcairo is installed (rare on Windows)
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


# ---------------------------------------------------------------------------
# Provider implementations
# ---------------------------------------------------------------------------

async def _solve_2captcha(session: aiohttp.ClientSession, api_key: str, png_b64: str) -> str:
    # IOPN faucet captcha: 6 chars, lowercase letters + digits (e.g. "b7qumf").
    # regsense=0  -> case-insensitive answer
    # numeric=4   -> both letters and numbers
    # min_len/max_len = 6 -> hard-lock length so workers don't guess 5 or 7
    async with session.post(
        "https://2captcha.com/in.php",
        data={"key": api_key, "method": "base64", "body": png_b64, "json": 1,
              "regsense": 0, "numeric": 4,
              "min_len": 6, "max_len": 6},
        timeout=aiohttp.ClientTimeout(total=30),
    ) as r:
        j = await r.json(content_type=None)
    if str(j.get("status")) != "1":
        raise CaptchaError(f"2captcha submit: {j}")
    req_id = j["request"]

    # poll
    for _ in range(40):
        await asyncio.sleep(5)
        async with session.get(
            f"https://2captcha.com/res.php?key={api_key}&action=get&id={req_id}&json=1",
            timeout=aiohttp.ClientTimeout(total=30),
        ) as r:
            j = await r.json(content_type=None)
        if str(j.get("status")) == "1":
            return j["request"]
        if j.get("request") and j["request"] != "CAPCHA_NOT_READY":
            raise CaptchaError(f"2captcha error: {j['request']}")
    raise CaptchaError("2captcha timeout")


async def _solve_anticaptcha(session: aiohttp.ClientSession, api_key: str, png_b64: str) -> str:
    async with session.post(
        "https://api.anti-captcha.com/createTask",
        json={
            "clientKey": api_key,
            "task": {"type": "ImageToTextTask", "body": png_b64,
                     "phrase": False, "case": False, "numeric": 0, "math": False,
                     "minLength": 6, "maxLength": 6},
        },
        timeout=aiohttp.ClientTimeout(total=30),
    ) as r:
        j = await r.json(content_type=None)
    if j.get("errorId"):
        raise CaptchaError(f"anticaptcha createTask: {j}")
    task_id = j["taskId"]

    for _ in range(40):
        await asyncio.sleep(5)
        async with session.post(
            "https://api.anti-captcha.com/getTaskResult",
            json={"clientKey": api_key, "taskId": task_id},
            timeout=aiohttp.ClientTimeout(total=30),
        ) as r:
            j = await r.json(content_type=None)
        if j.get("errorId"):
            raise CaptchaError(f"anticaptcha poll: {j}")
        if j.get("status") == "ready":
            return j.get("solution", {}).get("text") or ""
    raise CaptchaError("anticaptcha timeout")


# ---------------------------------------------------------------------------
# Public
# ---------------------------------------------------------------------------

async def solve_svg_captcha(svg_text: str) -> str:
    """Submit the SVG captcha to the configured provider and return plaintext answer."""
    api_key = settings.captcha_api_key
    if not api_key:
        raise CaptchaError("captcha API key not configured (Settings tab)")
    png = _svg_to_png(svg_text.encode("utf-8"))
    png_b64 = base64.b64encode(png).decode("ascii")
    debug(f"captcha: submitting {len(png)} bytes to {settings.captcha_provider}", source="captcha")

    async with aiohttp.ClientSession() as sess:
        if settings.captcha_provider == "anticaptcha":
            text = await _solve_anticaptcha(sess, api_key, png_b64)
        else:
            text = await _solve_2captcha(sess, api_key, png_b64)
    text = (text or "").strip()
    if not text:
        raise CaptchaError("empty captcha answer")
    info(f"captcha solved: {text}", source="captcha")
    return text
