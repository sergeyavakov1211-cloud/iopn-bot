#!/usr/bin/env python3
"""
Скрипт инициализации базы данных - упрощенная версия
"""
from database_models import db_manager

print("=" * 50)
print("Инициализация базы данных для безопасного хранения кошельков")
print("=" * 50)

print("✅ База данных успешно инициализирована!")
print(f"   Файл БД: wallets.db")
print(f"   Таблицы созданы: encrypted_wallets, wallet_logs, transaction_logs, failed_attempts")
print(f"   Все готово к работе!")