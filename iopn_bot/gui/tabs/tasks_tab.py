"""Tasks tab: import HAR files + show recognised IOPN activities."""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtGui import QDragEnterEvent, QDropEvent
from PyQt6.QtWidgets import (
    QFileDialog, QHBoxLayout, QHeaderView, QLabel, QMessageBox, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget, QFrame,
)

from core.logger import error, info
from gui.dialogs.add_answers import AddAnswersDialog
from services.har_service import ImportReport, import_har_files, list_activities


# ----------------------------------------------------------------------------
# Worker thread so the UI stays responsive while HARs (30 MB) are parsed
# ----------------------------------------------------------------------------

class _ImportWorker(QThread):
    done = pyqtSignal(object)  # ImportReport
    failed = pyqtSignal(str)

    def __init__(self, paths: list[str], replace: bool = True) -> None:
        super().__init__()
        self.paths = paths
        self.replace = replace

    def run(self) -> None:  # noqa: D401
        try:
            rep = import_har_files(self.paths, replace=self.replace)
            self.done.emit(rep)
        except Exception as ex:  # pragma: no cover
            self.failed.emit(str(ex))


# ----------------------------------------------------------------------------
# Drop zone widget
# ----------------------------------------------------------------------------

class _DropZone(QFrame):
    files_dropped = pyqtSignal(list)

    def __init__(self) -> None:
        super().__init__()
        self.setAcceptDrops(True)
        self.setMinimumHeight(110)
        self.setStyleSheet(
            "QFrame { background:#0b1120; border:2px dashed #334155; border-radius:10px; }"
            "QFrame:hover { border-color:#4f8cff; }"
        )
        v = QVBoxLayout(self); v.setContentsMargins(16, 16, 16, 16)
        t = QLabel("Drag & drop .har files here or use «Browse…»")
        t.setAlignment(Qt.AlignmentFlag.AlignCenter); t.setProperty("role", "subtitle")
        v.addWidget(t); v.addStretch()

    def dragEnterEvent(self, e: QDragEnterEvent) -> None:
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e: QDropEvent) -> None:
        paths = [u.toLocalFile() for u in e.mimeData().urls()
                 if u.toLocalFile().lower().endswith(".har")]
        if paths:
            self.files_dropped.emit(paths)


# ----------------------------------------------------------------------------
# Tasks tab
# ----------------------------------------------------------------------------

class TasksTab(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self._worker: _ImportWorker | None = None

        root = QVBoxLayout(self); root.setContentsMargins(16, 16, 16, 16); root.setSpacing(10)

        head = QHBoxLayout()
        t = QLabel("Tasks"); t.setProperty("role", "title")
        self.browse_btn = QPushButton("Browse HAR…")
        self.browse_btn.clicked.connect(self._browse)
        self.add_ans_btn = QPushButton("Add answers…"); self.add_ans_btn.setProperty("role", "ghost")
        self.add_ans_btn.clicked.connect(self._open_add_answers)
        self.refresh_btn = QPushButton("Refresh"); self.refresh_btn.setProperty("role", "ghost")
        self.refresh_btn.clicked.connect(self._reload_activities)
        head.addWidget(t); head.addStretch()
        head.addWidget(self.refresh_btn); head.addWidget(self.add_ans_btn); head.addWidget(self.browse_btn)
        root.addLayout(head)

        subtitle = QLabel(
            "Import HAR files captured from faucet.iopn.tech and learn.iopn.tech. "
            "The bot will parse endpoints and extract the quiz answer bank."
        )
        subtitle.setProperty("role", "subtitle"); subtitle.setWordWrap(True)
        root.addWidget(subtitle)

        self.drop = _DropZone()
        self.drop.files_dropped.connect(self._start_import)
        root.addWidget(self.drop)

        self.status = QLabel(""); self.status.setProperty("role", "subtitle")
        self.status.setWordWrap(True); self.status.setTextFormat(Qt.TextFormat.PlainText)
        root.addWidget(self.status)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Activity", "Description", "Endpoints", "Reward"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(self.table.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        root.addWidget(self.table, 1)

        self._reload_activities()

    # ------------------- import flow -------------------

    def _open_add_answers(self) -> None:
        dlg = AddAnswersDialog(self)
        if dlg.exec() == dlg.DialogCode.Accepted:
            self._reload_activities()

    def _browse(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self, "Select HAR files", str(Path.home()), "HAR (*.har);;All files (*)"
        )
        if files:
            self._start_import(files)

    def _start_import(self, paths: list[str]) -> None:
        if self._worker and self._worker.isRunning():
            QMessageBox.information(self, "Busy", "Import is already running.")
            return
        self.browse_btn.setEnabled(False); self.refresh_btn.setEnabled(False)
        self.status.setText(f"Importing {len(paths)} HAR file(s)… this may take up to 30 seconds for large files.")
        info(f"HAR import started: {len(paths)} file(s)", source="har")

        self._worker = _ImportWorker(paths, replace=True)
        self._worker.done.connect(self._on_done)
        self._worker.failed.connect(self._on_failed)
        self._worker.finished.connect(self._enable_buttons)
        self._worker.start()

    def _enable_buttons(self) -> None:
        self.browse_btn.setEnabled(True); self.refresh_btn.setEnabled(True)

    def _on_done(self, report: ImportReport) -> None:
        self.status.setText(report.as_summary())
        info(f"HAR import OK: endpoints={report.endpoints}, "
             f"verified={report.verified_answers}, candidates={report.candidate_answers}",
             source="har")
        self._reload_activities()

    def _on_failed(self, err: str) -> None:
        self.status.setText(f"Import failed: {err}")
        error(f"HAR import failed: {err}", source="har")
        QMessageBox.critical(self, "HAR import failed", err)

    # ------------------- activities table -------------------

    def _reload_activities(self) -> None:
        rows = list_activities()
        self.table.setRowCount(len(rows))
        for i, a in enumerate(rows):
            self.table.setItem(i, 0, QTableWidgetItem(a["title"]))
            self.table.setItem(i, 1, QTableWidgetItem(a["description"]))
            self.table.setItem(i, 2, QTableWidgetItem(str(a["endpoints"])))
            self.table.setItem(i, 3, QTableWidgetItem(a["reward"]))
        if not rows:
            self.status.setText(
                (self.status.text() + "\n\n" if self.status.text() else "")
                + "No activities yet. Import HAR files first."
            )
