# config.py
"""
Конфигурация системы OPN Testnet
"""

import os
from datetime import timedelta

# Безопасность
SECURITY_CONFIG = {
    "master_password_env": "OPN_MASTER_PASSWORD",  # Имя переменной окружения для мастер-пароля
    "encryption_algorithm": "AES-256-GCM",
    "key_derivation_iterations": 100000,
    "session_timeout": timedelta(hours=1),  # Таймаут сессии
}

# Сеть OPN Testnet
NETWORK_CONFIG = {
    "name": "OPN Testnet",
    "chain_id": 984,
    "rpc_url": "https://testnet-rpc.iopn.tech",
    "explorer_url": "https://testnet.iopn.tech",
    "faucet_url": "https://faucet.iopn.tech",
}

# Контракты OPNswap
DEX_CONFIG = {
    "router": "0xB489bce5c9c9364da2D1D1Bc5CE4274F63141885",
    "factory": "0x8860242B65611dfd077aEe26C3C7920813dF9208",
    "weth": "0x4200000000000000000000000000000000000006",
    
    "tokens": {
        "OPN": "0x0000000000000000000000000000000000000000",
        "WOPN": "0xbc022c9deb5af250a526321d16ef52e39b4dbd84",
        "OPNT": "0x2aEc1Db9197Ff284011A6A1d0752AD03F5782B0d",
    },
    
    "slippage": 15.0,
    "deadline_minutes": 60,
    "min_gas_price": 10,  # Gwei
}

# Автоматическое тестирование (ИСПРАВЛЕННЫЙ ВАРИАНТ)
AUTO_TEST_CONFIG = {
    "enabled": True,
    "test_count": 10,
    "min_amount": 0.001,
    "max_amount": 0.01,
    "random_paths": True,
    "retry_on_error": True,  # Добавлен отсутствующий ключ
    "max_retries": 3,
    "retry_delay": 30,
    "gas_multiplier": 1.25,
}

# База данных
DB_CONFIG = {
    "database_url": "sqlite:///data/wallets.db",
    "echo": False,  # Вывод SQL запросов
    "pool_pre_ping": True,
    "pool_recycle": 3600,
}

# Пути
PATHS = {
    "data_dir": "data",
    "backup_dir": "data/backups",
    "logs_dir": "data/logs",
    "session_file": "data/session.key",
}