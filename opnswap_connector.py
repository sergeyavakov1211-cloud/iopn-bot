# opnswap_connector.py
import asyncio
import json
import webbrowser
from datetime import datetime
from web3 import Web3
from eth_account import Account as EthAccount
from eth_account.messages import encode_defunct

class OPNSwapConnector:
    """Коннектор для работы с OPN Swap"""
    
    def __init__(self, private_key: str):
        self.private_key = private_key
        self.account = EthAccount.from_key(private_key)
        self.address = self.account.address
        
        # Подключение к OPN Testnet
        self.w3 = Web3(Web3.HTTPProvider("https://testnet-rpc.iopn.tech"))
        
    async def connect_to_opnswap(self):
        """Подключение к OPN Swap"""
        
        print("=" * 60)
        print("ПОДКЛЮЧЕНИЕ К OPN SWAP")
        print("=" * 60)
        
        # 1. Проверяем баланс
        balance = self.w3.eth.get_balance(self.address)
        balance_opn = self.w3.from_wei(balance, 'ether')
        
        print(f"📊 Кошелек: {self.address}")
        print(f"💰 Баланс: {balance_opn} OPN")
        
        if balance == 0:
            print("\n❌ Баланс пустой! Нужно получить токены:")
            print(f"1. Перейдите на: https://faucet.iopn.tech")
            print(f"2. Введите адрес: {self.address}")
            print(f"3. Получите тестовые OPN")
            return False
        
        # 2. Генерируем сообщение для подписи (как на реальном OPN Swap)
        nonce = datetime.utcnow().timestamp()
        message = self._create_sign_message(nonce)
        
        print(f"\n📝 Сообщение для подписи:")
        print("-" * 40)
        print(message)
        print("-" * 40)
        
        # 3. Подписываем сообщение
        signature = await self.sign_message(message)
        
        print(f"\n✅ Подпись создана:")
        print(f"   {signature[:50]}...")
        
        # 4. Формируем данные для подключения
        connection_data = {
            'address': self.address,
            'signature': signature,
            'message': message,
            'chainId': 984,
            'balance': str(balance_opn)
        }
        
        print(f"\n🔗 Данные для подключения готовы!")
        print(f"\n📋 Что делать дальше:")
        print(f"1. Откройте OPN Swap в браузере")
        print(f"2. Нажмите 'Connect Wallet'")
        print(f"3. Выберите 'WalletConnect' или 'MetaMask'")
        print(f"4. Вставьте ваш адрес: {self.address}")
        print(f"5. При необходимости подтвердите подпись")
        
        # 5. Сохраняем данные в файл
        self._save_connection_data(connection_data)
        
        return True
    
    def _create_sign_message(self, nonce: float) -> str:
        """Создание сообщения для подписи в формате EIP-712"""
        return f"""OPN Swap wants you to sign in with your OPN account:
{self.address}

URI: https://opnswap.tech
Version: 1
Chain ID: 984
Nonce: {int(nonce)}
Issued At: {datetime.utcnow().strftime('%Y-%m-%dT%H:%M:%SZ')}

I accept the OPN Swap Terms of Service: https://opnswap.tech/tos"""
    
    async def sign_message(self, message: str) -> str:
        """Подписание сообщения"""
        message_encoded = encode_defunct(text=message)
        signed_message = self.w3.eth.account.sign_message(
            message_encoded, 
            private_key=self.private_key
        )
        return signed_message.signature.hex()
    
    def _save_connection_data(self, data: dict):
        """Сохранение данных подключения"""
        with open('opnswap_connection.json', 'w') as f:
            json.dump(data, f, indent=2)
        print(f"\n💾 Данные сохранены в: opnswap_connection.json")
    
    def open_opnswap(self):
        """Открытие OPN Swap в браузере"""
        url = "https://opnswap.tech"  # Предполагаемый URL
        print(f"\n🌐 Открываю OPN Swap...")
        webbrowser.open(url)

async def main():
    # Используйте приватный ключ из вашей системы
    # ВАЖНО: Никогда не коммитьте реальные ключи!
    
    # Пример с вашим созданным кошельком
    # Получите приватный ключ из вашей БД или создайте новый
    
    print("Выберите вариант:")
    print("1. Использовать существующий кошелек из БД")
    print("2. Создать новый кошелек")
    
    choice = input("Ваш выбор (1/2): ")
    
    if choice == "1":
        # Получите приватный ключ из вашей защищенной БД
        from crypto_manager import CryptoManager, KeyVault
        from database_models import db_manager
        
        master_password = input("Введите мастер-пароль: ")
        crypto = CryptoManager(master_password=master_password)
        key_vault = KeyVault(crypto_manager=crypto, db_manager=db_manager)
        
        # Покажите список кошельков
        wallets = key_vault.list_wallets()
        for i, wallet in enumerate(wallets):
            print(f"{i+1}. {wallet['address']}")
        
        wallet_idx = int(input("Выберите кошелек (номер): ")) - 1
        private_key = key_vault.retrieve_wallet(wallets[wallet_idx]['id'], '127.0.0.1')
        
        if private_key:
            connector = OPNSwapConnector(private_key)
            await connector.connect_to_opnswap()
            
            # Предложить открыть OPN Swap
            if input("\nОткрыть OPN Swap в браузере? (y/n): ").lower() == 'y':
                connector.open_opnswap()
    
    elif choice == "2":
        # Создание нового кошелька
        new_account = EthAccount.create()
        print(f"\n🎉 Новый кошелек создан!")
        print(f"📝 Адрес: {new_account.address}")
        print(f"🔑 Приватный ключ: {new_account.key.hex()}")
        print("\n⚠️  СОХРАНИТЕ приватный ключ в безопасном месте!")
        
        # Получите токены с фаусета для этого адреса
        print(f"\n🪣 Получите токены для этого адреса:")
        print(f"   https://faucet.iopn.tech")
        print(f"   Адрес: {new_account.address}")

if __name__ == "__main__":
    asyncio.run(main())