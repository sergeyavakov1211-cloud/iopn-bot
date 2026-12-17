"""Proxies tab — list, import, health-check and 1:1 bind to wallets."""
from __future__ import annotations

import asyncio
from pathlib import Path

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QHeaderView, QLabel,
    QMessageBox, QPlainTextEdit, QPushButton, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)
from sqlalchemy import select

from core.db import get_session
from core.logger import error
from core.models import Proxy
from services.bootstrap_service import PROXIES_FILE, import_proxies_file
from services.proxy_service import (
    assign_proxies_to_wallets, check_all_async, delete_dead_proxies,
    delete_proxies, import_lines, unassign_all,
)


class _ImportDialog(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Import proxies"); self.setMinimumSize(640, 420)
        v = QVBoxLayout(self); v.setContentsMargins(16, 16, 16, 12)
        hint = QLabel(
            "One proxy per line. Supported formats:\n"
            "  socks5://user:pass@host:port\n"
            "  http://host:port\n"
            "  host:port:user:pass\n"
            "  host:port\n"
            "  user:pass@host:port  (type defaults to http)"
        )
        hint.setProperty("role", "subtitle"); v.addWidget(hint)
        self.editor = QPlainTextEdit(); v.addWidget(self.editor, 1)
        row = QHBoxLayout()
        load = QPushButton("Load from file…"); load.setProperty("role", "ghost")
        load.clicked.connect(self._load); row.addWidget(load); row.addStretch()
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept); bb.rejected.connect(self.reject); row.addWidget(bb)
        v.addLayout(row)

    def _load(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Open proxies file", str(Path.home()), "Text (*.txt);;All (*)")
        if path:
            try: self.editor.setPlainText(Path(path).read_text(encoding="utf-8", errors="replace"))
            except Exception as ex: QMessageBox.critical(self, "Error", str(ex))

    def lines(self) -> list[str]:
        return self.editor.toPlainText().splitlines()


# ---------------------------------------------------------------------------
# Background check worker (runs its own asyncio loop)
# ---------------------------------------------------------------------------

class _CheckWorker(QThread):
    done = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(self, ids: list[int] | None) -> None:
        super().__init__(); self.ids = ids

    def run(self) -> None:
        try:
            res = asyncio.run(check_all_async(self.ids, concurrency=20))
            self.done.emit(res)
        except Exception as ex:
            self.failed.emit(str(ex))


class ProxiesTab(QWidget):
    COLUMNS = ["ID", "Type", "Host:Port", "User", "Status", "External IP", "Last checked", "Bound wallet"]

    def __init__(self) -> None:
        super().__init__()
        self._worker: _CheckWorker | None = None

        root = QVBoxLayout(self); root.setContentsMargins(16, 16, 16, 16); root.setSpacing(10)

        head = QHBoxLayout()
        t = QLabel("Proxies"); t.setProperty("role", "title"); head.addWidget(t); head.addStretch()
        self.count_label = QLabel(""); self.count_label.setProperty("role", "subtitle")
        head.addWidget(self.count_label)
        root.addLayout(head)

        toolbar = QHBoxLayout()
        self.imp_btn = QPushButton("Import…"); self.imp_btn.clicked.connect(self._import)
        self.imp_file_btn = QPushButton("Import proxies.txt"); self.imp_file_btn.setProperty("role", "ghost"); self.imp_file_btn.clicked.connect(self._import_file)
        self.check_btn = QPushButton("Check all"); self.check_btn.clicked.connect(self._check_all)
        self.check_sel_btn = QPushButton("Check selected"); self.check_sel_btn.setProperty("role", "ghost"); self.check_sel_btn.clicked.connect(self._check_selected)
        self.del_dead_btn = QPushButton("Delete dead"); self.del_dead_btn.setProperty("role", "danger"); self.del_dead_btn.clicked.connect(self._del_dead)
        self.del_sel_btn = QPushButton("Delete selected"); self.del_sel_btn.setProperty("role", "danger"); self.del_sel_btn.clicked.connect(self._del_selected)
        self.assign_btn = QPushButton("Assign to wallets"); self.assign_btn.setProperty("role", "ghost"); self.assign_btn.clicked.connect(self._assign)
        self.unassign_btn = QPushButton("Unassign all"); self.unassign_btn.setProperty("role", "ghost"); self.unassign_btn.clicked.connect(self._unassign)
        self.reload_btn = QPushButton("Reload"); self.reload_btn.setProperty("role", "ghost"); self.reload_btn.clicked.connect(self.reload)
        for b in [self.imp_btn, self.imp_file_btn, self.check_btn, self.check_sel_btn,
                  self.assign_btn, self.unassign_btn, self.del_dead_btn, self.del_sel_btn,
                  self.reload_btn]:
            toolbar.addWidget(b)
        toolbar.addStretch()
        root.addLayout(toolbar)

        self.status = QLabel(""); self.status.setProperty("role", "subtitle")
        root.addWidget(self.status)

        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        for i in (0, 1, 3, 4, 5, 6, 7): h.setSectionResizeMode(i, QHeaderView.ResizeMode.ResizeToContents)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(self.table.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(self.table.EditTrigger.NoEditTriggers)
        root.addWidget(self.table, 1)

        self.reload()

    # ---- actions ----

    def _import(self) -> None:
        dlg = _ImportDialog(self)
        if dlg.exec() != dlg.DialogCode.Accepted: return
        try:
            res = import_lines(dlg.lines())
        except Exception as ex:
            QMessageBox.critical(self, "Error", str(ex)); return
        QMessageBox.information(
            self, "Import done",
            f"Added: {res['added']}\nSkipped: {res['skipped']}\nBad lines: {len(res['bad'])}"
        )
        self.reload()

    def _import_file(self) -> None:
        if not PROXIES_FILE.exists():
            QMessageBox.warning(
                self, "proxies.txt not found",
                f"Expected file:\n{PROXIES_FILE}\n\n"
                "Create it and put one proxy per line."
            )
            return
        try:
            added, skipped, bad = import_proxies_file()
        except Exception as ex:
            QMessageBox.critical(self, "Error", str(ex)); return
        QMessageBox.information(
            self, "proxies.txt imported",
            f"Added: {added}\nSkipped (duplicate): {skipped}\n"
            f"Bad lines: {len(bad)}" + (f"\n\n{bad[:5]}" if bad else "")
        )
        self.reload()

    def _check_all(self) -> None:
        self._start_check(None)

    def _check_selected(self) -> None:
        ids = self._selected_ids()
        if ids: self._start_check(ids)

    def _start_check(self, ids: list[int] | None) -> None:
        if self._worker and self._worker.isRunning(): return
        self._toggle_buttons(False)
        self.status.setText("Checking proxies via api.ipify.org ...")
        self._worker = _CheckWorker(ids)
        self._worker.done.connect(self._on_check_done)
        self._worker.failed.connect(self._on_check_fail)
        self._worker.start()

    def _on_check_done(self, res: dict) -> None:
        self._toggle_buttons(True)
        self.status.setText(f"Check done: working {res['working']} / dead {res['dead']} / total {res['total']}.")
        self.reload()

    def _on_check_fail(self, err: str) -> None:
        self._toggle_buttons(True); self.status.setText(f"Check failed: {err}")
        error(f"proxy check failed: {err}", source="proxy")

    def _toggle_buttons(self, enabled: bool) -> None:
        for b in (self.check_btn, self.check_sel_btn, self.imp_btn,
                  self.del_dead_btn, self.del_sel_btn, self.assign_btn, self.unassign_btn):
            b.setEnabled(enabled)

    def _del_dead(self) -> None:
        if QMessageBox.question(self, "Delete dead", "Delete all dead proxies?") != QMessageBox.StandardButton.Yes: return
        n = delete_dead_proxies(); self.status.setText(f"Deleted {n} dead."); self.reload()

    def _del_selected(self) -> None:
        ids = self._selected_ids()
        if not ids: return
        if QMessageBox.question(self, "Delete", f"Delete {len(ids)} proxies?") != QMessageBox.StandardButton.Yes: return
        delete_proxies(ids); self.reload()

    def _assign(self) -> None:
        n = assign_proxies_to_wallets(only_unassigned=True)
        QMessageBox.information(self, "Assign", f"Bound {n} wallets to proxies.")
        self.reload()

    def _unassign(self) -> None:
        if QMessageBox.question(self, "Unassign", "Unbind all proxy↔wallet links?") != QMessageBox.StandardButton.Yes: return
        n = unassign_all()
        self.status.setText(f"Unassigned {n}."); self.reload()

    def _selected_ids(self) -> list[int]:
        ids: list[int] = []
        for idx in self.table.selectionModel().selectedRows():
            it = self.table.item(idx.row(), 0)
            if it:
                try: ids.append(int(it.text()))
                except Exception: pass
        return ids

    # ---- load ----

    def reload(self) -> None:
        with get_session() as s:
            rows = s.execute(select(Proxy).order_by(Proxy.id)).scalars().all()
            from core.models import Wallet
            wmap = {w.id: w.address for w in s.execute(select(Wallet)).scalars().all()}

            self.table.setRowCount(len(rows))
            working = 0; dead = 0
            for r, p in enumerate(rows):
                if p.status == "working": working += 1
                elif p.status == "dead": dead += 1
                wallet_str = "-"
                if p.assigned_wallet_id and p.assigned_wallet_id in wmap:
                    a = wmap[p.assigned_wallet_id]
                    wallet_str = f"{a[:6]}..{a[-4:]}"
                values = [
                    str(p.id),
                    p.type,
                    f"{p.host}:{p.port}",
                    p.username or "-",
                    p.status,
                    p.external_ip or "-",
                    p.last_checked.isoformat(timespec="seconds") if p.last_checked else "-",
                    wallet_str,
                ]
                for col, val in enumerate(values):
                    it = QTableWidgetItem(val)
                    if col == 4:
                        if val == "working": it.setForeground(Qt.GlobalColor.green)
                        elif val == "dead": it.setForeground(Qt.GlobalColor.red)
                    self.table.setItem(r, col, it)

        self.count_label.setText(
            f"{self.table.rowCount()} proxies • {working} working • {dead} dead"
        )
