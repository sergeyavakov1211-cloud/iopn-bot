"""Settings tab — captcha keys, Telegram, concurrency, humanisation knobs."""
from __future__ import annotations

from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel,
    QLineEdit, QPushButton, QSpinBox, QVBoxLayout, QWidget,
)

from core.config import settings
from core.logger import info
from services.settings_store import save_settings


class SettingsTab(QWidget):
    def __init__(self) -> None:
        super().__init__()
        root = QVBoxLayout(self); root.setContentsMargins(16, 16, 16, 16); root.setSpacing(12)
        t = QLabel("Settings"); t.setProperty("role", "title"); root.addWidget(t)

        # ---------------- Services group ----------------
        svc_box = QGroupBox("Services")
        svc = QFormLayout(svc_box)
        self.captcha_provider = QComboBox(); self.captcha_provider.addItems(["2captcha", "anticaptcha"])
        self.captcha_provider.setCurrentText(settings.captcha_provider)
        self.captcha_key = QLineEdit(settings.captcha_api_key)
        self.captcha_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.tg_token = QLineEdit(settings.telegram_bot_token); self.tg_token.setEchoMode(QLineEdit.EchoMode.Password)
        self.tg_chat  = QLineEdit(settings.telegram_chat_id)
        svc.addRow("Captcha provider:", self.captcha_provider)
        svc.addRow("Captcha API key:", self.captcha_key)
        svc.addRow("Telegram bot token:", self.tg_token)
        svc.addRow("Telegram chat id:", self.tg_chat)
        root.addWidget(svc_box)

        # ---------------- Concurrency group ----------------
        conc_box = QGroupBox("Concurrency")
        conc = QFormLayout(conc_box)
        self.workers = QSpinBox(); self.workers.setRange(1, 100); self.workers.setValue(settings.concurrent_workers)
        self.delay_min = QSpinBox(); self.delay_min.setRange(0, 3600); self.delay_min.setValue(settings.min_delay_between_accounts)
        self.delay_max = QSpinBox(); self.delay_max.setRange(0, 3600); self.delay_max.setValue(settings.max_delay_between_accounts)
        conc.addRow("Parallel workers:", self.workers)
        conc.addRow("Stagger between accounts — min (sec):", self.delay_min)
        conc.addRow("Stagger between accounts — max (sec):", self.delay_max)
        root.addWidget(conc_box)

        # ---------------- Humanisation group ----------------
        hum_box = QGroupBox("Humanisation / anti-cluster")
        hum = QFormLayout(hum_box)
        self.tx_delay_min = QSpinBox(); self.tx_delay_min.setRange(0, 7200); self.tx_delay_min.setValue(settings.tx_delay_min)
        self.tx_delay_max = QSpinBox(); self.tx_delay_max.setRange(0, 7200); self.tx_delay_max.setValue(settings.tx_delay_max)
        tx_row = QHBoxLayout()
        tx_row.addWidget(QLabel("["))
        tx_row.addWidget(self.tx_delay_min)
        tx_row.addWidget(QLabel("  —  "))
        tx_row.addWidget(self.tx_delay_max)
        tx_row.addWidget(QLabel("] sec"))
        tx_row.addStretch()
        tx_wrap = QWidget(); tx_wrap.setLayout(tx_row)
        self.claim_jitter_min = QSpinBox(); self.claim_jitter_min.setRange(0, 3600); self.claim_jitter_min.setValue(settings.claim_jitter_min)
        self.claim_jitter_max = QSpinBox(); self.claim_jitter_max.setRange(0, 3600); self.claim_jitter_max.setValue(settings.claim_jitter_max)
        self.skip_day = QSpinBox(); self.skip_day.setRange(0, 100); self.skip_day.setValue(settings.skip_day_percent)
        self.fatigue = QSpinBox(); self.fatigue.setRange(0, 120); self.fatigue.setValue(settings.fatigue_seconds_per_task)
        self.shuffle = QCheckBox("Shuffle task order independently for each wallet")
        self.shuffle.setChecked(settings.shuffle_tasks_per_wallet)

        # Lesson-read delay (the BIG one: time spent "reading" inside a quiz
        # between /start and /submit). This is the main reason a wallet can
        # feel slow — exposing it so users can tune it down.
        self.lesson_read_min = QSpinBox(); self.lesson_read_min.setRange(0, 7200)
        self.lesson_read_min.setValue(settings.lesson_read_delay_min)
        self.lesson_read_max = QSpinBox(); self.lesson_read_max.setRange(0, 7200)
        self.lesson_read_max.setValue(settings.lesson_read_delay_max)
        lr_row = QHBoxLayout()
        lr_row.addWidget(QLabel("["))
        lr_row.addWidget(self.lesson_read_min)
        lr_row.addWidget(QLabel("  —  "))
        lr_row.addWidget(self.lesson_read_max)
        lr_row.addWidget(QLabel("] sec"))
        lr_row.addStretch()
        lr_wrap = QWidget(); lr_wrap.setLayout(lr_row)

        hum.addRow("Pause between modules [min — max]:", tx_wrap)
        hum.addRow("Lesson read delay (inside quiz) [min — max]:", lr_wrap)
        hum.addRow("Post-submit jitter before claim — min (sec):", self.claim_jitter_min)
        hum.addRow("Post-submit jitter before claim — max (sec):", self.claim_jitter_max)
        hum.addRow("% wallets that 'take a day off' per run:", self.skip_day)
        hum.addRow("Fatigue: + seconds per previously done task:", self.fatigue)
        hum.addRow("", self.shuffle)
        root.addWidget(hum_box)

        # ---------------- Anti-sybil group (Serbia residential) ----------------
        sybil_box = QGroupBox("Anti-sybil (Serbia residential proxies)")
        sybil = QFormLayout(sybil_box)
        self.warmup = QCheckBox("Warm-up: prefetch learn.iopn.tech before auth/quiz")
        self.warmup.setChecked(settings.warmup_enabled)
        self.proxy_rpc = QCheckBox("Route on-chain RPC through each wallet's proxy")
        self.proxy_rpc.setChecked(settings.proxy_rpc_enabled)
        self.tls_impersonate = QCheckBox("Chrome TLS/JA3 impersonation (curl_cffi)")
        self.tls_impersonate.setChecked(settings.tls_impersonate_enabled)
        self.captcha_proxy = QCheckBox("Route captcha provider API through wallet proxy")
        self.captcha_proxy.setChecked(settings.captcha_via_proxy)
        self.proxy_failover = QSpinBox()
        self.proxy_failover.setRange(0, 10)
        self.proxy_failover.setValue(settings.proxy_failover_attempts)
        self.active_hours = QCheckBox("Only run during active hours (Europe/Belgrade)")
        self.active_hours.setChecked(settings.active_hours_enabled)
        self.active_start = QSpinBox()
        self.active_start.setRange(0, 23)
        self.active_start.setValue(settings.active_hours_start)
        self.active_end = QSpinBox()
        self.active_end.setRange(1, 24)
        self.active_end.setValue(settings.active_hours_end)
        ah_row = QHBoxLayout()
        ah_row.addWidget(QLabel("["))
        ah_row.addWidget(self.active_start)
        ah_row.addWidget(QLabel("  —  "))
        ah_row.addWidget(self.active_end)
        ah_row.addWidget(QLabel("] h (Belgrade)"))
        ah_row.addStretch()
        ah_wrap = QWidget()
        ah_wrap.setLayout(ah_row)
        sybil.addRow("", self.warmup)
        sybil.addRow("", self.tls_impersonate)
        sybil.addRow("", self.captcha_proxy)
        sybil.addRow("", self.proxy_rpc)
        sybil.addRow("Proxy failover attempts:", self.proxy_failover)
        sybil.addRow("", self.active_hours)
        sybil.addRow("Active hours window:", ah_wrap)
        root.addWidget(sybil_box)

        # ---------------- On-chain group ----------------
        oc_box = QGroupBox("On-chain")
        oc = QFormLayout(oc_box)
        self.rc_timeout = QSpinBox(); self.rc_timeout.setRange(60, 1800)
        self.rc_timeout.setValue(settings.onchain_receipt_timeout_sec)
        self.rc_timeout.setToolTip(
            "Maximum seconds to poll the RPC for the claim tx receipt before "
            "falling back to the backend confirm-claim endpoint. "
            "Recommended: 300-600 on the IOPN testnet."
        )
        self.cf_fallback = QSpinBox(); self.cf_fallback.setRange(0, 1800)
        self.cf_fallback.setValue(settings.onchain_confirm_fallback_sec)
        self.cf_fallback.setToolTip(
            "After a local receipt timeout, how long (sec) to keep retrying "
            "the backend confirm-claim endpoint. The backend's indexer "
            "typically needs a bit longer than RPC polling."
        )
        oc.addRow("Receipt poll timeout (sec):", self.rc_timeout)
        oc.addRow("Confirm-claim fallback window (sec):", self.cf_fallback)
        root.addWidget(oc_box)

        # ---------------- Telegram notifications group ----------------
        tg_box = QGroupBox("Telegram notifications")
        tg = QFormLayout(tg_box)
        self.notify_per_task = QCheckBox(
            "Send a detailed message after each wallet finishes all its tasks")
        self.notify_per_task.setChecked(settings.notify_per_task)
        tg.addRow("", self.notify_per_task)
        root.addWidget(tg_box)

        # ---------------- Swaps group (OpnSwap placeholder) ----------------
        sw_box = QGroupBox("Swaps (OpnSwap) — used once enabled")
        sw = QFormLayout(sw_box)
        self.swap_min = QSpinBox(); self.swap_min.setRange(1, 100); self.swap_min.setValue(settings.swap_percent_min)
        self.swap_max = QSpinBox(); self.swap_max.setRange(1, 100); self.swap_max.setValue(settings.swap_percent_max)
        sw.addRow("Swap amount — min % of balance:", self.swap_min)
        sw.addRow("Swap amount — max % of balance:", self.swap_max)
        root.addWidget(sw_box)

        row = QHBoxLayout()
        save = QPushButton("Save"); save.clicked.connect(self._save)
        row.addStretch(); row.addWidget(save)
        root.addLayout(row); root.addStretch()

    def _save(self) -> None:
        settings.captcha_provider = self.captcha_provider.currentText()
        settings.captcha_api_key = self.captcha_key.text().strip()
        settings.telegram_bot_token = self.tg_token.text().strip()
        settings.telegram_chat_id = self.tg_chat.text().strip()
        settings.concurrent_workers = self.workers.value()
        settings.min_delay_between_accounts = self.delay_min.value()
        settings.max_delay_between_accounts = self.delay_max.value()

        # validate ranges
        if self.tx_delay_min.value() > self.tx_delay_max.value():
            self.tx_delay_max.setValue(self.tx_delay_min.value())
        if self.lesson_read_min.value() > self.lesson_read_max.value():
            self.lesson_read_max.setValue(self.lesson_read_min.value())
        if self.claim_jitter_min.value() > self.claim_jitter_max.value():
            self.claim_jitter_max.setValue(self.claim_jitter_min.value())
        if self.swap_min.value() > self.swap_max.value():
            self.swap_max.setValue(self.swap_min.value())

        settings.tx_delay_min = self.tx_delay_min.value()
        settings.tx_delay_max = self.tx_delay_max.value()
        settings.lesson_read_delay_min = self.lesson_read_min.value()
        settings.lesson_read_delay_max = self.lesson_read_max.value()
        settings.claim_jitter_min = self.claim_jitter_min.value()
        settings.claim_jitter_max = self.claim_jitter_max.value()
        settings.skip_day_percent = self.skip_day.value()
        settings.fatigue_seconds_per_task = self.fatigue.value()
        settings.shuffle_tasks_per_wallet = self.shuffle.isChecked()
        settings.swap_percent_min = self.swap_min.value()
        settings.swap_percent_max = self.swap_max.value()
        settings.notify_per_task = self.notify_per_task.isChecked()
        settings.onchain_receipt_timeout_sec = self.rc_timeout.value()
        settings.onchain_confirm_fallback_sec = self.cf_fallback.value()
        settings.warmup_enabled = self.warmup.isChecked()
        settings.tls_impersonate_enabled = self.tls_impersonate.isChecked()
        settings.captcha_via_proxy = self.captcha_proxy.isChecked()
        settings.proxy_rpc_enabled = self.proxy_rpc.isChecked()
        settings.proxy_failover_attempts = self.proxy_failover.value()
        settings.active_hours_enabled = self.active_hours.isChecked()
        settings.active_hours_start = self.active_start.value()
        settings.active_hours_end = self.active_end.value()
        settings.active_hours_timezone = "Europe/Belgrade"

        try:
            save_settings()
            info("Settings saved (persisted to disk)", source="settings")
        except Exception as ex:
            info(f"Settings saved in-memory, but persisting failed: {ex}",
                 source="settings")
