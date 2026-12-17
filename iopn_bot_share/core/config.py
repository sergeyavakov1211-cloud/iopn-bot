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
    concurrent_workers: int = 10
    min_delay_between_accounts: int = 5
    max_delay_between_accounts: int = 20

    # --- Humanisation / anti-cluster ---
    # seconds between two sequential tasks of the same wallet
    tx_delay_min: int = 30
    tx_delay_max: int = 180
    # extra "reading" jitter between quiz submit and on-chain claim
    claim_jitter_min: int = 30
    claim_jitter_max: int = 300
    # % of wallets that randomly "take the day off" for each run (0..100)
    skip_day_percent: int = 0
    # shuffle the task order for each wallet independently
    shuffle_tasks_per_wallet: bool = True
    # accumulated "fatigue": after each task, add this many seconds per previous task
    fatigue_seconds_per_task: int = 0

    # --- Lesson read-delay (between /start and /submit inside a single quiz) ---
    # This is the "I'm reading the lesson" pause and is the biggest contributor
    # to a wallet feeling slow. Defaults mirror the original hard-coded 60..180s.
    lesson_read_delay_min: int = 60
    lesson_read_delay_max: int = 180

    # --- Telegram notifications ---
    # If True, send a message per (wallet, task) with SUCCESS / FAILED.
    notify_per_task: bool = True

    # --- Swaps placeholder (OpnSwap module will use these once enabled) ---
    # range of swap fraction (% of balance) per trade, as [min%, max%]
    swap_percent_min: int = 5
    swap_percent_max: int = 25


settings = Settings()
