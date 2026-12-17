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
        root.addWidget(self.view, 1)

        self._bridge = _Bridge()
        self._bridge.emit_log.connect(self._on_log)
        register_gui_sink(self._bridge.emit_log.emit)

    def _on_log(self, ts: str, level: str, source: str, wallet: str, msg: str) -> None:
        sel = self.level_cb.currentText()
        if sel != "ALL" and sel != level:
            return
        needle = self.filter_ed.text().strip().lower()
        hay = f"{wallet} {source} {msg}".lower()
        if needle and needle not in hay:
            return
        color = {"ERROR": "#ef4444", "WARN": "#f59e0b", "INFO": "#e6e9ef",
                 "DEBUG": "#94a3b8"}.get(level, "#e6e9ef")
        short_wallet = f"{wallet[:6]}..{wallet[-4:]}" if wallet else "-"
        line = f'<span style="color:#64748b">{ts}</span> ' \
               f'<span style="color:{color};font-weight:bold">{level:5s}</span> ' \
               f'<span style="color:#38bdf8">{source:<12s}</span> ' \
               f'<span style="color:#a78bfa">{short_wallet}</span> {msg}'
        self.view.appendHtml(line)
        self.view.moveCursor(QTextCursor.MoveOperation.End)
