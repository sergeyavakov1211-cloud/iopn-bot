"""Async runner: executes a batch of (account, task) jobs with concurrency limit,
human-like delays, progress callbacks and Telegram summary.
"""
from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Awaitable, Callable

from sqlalchemy import select

from core.config import settings
from core.db import get_session
from core.logger import error, info, warn
from core.models import Account, Proxy, TaskRun, Wallet
from modules.achievements import run_achievements_claim
from modules.auth import run_auth
from modules.base import ProxyError, RunContext, human_delay
from modules.faucet import run_faucet
from modules.github_link import run_github_link
from modules.learn_quiz import run_quiz
from modules.onchaingm import run_onchaingm_opn
from modules.opnswap import run_opnswap
from modules.zns import run_zns_opn
from services.anticluster import wait_for_active_hours, wallet_stagger_extra
from services.proxy_service import rotate_proxy_for_wallet
from services.proxy_service import build_url_from_row
from services.telegram_service import escape_markdown_v2, notify_async


# ---------------------------------------------------------------------------
# Progress / status types
# ---------------------------------------------------------------------------

@dataclass
class JobStatus:
    wallet_id: int
    address: str
    task: str
    status: str = "pending"  # pending | running | ok | fail | skip
    detail: str = ""
    started_at: datetime | None = None
    finished_at: datetime | None = None


@dataclass
class RunnerState:
    jobs: list[JobStatus] = field(default_factory=list)
    total: int = 0
    done: int = 0
    ok: int = 0
    fail: int = 0
    skipped: int = 0
    running: bool = False
    cancelled: bool = False
    started_at: datetime | None = None

    @property
    def progress(self) -> float:
        return (self.done / self.total * 100) if self.total else 0.0


# ---------------------------------------------------------------------------
# Task dispatcher
# ---------------------------------------------------------------------------

async def _dispatch(ctx: RunContext, task: str) -> dict:
    if task == "github:link":
        return await run_github_link(ctx)
    if task == "faucet":
        return await run_faucet(ctx)
    if task == "auth":
        return await run_auth(ctx)
    if task == "achievements":
        return await run_achievements_claim(ctx)
    if task == "zns:opn":
        return await run_zns_opn(ctx)
    if task == "onchaingm:opn":
        return await run_onchaingm_opn(ctx)
    if task == "swap:opn":
        return await run_opnswap(ctx)
    if task.startswith("quiz:"):
        lesson_id = task.split(":", 1)[1]
        return await run_quiz(ctx, lesson_id)
    raise ValueError(f"unknown task: {task}")


# ---------------------------------------------------------------------------
# Context builder (must happen inside DB session, then detached)
# ---------------------------------------------------------------------------

def _build_context(wallet_id: int) -> RunContext | None:
    with get_session() as s:
        w = s.get(Wallet, wallet_id)
        if not w:
            return None
        acct = s.execute(
            select(Account).where(Account.wallet_id == wallet_id)
        ).scalar_one_or_none()
        if not acct:
            return None
        px = None
        if acct.proxy_id:
            px = s.get(Proxy, acct.proxy_id)
        # detach objects so they're usable outside the session
        s.expunge_all()
        return RunContext(
            wallet=w, account=acct, proxy=px,
            master_password=settings.master_password or "",
        )


# ---------------------------------------------------------------------------
# Main runner
# ---------------------------------------------------------------------------

class Runner:
    def __init__(self, on_update: Callable[[RunnerState], None] | None = None) -> None:
        self.state = RunnerState()
        self.on_update = on_update or (lambda s: None)
        self._cancel_evt = asyncio.Event()

    def cancel(self) -> None:
        self._cancel_evt.set()
        self.state.cancelled = True

    # ------------------------------------------------------------------

    async def run(
        self,
        wallet_ids: list[int],
        tasks: list[str],
        *,
        concurrency: int = 10,
        delay_between_accounts: tuple[int, int] | None = None,
        delay_between_tasks: tuple[int, int] | None = None,
    ) -> None:
        """Execute a batch.

        Behaviour (each driven by Settings tab):
          * `shuffle_tasks_per_wallet` — each wallet gets its own random task order.
          * `skip_day_percent` — some % of wallets randomly "take the day off".
          * `tx_delay_min/max` — seconds between two tasks of the SAME wallet.
          * `fatigue_seconds_per_task` — accumulated extra delay: after doing N
            tasks, the wallet waits `N * fatigue` extra seconds before the next.
          * `delay_between_accounts` — startup stagger across wallets.
        """
        stagger_min, stagger_max = delay_between_accounts or (
            settings.min_delay_between_accounts, settings.max_delay_between_accounts
        )
        tx_min, tx_max = delay_between_tasks or (
            settings.tx_delay_min, settings.tx_delay_max
        )

        # ---- build per-wallet task groups ----
        class _WalletPlan:
            __slots__ = ("wallet_id", "address", "jobs", "skip_day", "proxy_url")
            def __init__(self, wallet_id: int, address: str):
                self.wallet_id = wallet_id
                self.address = address
                self.jobs: list[JobStatus] = []
                self.skip_day = False
                self.proxy_url: str | None = None

        plans: list[_WalletPlan] = []
        skip_roll = max(0, min(100, settings.skip_day_percent))

        for wid in wallet_ids:
            with get_session() as s:
                w = s.get(Wallet, wid)
                if not w:
                    continue
                addr = w.address
                acct = s.execute(
                    select(Account).where(Account.wallet_id == wid)
                ).scalar_one_or_none()
                proxy_url: str | None = None
                if acct and acct.proxy_id:
                    px = s.get(Proxy, acct.proxy_id)
                    if px:
                        try:
                            proxy_url = build_url_from_row(px)
                        except Exception:
                            proxy_url = None
            plan = _WalletPlan(wid, addr)
            plan.proxy_url = proxy_url
            wallet_tasks = list(tasks)
            if settings.shuffle_tasks_per_wallet:
                random.shuffle(wallet_tasks)
            # Hard invariant: faucet MUST run first and auth MUST run before
            # any quiz. Otherwise on-chain claims fail with "insufficient gas"
            # and quiz submissions fail with 401. Shuffling is still useful
            # for ordering the quizzes themselves, just not these two anchors.
            def _task_rank(t: str) -> int:
                if t == "github:link":
                    return -1
                if t == "faucet":
                    return 0
                if t == "auth":
                    return 1
                if t == "achievements":
                    return 3
                if t == "swap:opn":
                    return 4
                if t == "zns:opn":
                    return 5
                if t == "onchaingm:opn":
                    return 5
                return 2
            wallet_tasks.sort(key=_task_rank)
            for t in wallet_tasks:
                plan.jobs.append(JobStatus(wallet_id=wid, address=addr, task=t))
            if skip_roll > 0 and random.random() * 100 < skip_roll:
                plan.skip_day = True
                for j in plan.jobs:
                    j.status = "skip"; j.detail = "day off (humanisation)"
            plans.append(plan)

        all_jobs: list[JobStatus] = [j for p in plans for j in p.jobs]
        self.state = RunnerState(
            jobs=all_jobs, total=len(all_jobs), running=True,
            started_at=datetime.utcnow(),
        )
        # count pre-skipped jobs immediately
        for p in plans:
            if p.skip_day:
                for _ in p.jobs:
                    self.state.skipped += 1
                    self.state.done += 1
        self.on_update(self.state)

        sem = asyncio.Semaphore(max(1, concurrency))
        total_wallets = len(plans)
        processed_counter = {"n": 0}  # wallets fully finished so far
        counter_lock = asyncio.Lock()

        async def process_wallet(wallet_idx: int, plan: _WalletPlan) -> None:
            await wait_for_active_hours(wallet=plan.address, wallet_id=plan.wallet_id)
            # startup stagger + per-wallet spread so bursts don't align
            stagger = 0.0
            if wallet_idx > 0 and stagger_max > 0:
                stagger = random.uniform(stagger_min, stagger_max)
            stagger += wallet_stagger_extra(plan.wallet_id)
            if stagger > 0:
                await asyncio.sleep(stagger)
            if plan.skip_day:
                info(f"skip day off for {plan.address[:10]} ({len(plan.jobs)} tasks)",
                     source="runner", wallet=plan.address)
                return

            done_in_wallet = 0
            async with sem:
                for job in plan.jobs:
                    if self._cancel_evt.is_set():
                        job.status = "skip"; job.detail = "cancelled"
                        self.state.skipped += 1
                        self.state.done += 1
                        self.on_update(self.state)
                        continue

                    job.status = "running"; job.started_at = datetime.utcnow()
                    self.on_update(self.state)

                    ctx = await asyncio.get_event_loop().run_in_executor(
                        None, _build_context, job.wallet_id
                    )
                    if ctx is None:
                        job.status = "fail"; job.detail = "wallet/account missing"
                        self.state.fail += 1
                    else:
                        t0 = time.time()
                        tried_proxy_ids: set[int] = set()
                        max_proxy_rotations = max(
                            0, int(settings.proxy_failover_attempts or 2)
                        )
                        proxy_rotation = 0
                        while True:
                            try:
                                result = await _dispatch(ctx, job.task)
                                if result.get("skipped"):
                                    job.status = "skip"
                                    job.detail = result.get("reason", "skipped")
                                    self.state.skipped += 1
                                else:
                                    job.status = "ok"
                                    job.detail = _summary(result)
                                    self.state.ok += 1
                                _record_run(ctx, job.task,
                                            "ok" if job.status == "ok" else "skip",
                                            result)
                                break
                            except ProxyError as ex:
                                if ctx.account.proxy_id:
                                    tried_proxy_ids.add(ctx.account.proxy_id)
                                if proxy_rotation >= max_proxy_rotations:
                                    job.status = "fail"
                                    job.detail = f"proxy exhausted: {str(ex)[:240]}"
                                    self.state.fail += 1
                                    _record_run(ctx, job.task, "fail", {"error": str(ex)})
                                    error(
                                        f"{job.task} failed after proxy rotations: {ex}",
                                        source="runner", wallet=ctx.wallet.address if ctx else "",
                                    )
                                    break
                                new_proxy_id = await asyncio.get_event_loop().run_in_executor(
                                    None, lambda: rotate_proxy_for_wallet(
                                        job.wallet_id, tried_proxy_ids=tried_proxy_ids
                                    )
                                )
                                if not new_proxy_id:
                                    job.status = "fail"
                                    job.detail = f"no spare proxy: {str(ex)[:240]}"
                                    self.state.fail += 1
                                    _record_run(ctx, job.task, "fail", {"error": str(ex)})
                                    error(
                                        f"{job.task} no spare proxy available: {ex}",
                                        source="runner", wallet=ctx.wallet.address if ctx else "",
                                    )
                                    break
                                proxy_rotation += 1
                                warn(
                                    f"{job.task}: proxy failover {proxy_rotation}/{max_proxy_rotations} "
                                    f"-> proxy_id={new_proxy_id}",
                                    source="runner", wallet=ctx.wallet.address if ctx else "",
                                )
                                rebuilt = await asyncio.get_event_loop().run_in_executor(
                                    None, _build_context, job.wallet_id
                                )
                                if rebuilt is None:
                                    job.status = "fail"
                                    job.detail = "wallet/account missing after proxy rotation"
                                    self.state.fail += 1
                                    _record_run(
                                        ctx, job.task, "fail",
                                        {"error": "wallet/account missing after proxy rotation"},
                                    )
                                    break
                                ctx = rebuilt
                                await asyncio.sleep(1.0)
                            except Exception as ex:
                                job.status = "fail"; job.detail = str(ex)[:300]
                                self.state.fail += 1
                                _record_run(ctx, job.task, "fail", {"error": str(ex)})
                                error(f"{job.task} failed: {ex}", source="runner",
                                      wallet=ctx.wallet.address if ctx else "")
                                break
                        dur = time.time() - t0
                        info(f"{job.task} done in {dur:.1f}s -> {job.status} ({job.detail})",
                             source="runner", wallet=job.address)

                    job.finished_at = datetime.utcnow()
                    self.state.done += 1
                    self.on_update(self.state)
                    done_in_wallet += 1

                    # --- human pause before NEXT task of THIS wallet ---
                    if job is not plan.jobs[-1] and not self._cancel_evt.is_set():
                        base_gap = random.uniform(tx_min, tx_max) if tx_max > 0 else 0
                        fatigue = settings.fatigue_seconds_per_task * done_in_wallet
                        total_gap = base_gap + fatigue
                        if total_gap > 0:
                            debug_msg = (f"pause {total_gap:.1f}s before next task "
                                         f"(base={base_gap:.1f}, fatigue={fatigue})")
                            info(debug_msg, source="runner", wallet=job.address)
                            await asyncio.sleep(total_gap)

            # --- wallet fully done: per-wallet Telegram notification ---
            async with counter_lock:
                processed_counter["n"] += 1
                processed_index = processed_counter["n"]
                completed_wallets = _count_completed_wallets(plans)
            if settings.notify_per_task:
                # fire-and-forget so it cannot delay the scheduler
                asyncio.create_task(
                    _notify_wallet_done(
                        plan, processed_index, total_wallets,
                        completed_wallets_count=completed_wallets,
                    )
                )

        await asyncio.gather(
            *(process_wallet(i, p) for i, p in enumerate(plans))
        )

        self.state.running = False
        self.on_update(self.state)
        await _notify_run_summary(plans)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _summary(result: dict) -> str:
    if not isinstance(result, dict):
        return str(result)[:200]
    if "tx_hash" in result and result.get("tx_hash"):
        if "transactions" in result and isinstance(result.get("transactions"), list):
            label = "zns" if result.get("auth") else "tx"
            if "gm_skipped" in result:
                label = "onchaingm"
            return f"{label} txs={len(result['transactions'])} last={result['tx_hash'][:10]}"
        r = result.get("reward") or result.get("amount") or ""
        return f"tx={result['tx_hash'][:10]}… reward={r}"
    if "token_len" in result:
        return f"auth token len={result['token_len']}"
    if "claimed" in result and isinstance(result.get("claimed"), list):
        first = result["claimed"][0] if result["claimed"] else {}
        tx = str(first.get("tx_hash", ""))
        return f"achievements={result.get('count', 0)} tx={tx[:10]}"
    if result.get("lesson_id"):
        return (f"lesson={result['lesson_id']} score={result.get('score')}/"
                f"{result.get('total')} tx={(result.get('tx_hash') or '')[:10]}")
    return str(result)[:200]


# ---------------------------------------------------------------------------
# Telegram notifications (MarkdownV2)
# ---------------------------------------------------------------------------


def _count_completed_wallets(plans: list) -> int:
    """How many wallets have no failed tasks AND at least one successful task."""
    n = 0
    for p in plans:
        ok_n = sum(1 for j in p.jobs if j.status == "ok")
        fail_n = sum(1 for j in p.jobs if j.status == "fail")
        if ok_n > 0 and fail_n == 0:
            n += 1
    return n


async def _notify_wallet_done(
    plan,
    processed_index: int,
    total_wallets: int,
    *,
    completed_wallets_count: int = 0,
) -> None:
    """Per-wallet summary sent AFTER a wallet has finished all of its tasks.

    Formatted in Telegram MarkdownV2, matches the requested visual style:
        💼 *Wallet completed its work:*
        `0xADDR...`

        📋 *Task Summary:*
        ✅ *Completed Tasks:* N
        ❌ *Uncompleted Tasks:* M

        🔍 *Details:*
        *Completed Tasks:*
        - task_a
        - task_b

        *Uncompleted Tasks:*
        - task_c

        📊 *Overall Progress:*
        *Completed Wallets:* X/Y
        *Processed Wallets:* Z/Y

    Routed through the wallet's own proxy when one is bound, so that the
    notification path matches the traffic pattern of the wallet itself.
    """
    completed = [j for j in plan.jobs if j.status == "ok"]
    uncompleted = [j for j in plan.jobs if j.status in ("fail", "skip")]

    def _fmt_task(j) -> str:
        # task name + short reason for failed/skipped ones
        if j.status == "ok":
            return j.task
        tag = "FAILED" if j.status == "fail" else "SKIPPED"
        reason = (j.detail or "").strip().splitlines()[0] if j.detail else ""
        reason = reason[:120]
        return f"{j.task} [{tag}{': ' + reason if reason else ''}]"

    completed_list = "\n".join(f"- {_fmt_task(j)}" for j in completed) \
        or "No tasks completed."
    uncompleted_list = "\n".join(f"- {_fmt_task(j)}" for j in uncompleted) \
        or "All tasks completed."

    total = total_wallets

    # escape every dynamic piece (addresses, task names) — MarkdownV2 rules
    addr_md = escape_markdown_v2(plan.address)
    completed_md = escape_markdown_v2(completed_list)
    uncompleted_md = escape_markdown_v2(uncompleted_list)

    text = (
        f"💼 *Wallet completed its work:*\n"
        f"`{addr_md}`\n\n"
        f"📋 *Task Summary:*\n"
        f"✅ *Completed Tasks:* {len(completed)}\n"
        f"❌ *Uncompleted Tasks:* {len(uncompleted)}\n\n"
        f"🔍 *Details:*\n\n"
        f"*Completed Tasks:*\n{completed_md}\n\n"
        f"*Uncompleted Tasks:*\n{uncompleted_md}\n\n"
        f"📊 *Overall Progress:*\n"
        f"*Completed Wallets:* {completed_wallets_count}/{total}\n"
        f"*Processed Wallets:* {processed_index}/{total}"
    )

    await notify_async(text, parse_mode="MarkdownV2", proxy=plan.proxy_url)


async def _notify_run_summary(plans: list) -> None:
    """Compact end-of-run summary (sent once after ALL wallets finished)."""
    total_wallets = len(plans)
    completed = _count_completed_wallets(plans)
    failed_wallets = total_wallets - completed
    total_tasks = sum(len(p.jobs) for p in plans)
    ok = sum(1 for p in plans for j in p.jobs if j.status == "ok")
    fail = sum(1 for p in plans for j in p.jobs if j.status == "fail")
    skip = sum(1 for p in plans for j in p.jobs if j.status == "skip")

    text = (
        f"🏁 *IOPn Bot — run finished*\n\n"
        f"👛 *Wallets:* {total_wallets}\n"
        f"✅ *Completed:* {completed}\n"
        f"❌ *With failures:* {failed_wallets}\n\n"
        f"📋 *Tasks:* {total_tasks}  •  "
        f"ok\\={ok}  fail\\={fail}  skip\\={skip}"
    )
    await notify_async(text, parse_mode="MarkdownV2")


# ---------------------------------------------------------------------------
# DB recorder
# ---------------------------------------------------------------------------


def _record_run(ctx: RunContext | None, task: str, status: str, result: dict) -> None:
    if not ctx:
        return
    with get_session() as s:
        reward = ""
        tx = ""
        if isinstance(result, dict):
            tx = str(result.get("tx_hash", ""))
            reward = str(result.get("reward") or result.get("amount") or "")
        s.add(TaskRun(
            account_id=ctx.account.id,
            task_name=task,
            status=status,
            tx_hash=tx,
            reward=reward,
            error=str(result.get("error", "")) if isinstance(result, dict) else "",
            response_data=result if isinstance(result, dict) else {"value": str(result)[:500]},
        ))
        # update wallet activity & earned
        w = s.get(Wallet, ctx.wallet.id)
        if w:
            w.last_activity = datetime.utcnow()
            try:
                if reward and reward.isdigit():
                    w.opn_earned = str(int(w.opn_earned or "0") + int(reward))
            except Exception:
                pass
