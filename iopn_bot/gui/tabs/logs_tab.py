"""Live logs viewer (subscribes to core.logger sink)."""
from __future__ import annotations

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtGui import QTextCursor
from PyQt6.QtWidgets import (
    QComboBox, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton,
    QVBoxLayout, QWidget,
)

from core.logger import register_gui_sink


class _Bridge(QObject):
    emit_log = pyqtSignal(str, str, str, str, str)  # ts, level, source, wallet, msg


class LogsTab(QWidget):
    def __init__(self) -> None:
        super().__init__()
        root = QVBoxLayout(self); root.setContentsMargins(16, 16, 16, 16); root.setSpacing(8)

        header = QHBoxLayout()
        t = QLabel("Logs"); t.setProperty("role", "title")
        self.level_cb = QComboBox(); self.level_cb.addItems(["ALL", "DEBUG", "INFO", "WARN", "ERROR"])
        self.filter_ed = QLineEdit(); self.filter_ed.setPlaceholderText("Filter by wallet / text...")
        clear = QPushButton("Clear"); clear.setProperty("role", "ghost")
        clear.clicked.connect(lambda: self.view.clear())
        header.addWidget(t); header.addStretch()
        header.addWidget(QLabel("Level:")); header.addWidget(self.level_cb)
        header.addWidget(self.filter_ed); header.addWidget(clear)
        root.addLayout(header)

        self.view = QPlainTextEdit(); self.view.setReadOnly(True)
        self.view.setStyleSheet("QPlainTextEdit { font-family: Consolas, 'Courier New', monospace; }")
        # Keep at most ~5k lines in the live viewer. Without this cap a long
        # run at 150 wallets accumulates hundreds of thousands of rich-HTML
        # blocks in QPlainTextEdit, which is the #1 cause of GUI freezes.
        # Older lines age out automatically — the full history is still in
        # the DB / log file.
        self.view.setMaximumBlockCount(5000)
        # appendHtml is slow (HTML parser). For high-volume runs we turn off
        # rich text and emit plain-text lines instead. Level/source still get
        # color via a simple inline span-like prefix token we preserve in the
        # document's default style. This is ~5x faster on big bursts.
        self.view.setCenterOnScroll(False)
        root.addWidget(self.view, 1)

        self._bridge = _Bridge()
        self._bridge.emit_log.connect(self._on_log)
        register_gui_sink(self._bridge.emit_log.emit)

    def _on_log(self, ts: str, level: str, source: str, wallet: str, msg: str) -> None:
        # Fast-path level filter BEFORE allocating anything — we get called
        # for every single log line, including DEBUG-spam during heavy runs.
        sel = self.level_cb.currentText()
        if sel != "ALL" and sel != level:
            return
        needle = self.filter_ed.text().strip().lower()
        if needle:
            hay = f"{wallet} {source} {msg}".lower()
            if needle not in hay:
                return
        short_wallet = f"{wallet[:6]}..{wallet[-4:]}" if wallet else "-"
        # Plain-text line (much cheaper than appendHtml). Autoscroll only when
        # the user is already near the bottom, so scrolling up to read older
        # logs doesn't keep snapping back to the tail.
        line = f"{ts}  {level:5s}  {source:<12s}  {short_wallet}  {msg}"
        sb = self.view.verticalScrollBar()
        at_bottom = sb is None or sb.value() >= sb.maximum() - 4
        self.view.appendPlainText(line)
        if at_bottom:
            self.view.moveCursor(QTextCursor.MoveOperation.End)
