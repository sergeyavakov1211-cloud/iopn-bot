"""Wallets tab — EVM wallets table with generate / import / delete / refresh."""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtGui import QGuiApplication
from PyQt6.QtWidgets import (
    QFileDialog, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QMessageBox,
    QPlainTextEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
    QWidget, QDialog, QDialogButtonBox,
)
from sqlalchemy import select

from core.db import get_session
from core.logger import error, info
from core.models import Account as AccountRow
from core.models import Proxy, Wallet
from services.bootstrap_service import WALLETS_FILE, import_wallets_file
from services.wallet_service import (
    delete_wallets, format_opn, generate_wallets, import_secrets, refresh_balances,
)


# ---------------------------------------------------------------------------
# Dialog: paste secrets to import
# ---------------------------------------------------------------------------

class _ImportDialog(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Import wallets"); self.setMinimumSize(640, 420)
        v = QVBoxLayout(self); v.setContentsMargins(16, 16, 16, 12)
        t = QLabel("Paste private keys OR BIP-39 mnemonics — one per line.")
        t.setProperty("role", "subtitle"); v.addWidget(t)
        self.editor = QPlainTextEdit()
        self.editor.setPlaceholderText(
            "0xabc...\n"
            "deaf beef cafe ... (12 / 15 / 18 / 21 / 24 words)\n"
        )
        v.addWidget(self.editor, 1)
        row = QHBoxLayout()
        load_btn = QPushButton("Load from file…"); load_btn.setProperty("role", "ghost")
        load_btn.clicked.connect(self._load_file); row.addWidget(load_btn); row.addStretch()
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept); bb.rejected.connect(self.reject); row.addWidget(bb)
        v.addLayout(row)

    def _load_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Open text file", str(Path.home()), "Text (*.txt);;All (*)"
        )
        if path:
            try:
                self.editor.setPlainText(Path(path).read_text(encoding="utf-8", errors="replace"))
            except Exception as ex:
                QMessageBox.critical(self, "Error", str(ex))

    def lines(self) -> list[str]:
        return self.editor.toPlainText().splitlines()


# ---------------------------------------------------------------------------
# Background balance refresher
# ---------------------------------------------------------------------------

class _RefreshWorker(QThread):
    done = pyqtSignal(int)

    def __init__(self, ids: list[int] | None = None) -> None:
        super().__init__(); self.ids = ids

    def run(self) -> None:
        try:
            self.done.emit(refresh_balances(self.ids))
        except Exception as ex:
            error(f"balance refresh failed: {ex}", source="wallet")
            self.done.emit(0)


# ---------------------------------------------------------------------------
# Tab
# ---------------------------------------------------------------------------

class WalletsTab(QWidget):
    COLUMNS = ["ID", "Address", "Balance (OPN)", "OPN earned", "Proxy", "Label", "Status"]

    def __init__(self) -> None:
        super().__init__()
        self._worker: _RefreshWorker | None = None

        root = QVBoxLayout(self); root.setContentsMargins(16, 16, 16, 16); root.setSpacing(10)

        head = QHBoxLayout()
        t = QLabel("Wallets"); t.setProperty("role", "title"); head.addWidget(t); head.addStretch()
        self.count_label = QLabel(""); self.count_label.setProperty("role", "subtitle")
        head.addWidget(self.count_label)
        root.addLayout(head)

        toolbar = QHBoxLayout()
        self.gen_btn = QPushButton("Generate…"); self.gen_btn.clicked.connect(self._generate)
        self.imp_btn = QPushButton("Import…"); self.imp_btn.setProperty("role", "ghost"); self.imp_btn.clicked.connect(self._import)
        self.imp_file_btn = QPushButton("Import wallets.txt"); self.imp_file_btn.setProperty("role", "ghost"); self.imp_file_btn.clicked.connect(self._import_file)
        self.del_btn = QPushButton("Delete selected"); self.del_btn.setProperty("role", "danger"); self.del_btn.clicked.connect(self._delete)
        self.copy_btn = QPushButton("Copy address"); self.copy_btn.setProperty("role", "ghost"); self.copy_btn.clicked.connect(self._copy_addr)
        self.refresh_btn = QPushButton("Refresh balances"); self.refresh_btn.setProperty("role", "ghost"); self.refresh_btn.clicked.connect(self._refresh_balances)
        self.reload_btn = QPushButton("Reload"); self.reload_btn.setProperty("role", "ghost"); self.reload_btn.clicked.connect(self.reload)
        for b in [self.gen_btn, self.imp_btn, self.imp_file_btn, self.del_btn, self.copy_btn, self.refresh_btn, self.reload_btn]:
            toolbar.addWidget(b)
        toolbar.addStretch()
        root.addLayout(toolbar)

        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for i in (0, 2, 3, 4, 5, 6): h.setSectionResizeMode(i, QHeaderView.ResizeMode.ResizeToContents)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(self.table.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(self.table.EditTrigger.NoEditTriggers)
        root.addWidget(self.table, 1)

        self.reload()

    # ---------------- actions ----------------

    def _generate(self) -> None:
        n, ok = QInputDialog.getInt(self, "Generate wallets", "How many wallets to generate?", 10, 1, 5000, 1)
        if not ok: return
        try:
            generate_wallets(n)
        except Exception as ex:
            QMessageBox.critical(self, "Error", str(ex)); return
        self.reload()

    def _import(self) -> None:
        dlg = _ImportDialog(self)
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        try:
            res = import_secrets(dlg.lines())
        except Exception as ex:
            QMessageBox.critical(self, "Error", str(ex)); return
        QMessageBox.information(
            self, "Import done",
            f"Added: {res['added']}\nSkipped (duplicate): {res['skipped']}\n"
            f"Errors: {len(res['errors'])}" + (f"\n\n{res['errors'][:5]}" if res['errors'] else "")
        )
        self.reload()

    def _import_file(self) -> None:
        if not WALLETS_FILE.exists():
            QMessageBox.warning(
                self, "wallets.txt not found",
                f"Expected file:\n{WALLETS_FILE}\n\n"
                "Create it and put one private key / mnemonic per line."
            )
            return
        try:
            added, skipped, errors = import_wallets_file()
        except Exception as ex:
            QMessageBox.critical(self, "Error", str(ex)); return
        QMessageBox.information(
            self, "wallets.txt imported",
            f"Added: {added}\nSkipped (duplicate): {skipped}\n"
            f"Errors: {len(errors)}" + (f"\n\n{errors[:5]}" if errors else "")
        )
        self.reload()

    def _delete(self) -> None:
        ids = self._selected_ids()
        if not ids:
            return
        if QMessageBox.question(
            self, "Delete wallets", f"Delete {len(ids)} wallet(s)? This is irreversible."
        ) != QMessageBox.StandardButton.Yes:
            return
        delete_wallets(ids); self.reload()

    def _copy_addr(self) -> None:
        r = self.table.currentRow()
        if r < 0: return
        item = self.table.item(r, 1)
        if item:
            QGuiApplication.clipboard().setText(item.text())
            info(f"Address copied: {item.text()}", source="wallet")

    def _refresh_balances(self) -> None:
        if self._worker and self._worker.isRunning():
            return
        ids = self._selected_ids() or None
        self.refresh_btn.setEnabled(False)
        self.refresh_btn.setText("Refreshing…")
        self._worker = _RefreshWorker(ids)
        self._worker.done.connect(self._on_refresh_done)
        self._worker.start()

    def _on_refresh_done(self, n: int) -> None:
        self.refresh_btn.setEnabled(True); self.refresh_btn.setText("Refresh balances")
        self.reload()

    def _selected_ids(self) -> list[int]:
        ids: list[int] = []
        for idx in self.table.selectionModel().selectedRows():
            item = self.table.item(idx.row(), 0)
            if item:
                try: ids.append(int(item.text()))
                except Exception: pass
        return ids

    # ---------------- load ----------------

    def reload(self) -> None:
        with get_session() as s:
            wallets = s.execute(select(Wallet).order_by(Wallet.id)).scalars().all()
            acct_by_wid = {
                a.wallet_id: a for a in s.execute(select(AccountRow)).scalars().all()
            }
            proxies = {p.id: p for p in s.execute(select(Proxy)).scalars().all()}

            self.table.setRowCount(len(wallets))
            for row, w in enumerate(wallets):
                acct = acct_by_wid.get(w.id)
                proxy_str = "-"
                if acct and acct.proxy_id and acct.proxy_id in proxies:
                    p = proxies[acct.proxy_id]
                    proxy_str = f"{p.type}://{p.host}:{p.port}"
                values = [
                    str(w.id),
                    w.address,
                    format_opn(w.balance_wei),
                    format_opn(w.opn_earned),
                    proxy_str,
                    w.label or "",
                    w.status,
                ]
                for col, val in enumerate(values):
                    it = QTableWidgetItem(val)
                    if col == 6 and val != "active":
                        it.setForeground(Qt.GlobalColor.red)
                    self.table.setItem(row, col, it)

        self.count_label.setText(f"{self.table.rowCount()} wallets")
