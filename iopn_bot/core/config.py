"""Global configuration and constants for IOPN bot."""
from __future__ import annotations

import os
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
LOGS_DIR = DATA_DIR / "logs"
ASSETS_DIR = ROOT_DIR / "assets"

DATA_DIR.mkdir(parents=True, exist_ok=True)
LOGS_DIR.mkdir(parents=True, exist_ok=True)
ASSETS_DIR.mkdir(parents=True, exist_ok=True)

DB_PATH = DATA_DIR / "iopn.db"

# IOPN OPN Testnet (extracted from HAR: /api/config)
CHAIN_NAME = "OPN Testnet"
CHAIN_ID = 984
RPC_URL = "https://testnet-rpc.iopn.tech"
EXPLORER_URL = "https://testnet.iopn.tech"
NATIVE_CURRENCY = "OPN"
REWARD_CONTRACT = "0x26E85B1cF80f973B79794436161dd82913788B36"

# API hosts
FAUCET_BASE = "https://faucet.iopn.tech"
LEARN_BASE = "https://learn.iopn.tech"
SWAP_BASE = "https://swap.iopn.tech"

# Default HTTP behavior
DEFAULT_TIMEOUT = 30
DEFAULT_RETRIES = 3
DEFAULT_RETRY_BASE_DELAY = 2.0

# Human-like delays (seconds)
LESSON_READ_DELAY = (60, 180)
BETWEEN_ACCOUNTS_DELAY = (5, 20)
BETWEEN_TASKS_DELAY = (3, 10)

# Runner limits
MAX_CONCURRENT_WORKERS = 50

# Ipify check URL for proxy
IP_CHECK_URL = "https://api.ipify.org?format=json"


class Settings:
    """Runtime settings kept in memory (fed from Settings tab)."""

    master_password: str | None = None
    captcha_api_key: str = os.getenv("CAPTCHA_API_KEY", "")
    captcha_provider: str = os.getenv("CAPTCHA_PROVIDER", "2captcha")  # 2captcha | anticaptcha
    telegram_bot_token: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
    telegram_chat_id: str = os.getenv("TELEGRAM_CHAT_ID", "")
    concurrent_workers: int = 3
    min_delay_between_accounts: int = 30
    max_delay_between_accounts: int = 120

    # --- Humanisation / anti-cluster (tuned for RS residential proxies) ---
    # seconds between two sequential tasks of the same wallet
    tx_delay_min: int = 60
    tx_delay_max: int = 180
    # extra "reading" jitter between quiz submit and on-chain claim
    claim_jitter_min: int = 30
    claim_jitter_max: int = 120
    # % of wallets that randomly "take the day off" for each run (0..100)
    skip_day_percent: int = 20
    # shuffle the task order for each wallet independently
    shuffle_tasks_per_wallet: bool = True
    # accumulated "fatigue": after each task, add this many seconds per previous task
    fatigue_seconds_per_task: int = 5

    # --- Anti-sybil extras ---
    warmup_enabled: bool = True
    proxy_rpc_enabled: bool = True
    proxy_failover_attempts: int = 2
    active_hours_enabled: bool = True
    active_hours_start: int = 8
    active_hours_end: int = 23
    active_hours_timezone: str = "Europe/Belgrade"
    tls_impersonate_enabled: bool = True
    captcha_via_proxy: bool = True

    # --- GitHub faucet linking (Playwright OAuth) ---
    github_link_headless: bool = True
    github_link_timeout_sec: int = 120

    # --- Lesson read-delay (between /start and /submit inside a single quiz) ---
    # This is the "I'm reading the lesson" pause and is the biggest contributor
    # to a wallet feeling slow. Defaults mirror the original hard-coded 60..180s.
    lesson_read_delay_min: int = 60
    lesson_read_delay_max: int = 180

    # --- Telegram notifications ---
    # If True, send a message per (wallet, task) with SUCCESS / FAILED.
    notify_per_task: bool = True

    # --- On-chain ---
    # How long we poll for the claim-tx receipt locally before giving up.
    # IOPN testnet occasionally takes 3-5 min to include a tx under load;
    # 180s was too aggressive and produced false "receipt timeout" errors
    # while the tx actually landed. If the local poll still times out we
    # fall back to the backend confirm-claim endpoint (which has its own
    # indexer), so increasing this mainly trades CPU for fewer false fails.
    onchain_receipt_timeout_sec: int = 420
    # After a local receipt timeout, how long (additional) to keep trying
    # the backend confirm-claim endpoint. The backend's indexer typically
    # needs a bit more time than our own RPC poll, so this covers the gap.
    onchain_confirm_fallback_sec: int = 300

    # --- OPNswap (swap.iopn.tech) ---
    swap_percent_min: int = 3
    swap_percent_max: int = 12
    swap_delay_min: int = 45
    swap_delay_max: int = 180
    swap_skip_percent: int = 15
    swap_slippage_min_bps: int = 50
    swap_slippage_max_bps: int = 250


settings = Settings()
