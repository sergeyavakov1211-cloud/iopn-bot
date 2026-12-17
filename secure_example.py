"""
Пример использования безопасной системы с БД и шифрованием
"""
import asyncio
import os
from datetime import datetime, timezone
from eth_account import Account as EthAccount
from crypto_manager import CryptoManager, KeyVault
from secure_ion_client import SecureIONClient, SecurityAuditor
from database_models import db_manager

# В продакшене получайте из переменных окружения!
MASTER_PASSWORD = os.getenv('MASTER_PASSWORD', 'YourSuperSecurePassword123!')

async def demo_secure_system():
    """Демонстрация работы безопасной системы"""
    
    print("🔐 Инициализация безопасной системы...")
    
    # 1. Инициализация менеджеров
    crypto = CryptoManager(master_password=MASTER_PASSWORD)
    key_vault = KeyVault(crypto_manager=crypto, db_manager=db_manager)
    
    # 2. Создание тестового кошелька
    print("\n📋 Создание тестового кошелька...")
    test_account = EthAccount.create()
    private_key = test_account.key.hex()
    address = test_account.address
    
    # 3. Сохранение кошелька в защищенное хранилище
    wallet_id = key_vault.store_wallet(
        private_key=private_key,
        address=address,
        network='opn_testnet'
    )
    
    if not wallet_id:
        print("❌ Ошибка сохранения кошелька")
        return
    
    print(f"✅ Кошелек сохранен в БД с ID: {wallet_id}")
    print(f"   Адрес: {address}")
    print(f"   Приватный ключ безопасно зашифрован")
    
    # 4. Инициализация безопасного клиента
    print("\n🚀 Инициализация безопасного клиента...")
    try:
        client = SecureIONClient(
            wallet_id=wallet_id,
            crypto_manager=crypto,
            key_vault=key_vault,
            request_ip='127.0.0.1'  # В реальном приложении получайте из запроса
        )
        
        print(f"✅ Клиент инициализирован для {client.wallet_address}")
        
        # 5. Проверка баланса
        print("\n💰 Проверка баланса...")
        balance = await client.get_balance()
        print(f"   Баланс: {balance['formatted']}")
        
        # 6. Запрос фаусета (если баланс 0)
        if balance['opn'] == 0:
            print("\n🪣 Запрос тестовых токенов с фаусета...")
            faucet_info = await client.request_faucet()
            
            if faucet_info.get('success'):
                if faucet_info.get('requires_captcha'):
                    print("   ⚠️ Фаусет требует капчу (ручной ввод)")
                    print(f"   🔗 Ссылка: {faucet_info['faucet_url']}")
                    print(f"   📝 Адрес для ввода: {faucet_info['wallet_address']}")
                    print(f"   📋 Инструкции:")
                    for instruction in faucet_info['instructions']:
                        print(f"      {instruction}")
                    
                    # Предлагаем запустить помощник
                    choice = input("\n   Запустить помощник для фаусета? (y/n): ")
                    if choice.lower() == 'y':
                        import subprocess
                        subprocess.run(['python', 'faucet_helper.py', client.wallet_address])
        
        # 7. Подпись тестового сообщения
        print("\n🖋️ Тест подписи сообщения...")
        message = f"Тестовая подпись {datetime.now(timezone.utc).isoformat()}"  # Исправлено
        signature = await client.sign_message(message)
        
        if signature:
            print(f"   ✅ Сообщение подписано")
            print(f"   Сигнатура (первые 50 символов): {signature[:50]}...")
        
        # 8. Проверка безопасности
        print("\n🔍 Проверка безопасности системы...")
        try:
            auditor = SecurityAuditor(db_manager)
            security_report = auditor.generate_security_report()
            
            print(f"   Всего кошельков: {security_report['total_wallets']}")
            print(f"   Активных: {security_report['active_wallets']}")
            print(f"   Заблокированных IP: {security_report['blocked_ips']}")
            print(f"   Успешность транзакций: {security_report['success_rate']}")
            
            # 9. Проверка подозрительной активности
            suspicious = auditor.check_suspicious_activity(hours=1)
            print(f"   Неудачных попыток доступа (за час): {suspicious['failed_attempts']}")
            
            if suspicious['blocked_ips']:
                print(f"   Заблокированные IP: {', '.join(suspicious['blocked_ips'])}")
                
        except Exception as e:
            print(f"   ⚠️ Ошибка аудита безопасности: {e}")
        
        print("\n✅ Демонстрация завершена!")
        print(f"   Все действия записаны в БД с шифрованием")
        print(f"   Приватный ключ никогда не хранится в открытом виде")
        
    except Exception as e:
        print(f"❌ Ошибка: {e}")
 # 10. Демонстрация свапов (если есть баланс)
    if balance['opn'] > 0.1:
     print("\n💱 ДОСТУПНЫ СВАПЫ НА OPNswap")
    
    choice = input("   Подключиться к OPNswap? (y/n): ")
    if choice.lower() == 'y':
        try:
            from opnswap_integration import OPNSwap
            
            # Получаем приватный ключ из вашей системы
            private_key = key_vault.retrieve_wallet(wallet_id, '127.0.0.1')
            
            if private_key:
                swap = OPNSwap(private_key=private_key)
                
                # Получаем котировку
                quote = await swap.get_quote(0.01, "OPN", "USDC")
                print(f"   📊 0.01 OPN ≈ {quote['amount_out']:.6f} USDC")
                
                # Предлагаем сделать тестовый свап
                confirm = input("   Свапнуть 0.01 OPN на USDC? (y/n): ")
                if confirm.lower() == 'y':
                    result = await swap.swap_exact_opn_for_tokens(0.01, "USDC")
                    if result["success"]:
                        print(f"   ✅ Свап успешен: {result['tx_hash']}")
        except Exception as e:
            print(f"   ❌ Ошибка: {e}")

async def list_stored_wallets():
    """Просмотр сохраненных кошельков"""
    print("\n📋 Список сохраненных кошельков:")
    
    crypto = CryptoManager(master_password=MASTER_PASSWORD)
    key_vault = KeyVault(crypto_manager=crypto, db_manager=db_manager)
    
    wallets = key_vault.list_wallets()
    
    if not wallets:
        print("   Нет сохраненных кошельков")
        return
    
    for wallet in wallets:
        print(f"\n   ID: {wallet['id']}")
        print(f"   Адрес: {wallet['address']}")
        print(f"   Сеть: {wallet['network']}")
        print(f"   Создан: {wallet['creation_date'].strftime('%Y-%m-%d %H:%M')}")
        print(f"   Последнее использование: {wallet['last_used'].strftime('%Y-%m-%d %H:%M')}")
        print(f"   Метаданные: {wallet['wallet_metadata']}")


if __name__ == "__main__":
    print("=" * 60)
    print("БЕЗОПАСНАЯ СИСТЕМА УПРАВЛЕНИЯ КОШЕЛЬКАМИ OPN TESTNET")
    print("=" * 60)
    
    # Демонстрация работы
    asyncio.run(demo_secure_system())
    
    # Просмотр сохраненных кошельков
    asyncio.run(list_stored_wallets())