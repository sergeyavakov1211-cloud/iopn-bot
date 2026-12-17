"""Logging helpers: persist to DB and emit a Qt signal for live Logs tab.

Notes on performance
--------------------
`log()` is called from every HTTP request, every retry, every quiz step.
Under a real load of 150+ wallets that's thousands of calls per minute.
Any sync DB write on the event-loop thread freezes Qt for multiple seconds.

To keep the GUI responsive we:
* Push every log line into a bounded in-memory queue.
* A dedicated daemon thread drains the queue in batches and flushes them to
  SQLite with a single session per batch.
* DEBUG-level messages are written to the file/console handler only — never
  persisted to the DB. (At 150 wallets the DEBUG stream is ~95 % of all log
  volume and nobody reads it from the DB anyway.)
* GUI sinks receive EVERY line (they have their own coalescing / filtering).
"""
from __future__ import annotations

import logging
import queue
import threading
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


# ---------------------------------------------------------------------------
# Background DB-writer
# ---------------------------------------------------------------------------

# Bounded so a runaway logger can never eat all memory. When full we silently
# drop DEBUG entries first (GUI still receives them). INFO+ entries at queue-
# full fall back to an in-thread write so they're never lost.
_DB_QUEUE: "queue.Queue[tuple[str, str, str, str]]" = queue.Queue(maxsize=10_000)


def _db_worker() -> None:
    """Drain the queue and write log batches to SQLite.

    Batching matters: each `with get_session()` opens a transaction. Doing it
    per-message at 200+ msg/s is a hot lock. 50 lines per batch is empirically
    plenty for 150 wallets running in parallel.
    """
    while True:
        try:
            first = _DB_QUEUE.get()
        except Exception:
            continue
        batch: list[tuple[str, str, str, str]] = [first]
        # opportunistically drain whatever is already queued up, up to 50
        for _ in range(49):
            try:
                batch.append(_DB_QUEUE.get_nowait())
            except queue.Empty:
                break
        try:
            with get_session() as s:
                for level, source, wallet, message in batch:
                    s.add(LogEntry(
                        level=level, source=source,
                        wallet_address=wallet, message=message,
                    ))
        except Exception:
            # DB is best-effort; GUI/console already have the line
            pass


def _start_db_worker_once() -> None:
    global _db_worker_started
    if _db_worker_started:
        return
    t = threading.Thread(
        target=_db_worker, name="iopn-log-writer", daemon=True,
    )
    t.start()
    _db_worker_started = True


_db_worker_started = False
_start_db_worker_once()


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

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
    # DEBUG never hits the DB — it's high-volume and rarely queried.
    if level == "DEBUG":
        return
    try:
        _DB_QUEUE.put_nowait((level, source, wallet, message))
    except queue.Full:
        # Queue full: do a best-effort direct write so we don't lose real
        # INFO/WARN/ERROR. Expected to be extremely rare in practice.
        try:
            with get_session() as s:
                s.add(LogEntry(
                    level=level, source=source,
                    wallet_address=wallet, message=message,
                ))
        except Exception:
            pass


def info(msg: str, **kw) -> None: log("INFO", msg, **kw)
def warn(msg: str, **kw) -> None: log("WARN", msg, **kw)
def error(msg: str, **kw) -> None: log("ERROR", msg, **kw)
def debug(msg: str, **kw) -> None: log("DEBUG", msg, **kw)
