"""Logging helpers: persist to DB and emit a Qt signal for live Logs tab."""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Callable

from .db import get_session
from .models import LogEntry

_gui_sinks: list[Callable[[str, str, str, str, str], None]] = []

_root = logging.getLogger("iopn")
_root.setLevel(logging.DEBUG)
if not _root.handlers:
    h = logging.StreamHandler()
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)-5s %(name)s: %(message)s"))
    _root.addHandler(h)


def register_gui_sink(fn: Callable[[str, str, str, str, str], None]) -> None:
    """Register callback(ts, level, source, wallet, message) for live GUI log display."""
    _gui_sinks.append(fn)


def log(level: str, message: str, *, source: str = "app", wallet: str = "") -> None:
    level = level.upper()
    ts = datetime.utcnow().isoformat(timespec="seconds") + "Z"
    _root.log(getattr(logging, level, logging.INFO), f"[{source}] {wallet} {message}")
    for fn in _gui_sinks:
        try:
            fn(ts, level, source, wallet, message)
        except Exception:
            pass
    try:
        with get_session() as s:
            s.add(LogEntry(level=level, source=source, wallet_address=wallet, message=message))
    except Exception:
        pass


def info(msg: str, **kw) -> None: log("INFO", msg, **kw)
def warn(msg: str, **kw) -> None: log("WARN", msg, **kw)
def error(msg: str, **kw) -> None: log("ERROR", msg, **kw)
def debug(msg: str, **kw) -> None: log("DEBUG", msg, **kw)
