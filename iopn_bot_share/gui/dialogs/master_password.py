"""Master-password dialog: creates new password on first run or verifies existing."""
from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog, QLabel, QLineEdit, QPushButton, QVBoxLayout, QMessageBox,
)

from core.crypto import encrypt, verify_password
from core.db import get_session
from core.models import AppMeta

_PROBE_KEY = "master_probe"
_PROBE_PLAINTEXT = "IOPN_MASTER_OK"


class MasterPasswordDialog(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("IOPN Bot — Master password")
        self.setMinimumWidth(420)
        self.password: str | None = None

        self._probe = self._load_probe()
        self.is_first_run = self._probe is None

        layout = QVBoxLayout(self)
        title = QLabel("Create master password" if self.is_first_run else "Enter master password")
        title.setProperty("role", "title")
        layout.addWidget(title)

        subtitle = QLabel(
            "Used to encrypt private keys / seed phrases in the local database."
            if self.is_first_run else
            "Required to decrypt wallet secrets for this session."
        )
        subtitle.setProperty("role", "subtitle")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        self.pwd = QLineEdit()
        self.pwd.setEchoMode(QLineEdit.EchoMode.Password)
        self.pwd.setPlaceholderText("Master password (min 8 chars)")
        layout.addWidget(self.pwd)

        if self.is_first_run:
            self.pwd2 = QLineEdit()
            self.pwd2.setEchoMode(QLineEdit.EchoMode.Password)
            self.pwd2.setPlaceholderText("Repeat password")
            layout.addWidget(self.pwd2)
        else:
            self.pwd2 = None

        ok = QPushButton("Continue")
        ok.clicked.connect(self._submit)
        layout.addWidget(ok)

        self.setModal(True)
        self.pwd.setFocus()

    @staticmethod
    def _load_probe() -> str | None:
        with get_session() as s:
            row = s.get(AppMeta, _PROBE_KEY)
            return row.value if row else None

    def _submit(self) -> None:
        pw = self.pwd.text().strip()
        if len(pw) < 8:
            QMessageBox.warning(self, "Error", "Password must be at least 8 characters.")
            return

        if self.is_first_run:
            if pw != (self.pwd2.text() if self.pwd2 else ""):
                QMessageBox.warning(self, "Error", "Passwords do not match.")
                return
            blob = encrypt(_PROBE_PLAINTEXT, pw)
            with get_session() as s:
                s.add(AppMeta(key=_PROBE_KEY, value=blob))
            self.password = pw
            self.accept()
            return

        if not verify_password(self._probe or "", pw):
            QMessageBox.critical(self, "Error", "Wrong master password.")
            self.pwd.clear()
            return
        self.password = pw
        self.accept()
