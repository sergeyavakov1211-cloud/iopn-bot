"""Modern dark-themed Qt stylesheet for IOPN bot."""

DARK_QSS = """
* { font-family: "Segoe UI", "SF Pro Text", Arial; font-size: 10pt; }
QMainWindow, QDialog, QWidget { background: #0f1420; color: #e6e9ef; }
QTabWidget::pane { border: 1px solid #1e2636; border-radius: 6px; background: #131a2a; }
QTabBar::tab {
    background: #131a2a; color: #a9b0c0; padding: 9px 20px;
    border: 1px solid #1e2636; border-bottom: none;
    border-top-left-radius: 6px; border-top-right-radius: 6px;
}
QTabBar::tab:selected { background: #1e2636; color: #ffffff; border-bottom: 2px solid #4f8cff; }
QTabBar::tab:hover { background: #1a2134; }

QPushButton {
    background: #2563eb; color: #ffffff; border: none;
    padding: 8px 16px; border-radius: 6px; font-weight: 600;
}
QPushButton:hover  { background: #1d4ed8; }
QPushButton:pressed{ background: #1e40af; }
QPushButton:disabled { background: #334155; color: #94a3b8; }
QPushButton[role="danger"]  { background: #dc2626; }
QPushButton[role="danger"]:hover { background: #b91c1c; }
QPushButton[role="ghost"]   { background: #1e2636; color: #e6e9ef; }
QPushButton[role="ghost"]:hover { background: #293349; }

QLineEdit, QTextEdit, QPlainTextEdit, QSpinBox, QComboBox {
    background: #0b1120; color: #e6e9ef; border: 1px solid #1e2636;
    padding: 6px 8px; border-radius: 6px;
}
QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus, QSpinBox:focus, QComboBox:focus {
    border: 1px solid #4f8cff;
}

QTableView, QTableWidget {
    background: #0b1120; alternate-background-color: #111827;
    gridline-color: #1e2636; selection-background-color: #1e40af;
    selection-color: #ffffff; border: 1px solid #1e2636; border-radius: 6px;
}
QHeaderView::section {
    background: #1e2636; color: #e6e9ef; padding: 7px;
    border: none; border-right: 1px solid #0f1420;
}

QProgressBar {
    background: #1e2636; border: none; border-radius: 6px; height: 14px; text-align: center; color: white;
}
QProgressBar::chunk { background: #22c55e; border-radius: 6px; }

QStatusBar { background: #0b1120; color: #94a3b8; }

QLabel[role="title"]    { font-size: 18pt; font-weight: 700; }
QLabel[role="subtitle"] { color: #94a3b8; }
QLabel[role="kpi"]      { font-size: 22pt; font-weight: 700; color: #4f8cff; }
"""
