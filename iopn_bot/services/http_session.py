"""Chrome TLS/JA3 impersonation for IOPN HTTP traffic (curl_cffi).

Each wallet's HTTP fingerprint (UA, Sec-CH-UA, Accept-Language) is paired
with a matching curl_cffi ``impersonate`` profile so TLS handshakes look
like real Chrome/Edge on Windows — not Python/aiohttp.
"""
from __future__ import annotations

import json
from typing import Any

from core.config import DEFAULT_TIMEOUT, settings
from core.logger import debug

_SENTINEL: Any = object()

_SUPPORTED_IMPERSONATE: set[str] | None = None


def _supported_impersonates() -> set[str]:
    global _SUPPORTED_IMPERSONATE
    if _SUPPORTED_IMPERSONATE is None:
        try:
            from curl_cffi.requests import BrowserType
            _SUPPORTED_IMPERSONATE = {b.value for b in BrowserType}
        except Exception:
            _SUPPORTED_IMPERSONATE = {"chrome120", "chrome123", "edge101"}
    return _SUPPORTED_IMPERSONATE


def _pick_impersonate(candidates: list[str], *, default: str = "chrome120") -> str:
    supported = _supported_impersonates()
    for cand in candidates:
        if cand in supported:
            return cand
    return default if default in supported else "chrome120"


def tls_profile_from_fp(fp: dict | None) -> str:
    """Map stored browser fingerprint -> curl_cffi impersonate string."""
    if fp and fp.get("tls_impersonate") in _supported_impersonates():
        return fp["tls_impersonate"]

    if not fp:
        return _pick_impersonate(["chrome120"])
    brand = (fp.get("ua_brand") or "Chrome").lower()
    try:
        ver = int(str(fp.get("ua_version") or "120"))
    except ValueError:
        ver = 120

    if brand == "edge":
        return _pick_impersonate([f"edge{ver}", "edge101", "edge99"])

    if brand == "safari":
        return _pick_impersonate(
            ["safari180", "safari170", "safari155", "safari153"],
        )

    # Chrome + Firefox (TLS via nearest Chrome profile)
    return _pick_impersonate(
        [f"chrome{ver}", f"chrome{ver - 1}", f"chrome{ver + 1}",
         "chrome120", "chrome123", "chrome131"],
    )


def _proxies(proxy_url: str | None) -> dict[str, str] | None:
    if not proxy_url:
        return None
    return {"http": proxy_url, "https": proxy_url}


class IopnHttpSession:
    """Async HTTP session backed by curl_cffi with Chrome TLS fingerprint."""

    def __init__(
        self,
        *,
        headers: dict[str, str],
        proxy_url: str | None,
        impersonate: str,
        cookies: dict[str, str] | None = None,
    ) -> None:
        self.headers = dict(headers)
        self._proxy_url = proxy_url
        self._impersonate = impersonate
        self._initial_cookies = dict(cookies or {})
        self._sess: Any = None

    async def __aenter__(self) -> IopnHttpSession:
        from curl_cffi.requests import AsyncSession

        self._sess = AsyncSession(
            impersonate=self._impersonate,
            proxies=_proxies(self._proxy_url),
            timeout=DEFAULT_TIMEOUT,
        )
        for name, value in self._initial_cookies.items():
            try:
                self._sess.cookies.set(name, value)
            except Exception:
                pass
        debug(
            f"TLS session: impersonate={self._impersonate} "
            f"proxy={'yes' if self._proxy_url else 'no'}",
            source="tls",
        )
        return self

    async def __aclose__(self) -> None:
        if self._sess is not None:
            await self._sess.close()
            self._sess = None

    async def __aexit__(self, *_exc: object) -> None:
        await self.__aclose__()

    def export_cookies(self) -> dict[str, str]:
        if not self._sess:
            return {}
        try:
            return {k: v for k, v in self._sess.cookies.items()}
        except Exception:
            return {}

    async def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        json_body: Any = _SENTINEL,
        form_data: dict | None = None,
        raw_data: bytes | str = "",
    ) -> tuple[int, str]:
        """Return (status_code, response_text)."""
        if self._sess is None:
            raise RuntimeError("IopnHttpSession used outside async context")

        merged = dict(self.headers)
        if headers:
            merged.update(headers)
        merged.pop("Expect", None)

        kwargs: dict[str, Any] = {"headers": merged, "allow_redirects": True}

        if json_body is not _SENTINEL:
            if json_body is None:
                merged.setdefault("Content-Type", "application/json")
                kwargs["data"] = b""
            else:
                kwargs["json"] = json_body
        elif form_data is not None:
            kwargs["data"] = form_data
        elif raw_data:
            kwargs["data"] = raw_data

        resp = await self._sess.request(method.upper(), url, **kwargs)
        text = resp.text if resp.text is not None else ""
        return int(resp.status_code), text


async def curl_request_json(
    method: str,
    url: str,
    *,
    headers: dict[str, str],
    proxy_url: str | None,
    impersonate: str,
    json_body: Any = _SENTINEL,
    form_data: dict | None = None,
    raw_data: bytes | str = "",
) -> tuple[int, str]:
    """One-shot curl_cffi request (used by captcha provider API calls)."""
    from curl_cffi.requests import AsyncSession

    merged = dict(headers)
    merged.pop("Expect", None)
    kwargs: dict[str, Any] = {
        "headers": merged,
        "allow_redirects": True,
        "timeout": DEFAULT_TIMEOUT,
    }
    if json_body is not _SENTINEL:
        if json_body is None:
            merged.setdefault("Content-Type", "application/json")
            kwargs["data"] = b""
        else:
            kwargs["json"] = json_body
    elif form_data is not None:
        kwargs["data"] = form_data
    elif raw_data:
        kwargs["data"] = raw_data

    async with AsyncSession(
        impersonate=impersonate,
        proxies=_proxies(proxy_url if settings.captcha_via_proxy else None),
        timeout=DEFAULT_TIMEOUT,
    ) as sess:
        resp = await sess.request(method.upper(), url, **kwargs)
        return int(resp.status_code), resp.text or ""


def parse_json_response(text: str) -> Any:
    if not text:
        return {}
    try:
        return json.loads(text)
    except Exception:
        return {"_raw": text}
