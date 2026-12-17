"""IOPN Testnet multi-account bot — entry point.

Uses qasync to run a single asyncio event loop shared by PyQt6.
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_API", "pyqt6")

# Load .env (if present) BEFORE importing core.config, so that settings can
# pick up CAPTCHA_API_KEY / TELEGRAM_* / etc. from environment.
try:
    from dotenv import load_dotenv  # type: ignore
    load_dotenv(Path(__file__).with_name(".env"))
except Exception:
    pass

import qasync  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from core.config import settings  # noqa: E402
from core.db import init_db  # noqa: E402
from core.logger import info  # noqa: E402
from gui.dialogs.master_password import MasterPasswordDialog  # noqa: E402
from gui.main_window import MainWindow  # noqa: E402
from services.bootstrap_service import bootstrap_from_files  # noqa: E402
from services.settings_store import load_settings  # noqa: E402


def _apply_env_overrides() -> None:
    """Let .env override a couple of user-facing settings on startup so a
    fresh install can run without opening the Settings tab."""
    v = os.environ.get("CAPTCHA_PROVIDER")
    if v:
        settings.captcha_provider = v.strip()
    v = os.environ.get("CAPTCHA_API_KEY")
    if v:
        settings.captcha_api_key = v.strip()
    v = os.environ.get("TELEGRAM_BOT_TOKEN")
    if v:
        settings.telegram_bot_token = v.strip()
    v = os.environ.get("TELEGRAM_CHAT_ID")
    if v:
        settings.telegram_chat_id = v.strip()


def main() -> int:
    init_db()

    # Load persisted settings BEFORE building the GUI so widgets show the
    # last-saved values instead of defaults.
    try:
        load_settings()
    except Exception as ex:
        # Should never happen (load is defensive), but never block startup.
        print(f"[warn] failed to load settings.json: {ex}", file=sys.stderr)

    app = QApplication(sys.argv)
    app.setApplicationName("IOPN Bot")

    # master password dialog
    pw_dialog = MasterPasswordDialog()
    if pw_dialog.exec() != pw_dialog.DialogCode.Accepted or not pw_dialog.password:
        return 0
    settings.master_password = pw_dialog.password
    _apply_env_overrides()
    info("App started", source="app")

    # Auto-import wallets.txt / proxies.txt if present (safe, idempotent).
    try:
        bootstrap_from_files(auto_bind=True)
    except Exception as ex:
        info(f"bootstrap skipped: {ex}", source="app")

    # qasync loop glues PyQt6 + asyncio together
    loop = qasync.QEventLoop(app)
    asyncio.set_event_loop(loop)

    win = MainWindow()
    win.show()

    with loop:
        try:
            loop.run_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
