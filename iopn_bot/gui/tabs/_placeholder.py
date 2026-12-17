"""Placeholder tab factory — real implementations come in later stages."""
from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QLabel, QVBoxLayout, QWidget


class PlaceholderTab(QWidget):
    def __init__(self, title: str, description: str) -> None:
        super().__init__()
        v = QVBoxLayout(self); v.setContentsMargins(24, 24, 24, 24)
        t = QLabel(title); t.setProperty("role", "title")
        d = QLabel(description); d.setProperty("role", "subtitle"); d.setWordWrap(True)
        stub = QLabel("Implementation arrives in the next project stage.")
        stub.setProperty("role", "subtitle"); stub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        v.addWidget(t); v.addWidget(d); v.addSpacing(24); v.addWidget(stub); v.addStretch()
