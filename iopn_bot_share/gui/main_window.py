"""Main application window — 7 tabs as per spec."""
from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QLabel, QMainWindow, QStatusBar, QTabWidget

from .style import DARK_QSS
from .tabs.dashboard_tab import DashboardTab
from .tabs.logs_tab import LogsTab
from .tabs.proxies_tab import ProxiesTab
from .tabs.runner_tab import RunnerTab
from .tabs.settings_tab import SettingsTab
from .tabs.tasks_tab import TasksTab
from .tabs.wallets_tab import WalletsTab


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("IOPN Testnet Bot — Multi-Account Farmer")
        self.setMinimumSize(1280, 780)
        self.setStyleSheet(DARK_QSS)

        tabs = QTabWidget()
        tabs.setMovable(False); tabs.setDocumentMode(True)

        tabs.addTab(DashboardTab(), "Dashboard")
        tabs.addTab(WalletsTab(), "Wallets")
        tabs.addTab(ProxiesTab(), "Proxies")
        tabs.addTab(TasksTab(), "Tasks")
        tabs.addTab(RunnerTab(), "Runner")
        tabs.addTab(LogsTab(), "Logs")
        tabs.addTab(SettingsTab(), "Settings")

        self.setCentralWidget(tabs)

        bar = QStatusBar()
        bar.addPermanentWidget(QLabel("OPN Testnet • chain 984 • rpc testnet-rpc.iopn.tech"))
        self.setStatusBar(bar)
