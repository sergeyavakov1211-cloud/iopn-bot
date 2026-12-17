"""Persistent storage for user-facing Settings.

Saves everything the user can edit on the Settings / Runner tabs into a plain
JSON file next to the SQLite DB, so that settings survive app restarts.

The master password is **never** saved — it only lives in memory after the
user types it in the startup dialog.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from core.config import DATA_DIR, settings

SETTINGS_PATH: Path = DATA_DIR / "settings.json"

# Whitelist of attributes that are safe to persist. Anything not in this list
# is ignored on both save and load — this keeps secrets / runtime-only state
# (like master_password) out of the file.
_PERSISTED_KEYS: tuple[str, ...] = (
    "captcha_provider",
    "captcha_api_key",
    "telegram_bot_token",
    "telegram_chat_id",
    "concurrent_workers",
    "min_delay_between_accounts",
    "max_delay_between_accounts",
    "tx_delay_min",
    "tx_delay_max",
    "claim_jitter_min",
    "claim_jitter_max",
    "skip_day_percent",
    "shuffle_tasks_per_wallet",
    "fatigue_seconds_per_task",
    "swap_percent_min",
    "swap_percent_max",
    "swap_delay_min",
    "swap_delay_max",
    "swap_skip_percent",
    "swap_slippage_min_bps",
    "swap_slippage_max_bps",
    "lesson_read_delay_min",
    "lesson_read_delay_max",
    "notify_per_task",
    "onchain_receipt_timeout_sec",
    "onchain_confirm_fallback_sec",
    "warmup_enabled",
    "proxy_rpc_enabled",
    "proxy_failover_attempts",
    "active_hours_enabled",
    "active_hours_start",
    "active_hours_end",
    "active_hours_timezone",
    "tls_impersonate_enabled",
    "captcha_via_proxy",
)


def load_settings() -> None:
    """Load persisted settings into the global `settings` object.

    Safe to call before GUI starts. Silently ignores a missing file
    (first run) and any unknown keys (forward/back compat).
    """
    if not SETTINGS_PATH.exists():
        return
    try:
        data: dict[str, Any] = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
    except Exception:
        return
    for key, value in data.items():
        if key in _PERSISTED_KEYS and hasattr(settings, key):
            try:
                setattr(settings, key, value)
            except Exception:
                pass


def save_settings() -> None:
    """Write the persisted subset of `settings` to disk."""
    data: dict[str, Any] = {
        k: getattr(settings, k) for k in _PERSISTED_KEYS if hasattr(settings, k)
    }
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(SETTINGS_PATH)
