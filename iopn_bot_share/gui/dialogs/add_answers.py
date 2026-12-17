"""Dialog for adding verified quiz answers manually (one per line)."""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtWidgets import (
    QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
    QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QVBoxLayout,
)

from services.har_service import add_manual_answers


class AddAnswersDialog(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Add verified quiz answers")
        self.setMinimumSize(720, 520)

        root = QVBoxLayout(self); root.setContentsMargins(16, 16, 16, 12)
        title = QLabel("Add correct answer texts"); title.setProperty("role", "title")
        root.addWidget(title)
        hint = QLabel(
            "Paste the correct answer texts, one per line. The bot will match them "
            "to question IDs fresh from the provided HAR files (quiz IDs are randomised "
            "per request, so the bank is keyed by question text)."
        )
        hint.setWordWrap(True); hint.setProperty("role", "subtitle")
        root.addWidget(hint)

        form = QFormLayout()
        self.lesson_cb = QComboBox(); self.lesson_cb.setEditable(True)
        self.lesson_cb.addItems([f"week1-lesson{i}" for i in range(1, 11)])
        self.lesson_cb.setCurrentText("week1-lesson1")
        form.addRow("Lesson id:", self.lesson_cb)

        row = QHBoxLayout()
        self.har_path = QLineEdit()
        self.har_path.setPlaceholderText("Path(s) to HAR file(s), separated by ;")
        btn = QPushButton("Browse…"); btn.setProperty("role", "ghost")
        btn.clicked.connect(self._browse)
        row.addWidget(self.har_path, 1); row.addWidget(btn)
        form.addRow("HAR files (for fresh qid→oid map):", row)
        root.addLayout(form)

        self.editor = QPlainTextEdit()
        self.editor.setPlaceholderText("Internet of People powered by networks\nNG9 Holding from Abu Dhabi\n...")
        root.addWidget(self.editor, 1)

        self.result_label = QLabel(""); self.result_label.setProperty("role", "subtitle")
        self.result_label.setWordWrap(True)
        root.addWidget(self.result_label)

        btns = QHBoxLayout()
        cancel = QPushButton("Cancel"); cancel.setProperty("role", "ghost")
        cancel.clicked.connect(self.reject)
        apply_ = QPushButton("Apply")
        apply_.clicked.connect(self._apply)
        btns.addStretch(); btns.addWidget(cancel); btns.addWidget(apply_)
        root.addLayout(btns)

    def _browse(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self, "Select HAR files", str(Path.home()), "HAR (*.har);;All files (*)"
        )
        if files:
            self.har_path.setText(";".join(files))

    def _apply(self) -> None:
        lesson_id = self.lesson_cb.currentText().strip()
        lines = [l.strip() for l in self.editor.toPlainText().splitlines() if l.strip()]
        if not lesson_id or not lines:
            QMessageBox.warning(self, "Error", "Lesson id and at least one answer line are required.")
            return
        har_files = [p for p in self.har_path.text().split(";") if p.strip()]
        try:
            res = add_manual_answers(lesson_id, lines, har_files=har_files or None)
        except Exception as ex:
            QMessageBox.critical(self, "Error", str(ex)); return
        matched = len(res["matched"]); unmatched = len(res["unmatched"])
        msg = f"Matched {matched}, unmatched {unmatched}."
        if res["unmatched"]:
            msg += "\nUnmatched:\n  - " + "\n  - ".join(res["unmatched"][:10])
        self.result_label.setText(msg)
        if unmatched == 0:
            QMessageBox.information(self, "Success", msg); self.accept()
