"""Runner tab: select wallets + tasks, launch batch with progress."""
from __future__ import annotations

import asyncio
from datetime import datetime

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QCheckBox, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QMessageBox,
    QProgressBar, QPushButton, QSpinBox, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)
from sqlalchemy import select

from core.config import settings
from core.db import get_session
from core.logger import info
from core.models import QuizAnswer, Wallet
from runner.scheduler import Runner, RunnerState
from services.har_service import list_activities
from services.settings_store import save_settings


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

STATUS_COLORS = {
    "pending": "#94a3b8",
    "running": "#38bdf8",
    "ok": "#22c55e",
    "fail": "#ef4444",
    "skip": "#f59e0b",
}


class RunnerTab(QWidget):
    state_signal = pyqtSignal(object)  # RunnerState

    def __init__(self) -> None:
        super().__init__()
        self._runner: Runner | None = None
        self._task_handle: asyncio.Task | None = None
        # --- UI throttling state ---
        # Runner emits dozens of state updates per second. Rebuilding the whole
        # jobs table on each one freezes Qt at 150+ wallets (1800+ rows). We
        # collapse bursts of `state_signal` into at most one repaint every
        # `_REFRESH_MS` ms, and re-draw only the rows whose status / detail
        # actually changed since the last repaint.
        self._pending_state: RunnerState | None = None
        self._last_row_cache: list[tuple[str, str]] = []   # (status, detail)
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(80)
        self._refresh_timer.timeout.connect(self._apply_pending_state)

        root = QVBoxLayout(self); root.setContentsMargins(16, 16, 16, 16); root.setSpacing(10)
        head = QHBoxLayout()
        t = QLabel("Runner"); t.setProperty("role", "title"); head.addWidget(t); head.addStretch()
        self.summary = QLabel(""); self.summary.setProperty("role", "subtitle")
        head.addWidget(self.summary)
        root.addLayout(head)

        # --- wallet & task selectors ---
        selectors = QHBoxLayout()

        wallets_box = QGroupBox("Wallets")
        wb_v = QVBoxLayout(wallets_box)
        row = QHBoxLayout()
        self.wallet_filter_active = QCheckBox("Only active"); self.wallet_filter_active.setChecked(True)
        self.wallet_filter_assigned = QCheckBox("Only with proxy"); self.wallet_filter_assigned.setChecked(True)
        refresh_w = QPushButton("Reload"); refresh_w.setProperty("role", "ghost")
        refresh_w.clicked.connect(self._reload_wallets)
        row.addWidget(self.wallet_filter_active); row.addWidget(self.wallet_filter_assigned)
        row.addStretch(); row.addWidget(refresh_w)
        wb_v.addLayout(row)
        select_row = QHBoxLayout()
        self.sel_all_w = QPushButton("All"); self.sel_all_w.setProperty("role", "ghost")
        self.sel_none_w = QPushButton("None"); self.sel_none_w.setProperty("role", "ghost")
        self.sel_all_w.clicked.connect(lambda: self._toggle_all(self.wallet_table, True))
        self.sel_none_w.clicked.connect(lambda: self._toggle_all(self.wallet_table, False))
        self.wallets_count_lbl = QLabel("")
        select_row.addWidget(self.sel_all_w); select_row.addWidget(self.sel_none_w)
        select_row.addStretch(); select_row.addWidget(self.wallets_count_lbl)
        wb_v.addLayout(select_row)
        self.wallet_table = QTableWidget(0, 3)
        self.wallet_table.setHorizontalHeaderLabels(["✓", "Address", "Proxy"])
        self.wallet_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.wallet_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.wallet_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.wallet_table.verticalHeader().setVisible(False)
        self.wallet_table.setEditTriggers(self.wallet_table.EditTrigger.NoEditTriggers)
        wb_v.addWidget(self.wallet_table, 1)

        tasks_box = QGroupBox("Tasks")
        tb_v = QVBoxLayout(tasks_box)
        sel_row_t = QHBoxLayout()
        self.sel_all_t = QPushButton("All"); self.sel_all_t.setProperty("role", "ghost")
        self.sel_none_t = QPushButton("None"); self.sel_none_t.setProperty("role", "ghost")
        self.sel_all_t.clicked.connect(lambda: self._toggle_all(self.task_table, True))
        self.sel_none_t.clicked.connect(lambda: self._toggle_all(self.task_table, False))
        reload_t = QPushButton("Reload"); reload_t.setProperty("role", "ghost")
        reload_t.clicked.connect(self._reload_tasks)
        sel_row_t.addWidget(self.sel_all_t); sel_row_t.addWidget(self.sel_none_t)
        sel_row_t.addStretch(); sel_row_t.addWidget(reload_t)
        tb_v.addLayout(sel_row_t)
        self.task_table = QTableWidget(0, 2)
        self.task_table.setHorizontalHeaderLabels(["✓", "Task"])
        self.task_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.task_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.task_table.verticalHeader().setVisible(False)
        self.task_table.setEditTriggers(self.task_table.EditTrigger.NoEditTriggers)
        tb_v.addWidget(self.task_table, 1)

        selectors.addWidget(wallets_box, 2)
        selectors.addWidget(tasks_box, 1)
        root.addLayout(selectors, 2)

        # --- config row ---
        cfg = QHBoxLayout()
        cfg.addWidget(QLabel("Concurrency:"))
        self.concurrency = QSpinBox(); self.concurrency.setRange(1, 100)
        self.concurrency.setValue(max(1, settings.concurrent_workers))
        cfg.addWidget(self.concurrency)
        cfg.addSpacing(12); cfg.addWidget(QLabel("Delay between accounts (sec):"))
        self.delay_min = QSpinBox(); self.delay_min.setRange(0, 600); self.delay_min.setValue(settings.min_delay_between_accounts)
        self.delay_max = QSpinBox(); self.delay_max.setRange(0, 600); self.delay_max.setValue(settings.max_delay_between_accounts)
        cfg.addWidget(QLabel("min")); cfg.addWidget(self.delay_min)
        cfg.addWidget(QLabel("max")); cfg.addWidget(self.delay_max)

        cfg.addSpacing(12); cfg.addWidget(QLabel("Pause between modules (sec):"))
        self.tx_delay_min = QSpinBox(); self.tx_delay_min.setRange(0, 7200); self.tx_delay_min.setValue(settings.tx_delay_min)
        self.tx_delay_max = QSpinBox(); self.tx_delay_max.setRange(0, 7200); self.tx_delay_max.setValue(settings.tx_delay_max)
        cfg.addWidget(QLabel("[")); cfg.addWidget(self.tx_delay_min)
        cfg.addWidget(QLabel("—")); cfg.addWidget(self.tx_delay_max)
        cfg.addWidget(QLabel("]"))

        cfg.addStretch()
        self.start_btn = QPushButton("Start")
        self.start_btn.clicked.connect(self._start)
        self.stop_btn = QPushButton("Stop"); self.stop_btn.setProperty("role", "danger")
        self.stop_btn.setEnabled(False); self.stop_btn.clicked.connect(self._stop)
        cfg.addWidget(self.start_btn); cfg.addWidget(self.stop_btn)
        root.addLayout(cfg)

        # --- progress ---
        self.progress = QProgressBar(); self.progress.setRange(0, 100); self.progress.setValue(0)
        root.addWidget(self.progress)

        # --- live jobs table ---
        self.jobs_table = QTableWidget(0, 5)
        self.jobs_table.setHorizontalHeaderLabels(["#", "Wallet", "Task", "Status", "Detail"])
        self.jobs_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.jobs_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.jobs_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.jobs_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.jobs_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.jobs_table.verticalHeader().setVisible(False)
        self.jobs_table.setEditTriggers(self.jobs_table.EditTrigger.NoEditTriggers)
        self.jobs_table.setAlternatingRowColors(True)
        root.addWidget(self.jobs_table, 3)

        self.state_signal.connect(self._refresh_state)
        self._reload_wallets()
        self._reload_tasks()

    # ---------------- reload data ----------------

    def _reload_wallets(self) -> None:
        only_active = self.wallet_filter_active.isChecked()
        only_assigned = self.wallet_filter_assigned.isChecked()
        with get_session() as s:
            from core.models import Account, Proxy
            q = select(Wallet).order_by(Wallet.id)
            rows = s.execute(q).scalars().all()
            accts = {a.wallet_id: a for a in s.execute(select(Account)).scalars().all()}
            proxies = {p.id: p for p in s.execute(select(Proxy)).scalars().all()}
        filtered = []
        for w in rows:
            if only_active and w.status != "active":
                continue
            a = accts.get(w.id)
            proxy_text = "-"
            if a and a.proxy_id and a.proxy_id in proxies:
                p = proxies[a.proxy_id]
                proxy_text = f"{p.type}://{p.host}:{p.port}"
            elif only_assigned:
                continue
            filtered.append((w, proxy_text))

        self.wallet_table.setRowCount(len(filtered))
        for r, (w, ptext) in enumerate(filtered):
            cb = QCheckBox(); cb.setChecked(True)
            self.wallet_table.setCellWidget(r, 0, cb)
            id_item = QTableWidgetItem(w.address)
            id_item.setData(Qt.ItemDataRole.UserRole, w.id)
            self.wallet_table.setItem(r, 1, id_item)
            self.wallet_table.setItem(r, 2, QTableWidgetItem(ptext))
        self.wallets_count_lbl.setText(f"{len(filtered)} wallets")

    def _reload_tasks(self) -> None:
        items: list[tuple[str, str]] = []  # (key, label)
        items.append(("github:link", "Faucet — link GitHub (OAuth)"))
        items.append(("faucet", "Faucet claim (2 OPN)"))
        items.append(("auth", "Learn — authenticate (SIWE)"))

        # Always expose the full Week 1 curriculum (lessons 1..12) — otherwise
        # a fresh install where `answers.txt` has headings only for a subset
        # (e.g. lessons 5-6) would hide the rest. Lessons without a pre-seeded
        # answer bank will still work: on the first live GET /quiz/{id}, the
        # quiz module fetches the questions, and `har_service` seeds the bank
        # from the live payload. A lesson with 0 answers will simply report
        # "missing" questions on first run and fall back to best-guess picks.
        curriculum = [f"week1-lesson{i}" for i in range(1, 13)]

        # Also include any additional lesson IDs already present in the DB
        # (future weeks, custom lessons, etc.) — merged & deduped.
        with get_session() as s:
            from sqlalchemy import distinct
            extra_lessons = [r[0] for r in s.execute(
                select(distinct(QuizAnswer.lesson_id))
            ).all() if r[0]]

        # count verified answers per lesson so users can see which lessons
        # have a pre-seeded bank vs. which are empty
        with get_session() as s:
            from sqlalchemy import func
            counts = dict(s.execute(
                select(
                    QuizAnswer.lesson_id,
                    func.count(QuizAnswer.id),
                ).where(QuizAnswer.is_verified == True)  # noqa: E712
                .group_by(QuizAnswer.lesson_id)
            ).all())

        seen: set[str] = set()
        for lid in curriculum + sorted(extra_lessons):
            if lid in seen:
                continue
            seen.add(lid)
            n = counts.get(lid, 0)
            tag = f" ({n} answers)" if n else " (no bank — will fetch live)"
            items.append((f"quiz:{lid}", f"Quiz — {lid}{tag}"))

        # Separate achievements reward claim from quiz rewards. This is the
        # /achievements page button ("My First Quiz", etc.) observed in
        # claim.iopn.tech.har; it must run after quizzes are completed.
        items.append(("achievements", "Achievements — claim unlocked rewards"))

        items.append(("zns:opn", "ZNS - OPN wallet connect + contract signs"))
        items.append(("onchaingm:opn", "OnChainGM - OPN GM + deploy"))

        self.task_table.setRowCount(len(items))
        for r, (key, label) in enumerate(items):
            cb = QCheckBox()
            if key.startswith("quiz:") or key in {"github:link", "faucet", "achievements"}:
                cb.setChecked(True)
            self.task_table.setCellWidget(r, 0, cb)
            it = QTableWidgetItem(label)
            it.setData(Qt.ItemDataRole.UserRole, key)
            self.task_table.setItem(r, 1, it)

    def _toggle_all(self, table: QTableWidget, checked: bool) -> None:
        for r in range(table.rowCount()):
            w = table.cellWidget(r, 0)
            if isinstance(w, QCheckBox):
                w.setChecked(checked)

    # ---------------- start / stop ----------------

    def _collect_selected_wallets(self) -> list[int]:
        ids: list[int] = []
        for r in range(self.wallet_table.rowCount()):
            cb = self.wallet_table.cellWidget(r, 0)
            item = self.wallet_table.item(r, 1)
            if isinstance(cb, QCheckBox) and cb.isChecked() and item:
                wid = item.data(Qt.ItemDataRole.UserRole)
                if isinstance(wid, int): ids.append(wid)
        return ids

    def _collect_selected_tasks(self) -> list[str]:
        keys: list[str] = []
        for r in range(self.task_table.rowCount()):
            cb = self.task_table.cellWidget(r, 0)
            item = self.task_table.item(r, 1)
            if isinstance(cb, QCheckBox) and cb.isChecked() and item:
                k = item.data(Qt.ItemDataRole.UserRole)
                if isinstance(k, str): keys.append(k)
        return keys

    def _start(self) -> None:
        wids = self._collect_selected_wallets()
        tasks = self._collect_selected_tasks()
        if not wids or not tasks:
            QMessageBox.warning(self, "Runner", "Select at least one wallet and one task.")
            return
        if self.delay_min.value() > self.delay_max.value():
            QMessageBox.warning(self, "Runner", "Delay min must be <= max.")
            return

        # build jobs preview table (wrapped in setUpdatesEnabled(False) so Qt
        # doesn't repaint once per setItem() call — matters a lot at 1000+ rows)
        total_rows = len(wids) * len(tasks)
        self.jobs_table.setUpdatesEnabled(False)
        try:
            self.jobs_table.setRowCount(total_rows)
            idx = 0
            for wid in wids:
                with get_session() as s:
                    w = s.get(Wallet, wid); addr = w.address if w else str(wid)
                short_addr = f"{addr[:6]}..{addr[-4:]}"
                for t in tasks:
                    self.jobs_table.setItem(idx, 0, QTableWidgetItem(str(idx + 1)))
                    self.jobs_table.setItem(idx, 1, QTableWidgetItem(short_addr))
                    self.jobs_table.setItem(idx, 2, QTableWidgetItem(t))
                    st_item = QTableWidgetItem("pending")
                    st_item.setForeground(QColor(STATUS_COLORS["pending"]))
                    self.jobs_table.setItem(idx, 3, st_item)
                    self.jobs_table.setItem(idx, 4, QTableWidgetItem(""))
                    idx += 1
        finally:
            self.jobs_table.setUpdatesEnabled(True)

        # reset diff cache to match the freshly-built "pending" rows
        self._last_row_cache = [("pending", "") for _ in range(total_rows)]

        self.progress.setValue(0)
        self.start_btn.setEnabled(False); self.stop_btn.setEnabled(True)
        self._runner = Runner(on_update=lambda st: self.state_signal.emit(st))

        loop = asyncio.get_event_loop()
        # validate tx-delay range inline (user may type max < min)
        tx_lo = self.tx_delay_min.value()
        tx_hi = max(tx_lo, self.tx_delay_max.value())
        self.tx_delay_max.setValue(tx_hi)
        # persist back to global settings so scheduler + any other consumer
        # see the same numbers even without opening the Settings tab
        settings.tx_delay_min = tx_lo
        settings.tx_delay_max = tx_hi
        settings.concurrent_workers = self.concurrency.value()
        settings.min_delay_between_accounts = self.delay_min.value()
        settings.max_delay_between_accounts = self.delay_max.value()
        # also persist to disk so these survive a restart (fixes the issue
        # where users had to retype them on every launch)
        try:
            save_settings()
        except Exception:
            pass

        self._task_handle = loop.create_task(self._runner.run(
            wids, tasks,
            concurrency=self.concurrency.value(),
            delay_between_accounts=(self.delay_min.value(), self.delay_max.value()),
            delay_between_tasks=(tx_lo, tx_hi),
        ))
        self._task_handle.add_done_callback(self._on_task_done)
        info(f"Runner started: {len(wids)} wallets × {len(tasks)} tasks, "
             f"concurrency={self.concurrency.value()}", source="runner")

    def _stop(self) -> None:
        if self._runner:
            self._runner.cancel()
        self.stop_btn.setEnabled(False)

    def _on_task_done(self, task: asyncio.Task) -> None:
        self.start_btn.setEnabled(True); self.stop_btn.setEnabled(False)
        exc = task.exception() if not task.cancelled() else None
        if exc:
            QMessageBox.critical(self, "Runner error", str(exc))

    # ---------------- live refresh ----------------

    def _refresh_state(self, st: RunnerState) -> None:
        """Signal slot — coalesces bursts. Runner can emit dozens of updates a
        second; we keep only the LATEST snapshot and repaint at most every
        `_refresh_timer.interval()` ms. This keeps the window responsive even
        at 150+ wallets / 1800+ jobs."""
        self._pending_state = st
        if not self._refresh_timer.isActive():
            self._refresh_timer.start()

    def _apply_pending_state(self) -> None:
        st = self._pending_state
        if st is None:
            return
        self._pending_state = None

        self.progress.setValue(int(st.progress))
        self.summary.setText(
            f"{st.done}/{st.total} done • ok={st.ok} skip={st.skipped} fail={st.fail}"
            + (" • cancelling..." if st.cancelled and st.running else "")
            + (" • done" if not st.running and st.started_at else "")
        )

        # Diff-based row update: only touch rows whose (status, detail) pair
        # actually changed since the last repaint. On a full pass this is O(N)
        # reads but <= K writes where K is the number of changed jobs in the
        # window — usually single-digit during steady state.
        n_rows = self.jobs_table.rowCount()
        cache = self._last_row_cache
        if len(cache) != n_rows:
            cache = [("", "") for _ in range(n_rows)]
            self._last_row_cache = cache

        self.jobs_table.setUpdatesEnabled(False)
        try:
            for i, job in enumerate(st.jobs):
                if i >= n_rows:
                    break
                key = (job.status, job.detail)
                if cache[i] == key:
                    continue
                cache[i] = key
                st_item = QTableWidgetItem(job.status)
                st_item.setForeground(
                    QColor(STATUS_COLORS.get(job.status, "#e6e9ef"))
                )
                self.jobs_table.setItem(i, 3, st_item)
                self.jobs_table.setItem(i, 4, QTableWidgetItem(job.detail))
        finally:
            self.jobs_table.setUpdatesEnabled(True)
