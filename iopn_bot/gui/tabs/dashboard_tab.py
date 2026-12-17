"""Dashboard: headline KPIs — populated on refresh()."""
from __future__ import annotations

from datetime import datetime, timedelta

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget,
)
from sqlalchemy import func, select

from core.db import get_session
from core.models import Account, Proxy, TaskRun, Wallet


def _card(title: str) -> tuple[QFrame, QLabel]:
    frame = QFrame()
    frame.setStyleSheet("QFrame { background:#131a2a; border:1px solid #1e2636; border-radius:10px; }")
    v = QVBoxLayout(frame); v.setContentsMargins(18, 14, 18, 14)
    cap = QLabel(title); cap.setProperty("role", "subtitle")
    val = QLabel("—"); val.setProperty("role", "kpi")
    v.addWidget(cap); v.addWidget(val)
    return frame, val


class DashboardTab(QWidget):
    def __init__(self) -> None:
        super().__init__()
        root = QVBoxLayout(self); root.setContentsMargins(16, 16, 16, 16); root.setSpacing(12)

        header = QHBoxLayout()
        title = QLabel("Dashboard"); title.setProperty("role", "title")
        refresh = QPushButton("Refresh"); refresh.setProperty("role", "ghost")
        refresh.clicked.connect(self.refresh)
        header.addWidget(title); header.addStretch(); header.addWidget(refresh)
        root.addLayout(header)

        grid = QGridLayout(); grid.setSpacing(12)
        (self._c_wallets, self._v_wallets)   = _card("Wallets")
        (self._c_active,  self._v_active)    = _card("Active wallets")
        (self._c_proxies, self._v_proxies)   = _card("Working proxies")
        (self._c_tasks,   self._v_tasks)     = _card("Tasks done (24h)")
        (self._c_ok,      self._v_ok)        = _card("Success rate (24h)")
        (self._c_opn,     self._v_opn)       = _card("OPN earned (total)")
        for i, c in enumerate([self._c_wallets, self._c_active, self._c_proxies,
                               self._c_tasks, self._c_ok, self._c_opn]):
            grid.addWidget(c, i // 3, i % 3)
        root.addLayout(grid); root.addStretch()

        self._timer = QTimer(self); self._timer.timeout.connect(self.refresh)
        self._timer.start(10_000)
        self.refresh()

    def refresh(self) -> None:
        try:
            with get_session() as s:
                total_wallets = s.scalar(select(func.count(Wallet.id))) or 0
                active = s.scalar(select(func.count(Wallet.id)).where(Wallet.status == "active")) or 0
                working_px = s.scalar(select(func.count(Proxy.id)).where(Proxy.status == "working")) or 0

                since = datetime.utcnow() - timedelta(hours=24)
                total_tasks = s.scalar(select(func.count(TaskRun.id)).where(TaskRun.executed_at >= since)) or 0
                ok_tasks = s.scalar(
                    select(func.count(TaskRun.id)).where(TaskRun.executed_at >= since, TaskRun.status == "ok")
                ) or 0
                rate = f"{(ok_tasks / total_tasks * 100):.1f}%" if total_tasks else "—"

                opn_wei = s.scalar(
                    select(func.coalesce(func.sum(func.cast(Wallet.opn_earned, __import__('sqlalchemy').Float)), 0))
                ) or 0
                opn = f"{opn_wei / 1e18:.2f}"
        except Exception:
            total_wallets = active = working_px = total_tasks = 0
            rate = "—"; opn = "—"

        self._v_wallets.setText(str(total_wallets))
        self._v_active.setText(str(active))
        self._v_proxies.setText(str(working_px))
        self._v_tasks.setText(str(total_tasks))
        self._v_ok.setText(rate)
        self._v_opn.setText(opn)
