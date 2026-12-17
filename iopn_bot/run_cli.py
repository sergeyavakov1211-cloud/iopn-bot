#!/usr/bin/env python3
"""Headless batch runner — no GUI.

Usage (PowerShell):
  $env:MASTER_PASSWORD = "your-master-password"
  python run_cli.py --bootstrap --workers 3

Environment:
  MASTER_PASSWORD   required (unless already in session via GUI once)
  CAPTCHA_API_KEY   optional, for faucet
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

try:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
except Exception:
    pass

from core.config import settings
from core.db import get_session, init_db
from core.logger import info, error
from core.models import Wallet
from runner.scheduler import Runner
from services.bootstrap_service import bootstrap_from_files
from services.settings_store import load_settings
from sqlalchemy import select


QUIZ_LESSONS = [f"week1-lesson{i}" for i in range(1, 13)]

DEFAULT_TASKS = (
    ["github:link", "faucet", "auth"]
    + [f"quiz:{lid}" for lid in QUIZ_LESSONS]
    + ["achievements", "swap:opn"]
)


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="IOPN bot headless runner")
    p.add_argument("--bootstrap", action="store_true",
                     help="Import wallets.txt, proxies.txt, HARs, bind 1:1")
    p.add_argument("--workers", type=int, default=0,
                     help="Parallel wallets (0 = use settings.json)")
    p.add_argument("--limit", type=int, default=0,
                     help="Only first N wallets (0 = all)")
    p.add_argument("--offset", type=int, default=0,
                     help="Skip first N wallets")
    p.add_argument("--tasks", type=str, default="",
                     help="Comma-separated tasks (default: full pipeline)")
    p.add_argument("--no-active-hours", action="store_true",
                     help="Disable Belgrade active-hours gate")
    p.add_argument("--no-telegram", action="store_true",
                     help="Disable per-wallet Telegram notifications")
    p.add_argument("--require-proxy", action="store_true",
                     help="Only wallets with bound proxy")
    p.add_argument("--password-file", type=str, default="",
                     help="Read master password from file (first line)")
    return p.parse_args()


def _resolve_password(args: argparse.Namespace) -> str:
    pw = os.environ.get("MASTER_PASSWORD", "").strip()
    if pw:
        return pw
    path = (args.password_file or "").strip()
    if not path:
        default = ROOT / "master.txt"
        if default.exists():
            path = str(default)
    if path and Path(path).exists():
        return Path(path).read_text(encoding="utf-8").strip().splitlines()[0]
    return ""


def _wallet_ids(*, limit: int, offset: int, require_proxy: bool) -> list[int]:
    with get_session() as s:
        q = select(Wallet.id).where(Wallet.status == "active").order_by(Wallet.id)
        rows = [r[0] for r in s.execute(q).all()]
    if offset:
        rows = rows[offset:]
    if limit:
        rows = rows[:limit]
    if require_proxy:
        from core.models import Account
        with get_session() as s:
            ok = set()
            for wid in rows:
                acc = s.execute(
                    select(Account).where(Account.wallet_id == wid)
                ).scalar_one_or_none()
                if acc and acc.proxy_id:
                    ok.add(wid)
        rows = [w for w in rows if w in ok]
    return rows


async def _main() -> int:
    args = _parse_args()
    init_db()
    load_settings()

    pw = _resolve_password(args)
    if not pw:
        error(
            "Master password required: set MASTER_PASSWORD, --password-file, "
            "or create master.txt in project root",
            source="cli",
        )
        return 1
    settings.master_password = pw
    settings.notify_per_task = not args.no_telegram
    if args.no_active_hours:
        settings.active_hours_enabled = False

    if args.bootstrap:
        info("Bootstrapping wallets.txt + proxies.txt + HARs…", source="cli")
        rep = bootstrap_from_files(auto_bind=True, auto_import_hars=True)
        info(rep.summary(), source="cli")

    workers = args.workers or settings.concurrent_workers or 3
    tasks = [t.strip() for t in args.tasks.split(",") if t.strip()] or list(DEFAULT_TASKS)
    wallet_ids = _wallet_ids(
        limit=args.limit, offset=args.offset, require_proxy=args.require_proxy,
    )
    if not wallet_ids:
        error("No wallets to run (import wallets.txt first with --bootstrap)",
              source="cli")
        return 1

    info(
        f"Starting: {len(wallet_ids)} wallets, {len(tasks)} tasks, "
        f"{workers} workers",
        source="cli",
    )
    info(f"Tasks: {', '.join(tasks)}", source="cli")

    runner = Runner()

    def _on_update(state) -> None:
        if state.done and state.done % max(1, state.total // 20 or 1) == 0:
            info(
                f"progress {state.done}/{state.total} "
                f"ok={state.ok} fail={state.fail} skip={state.skipped}",
                source="cli",
            )

    runner.on_update = _on_update
    await runner.run(
        wallet_ids,
        tasks,
        concurrency=workers,
    )
    info(
        f"Finished: ok={runner.state.ok} fail={runner.state.fail} "
        f"skip={runner.state.skipped}",
        source="cli",
    )
    return 0 if runner.state.fail == 0 else 2


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main()))
