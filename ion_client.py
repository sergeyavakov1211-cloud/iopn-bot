"""
Клиент для работы с OPN Testnet (Ice Open Network)
"""
import asyncio
import json
import time
from typing import Optional, Dict, Any
from web3 import Web3
from web3.contract import Contract
from loguru import logger
from eth_account import Account as EthAccount
from eth_account.messages import encode_defunct

# Конфигурация OPN Testnet
OPN_CONFIG = {
    "network_name": "OPN Testnet",
    "chain_id": 984,
    "rpc_url": "https://testnet-rpc.iopn.tech",
    "currency_symbol": "OPN",
    "explorer_url": "https://testnet.iopn.tech",
    "faucet_url": "https://faucet.iopn.tech",
    "min_gas_price": Web3.to_wei(7, 'gwei')
}


class IONClient:
    """Клиент для взаимодействия с OPN Testnet"""
    
    def __init__(self, private_key: str, proxy_url: Optional[str] = None):
        """
        Инициализация клиента для OPN Testnet
        
        Args:
            private_key: Приватный ключ кошелька
            proxy_url: URL прокси (опционально)
        """
        self.private_key = private_key
        self.account = EthAccount.from_key(private_key)
        self.wallet_address = self.account.address
        
        # Настройка подключения к RPC
        if proxy_url:
            # Если нужна поддержка прокси через requests/session
            from web3.middleware import HTTPProvider
            import requests
            session = requests.Session()
            session.proxies = {'https': proxy_url, 'http': proxy_url}
            provider = HTTPProvider(OPN_CONFIG['rpc_url'], session=session)
            self.web3 = Web3(provider)
        else:
            self.web3 = Web3(Web3.HTTPProvider(OPN_CONFIG['rpc_url']))
        
        # Проверка подключения
        self.check_connection()
        
        logger.info(f"✅ Подключено к {OPN_CONFIG['network_name']}")
        logger.info(f"📱 Адрес кошелька: {self.wallet_address}")
        logger.info(f"🔗 Chain ID: {OPN_CONFIG['chain_id']}")
    
    def check_connection(self):
        """Проверка подключения к сети"""
        if not self.web3.is_connected():
            raise ConnectionError(f"Не удалось подключиться к {OPN_CONFIG['rpc_url']}")
        
        network_id = self.web3.eth.chain_id
        if network_id != OPN_CONFIG['chain_id']:
            logger.warning(f"Chain ID сети ({network_id}) не совпадает с ожидаемым ({OPN_CONFIG['chain_id']})")
    
    async def get_balance(self) -> Dict[str, Any]:
        """Получение баланса кошелька"""
        try:
            balance_wei = self.web3.eth.get_balance(self.wallet_address)
            balance_opn = self.web3.from_wei(balance_wei, 'ether')
            
            return {
                'wei': balance_wei,
                'opn': float(balance_opn),
                'formatted': f"{balance_opn} {OPN_CONFIG['currency_symbol']}"
            }
        except Exception as e:
            logger.error(f"Ошибка при получении баланса: {e}")
            return {'wei': 0, 'opn': 0, 'formatted': '0 OPN'}
    
    async def get_transaction_count(self) -> int:
        """Получение nonce кошелька"""
        return self.web3.eth.get_transaction_count(self.wallet_address)
    
    async def sign_message(self, message: str) -> str:
        """Подписание сообщения (для авторизации)"""
        message_encoded = encode_defunct(text=message)
        signed_message = self.web3.eth.account.sign_message(
            message_encoded, 
            private_key=self.private_key
        )
        return signed_message.signature.hex()
    
    async def send_transaction(self, to_address: str, value_opn: float, 
                              data: Optional[str] = None) -> Optional[str]:
        """
        Отправка транзакции
        
        Args:
            to_address: Адрес получателя
            value_opn: Количество OPN для отправки
            data: Данные транзакции (опционально)
        
        Returns:
            Хэш транзакции или None при ошибке
        """
        try:
            # Получаем текущие параметры сети
            nonce = await self.get_transaction_count()
            gas_price = max(
                OPN_CONFIG['min_gas_price'],
                self.web3.eth.gas_price
            )
            
            # Подготовка транзакции
            transaction = {
                'chainId': OPN_CONFIG['chain_id'],
                'nonce': nonce,
                'to': self.web3.to_checksum_address(to_address),
                'value': self.web3.to_wei(value_opn, 'ether'),
                'gasPrice': gas_price,
                'data': data or '0x',
            }
            
            # Оценка газа
            gas_estimate = self.web3.eth.estimate_gas(transaction)
            transaction['gas'] = int(gas_estimate * 1.1)  # +10% на всякий случай
            
            # Подпись и отправка
            signed_txn = self.web3.eth.account.sign_transaction(
                transaction, 
                self.private_key
            )
            
            tx_hash = self.web3.eth.send_raw_transaction(signed_txn.raw_transaction)
            tx_hash_hex = tx_hash.hex()
            
            logger.success(f"✅ Транзакция отправлена: {tx_hash_hex}")
            logger.info(f"📊 Explorer: {OPN_CONFIG['explorer_url']}/tx/{tx_hash_hex}")
            
            return tx_hash_hex
            
        except Exception as e:
            logger.error(f"❌ Ошибка отправки транзакции: {e}")
            return None
    
    async def wait_for_transaction(self, tx_hash: str, timeout: int = 120) -> bool:
        """
        Ожидание подтверждения транзакции
        
        Args:
            tx_hash: Хэш транзакции
            timeout: Таймаут в секундах
        
        Returns:
            True если транзакция подтверждена
        """
        start_time = time.time()
        
        while time.time() - start_time < timeout:
            try:
                receipt = self.web3.eth.get_transaction_receipt(tx_hash)
                if receipt is not None:
                    status = receipt.get('status')
                    if status == 1:
                        logger.success(f"✅ Транзакция {tx_hash} подтверждена!")
                        return True
                    else:
                        logger.error(f"❌ Транзакция {tx_hash} не удалась")
                        return False
            except Exception as e:
                logger.debug(f"Ожидание подтверждения... {e}")
            
            await asyncio.sleep(3)
        
        logger.warning(f"⏱️ Таймаут ожидания транзакции {tx_hash}")
        return False
    
    async def deploy_contract(self, abi: list, bytecode: str, 
                            *constructor_args) -> Optional[str]:
        """
        Деплой контракта
        
        Args:
            abi: ABI контракта
            bytecode: Байткод контракта
            constructor_args: Аргументы конструктора
        
        Returns:
            Адрес контракта или None при ошибке
        """
        try:
            contract = self.web3.eth.contract(abi=abi, bytecode=bytecode)
            
            # Создание транзакции деплоя
            constructor = contract.constructor(*constructor_args)
            tx_data = constructor.build_transaction({
                'chainId': OPN_CONFIG['chain_id'],
                'from': self.wallet_address,
                'nonce': await self.get_transaction_count(),
                'gasPrice': max(OPN_CONFIG['min_gas_price'], self.web3.eth.gas_price),
            })
            
            # Подпись и отправка
            signed_txn = self.web3.eth.account.sign_transaction(
                tx_data, 
                self.private_key
            )
            
            tx_hash = self.web3.eth.send_raw_transaction(signed_txn.raw_transaction)
            tx_hash_hex = tx_hash.hex()
            
            logger.info(f"🚀 Контракт деплоится: {tx_hash_hex}")
            
            # Ждем подтверждения
            if await self.wait_for_transaction(tx_hash_hex):
                receipt = self.web3.eth.get_transaction_receipt(tx_hash_hex)
                contract_address = receipt['contractAddress']
                logger.success(f"✅ Контракт деплоен по адресу: {contract_address}")
                return contract_address
            
            return None
            
        except Exception as e:
            logger.error(f"❌ Ошибка деплоя контракта: {e}")
            return None
    
    def load_contract(self, address: str, abi: list) -> Contract:
        """Загрузка контракта для взаимодействия"""
        return self.web3.eth.contract(
            address=self.web3.to_checksum_address(address),
            abi=abi
        )
    
    async def request_faucet(self, recipient: Optional[str] = None) -> bool:
        """
        Запрос тестовых токенов с фаусета
        
        Args:
            recipient: Адрес получателя (по умолчанию текущий кошелек)
        
        Returns:
            True если запрос отправлен
        """
        try:
            import requests
            
            address = recipient or self.wallet_address
            faucet_url = f"{OPN_CONFIG['faucet_url']}/api/faucet"
            
            # Отправка запроса на фаусет
            response = requests.post(faucet_url, json={'address': address})
            
            if response.status_code == 200:
                logger.success(f"✅ Запрос на фаусет отправлен для {address}")
                return True
            else:
                logger.error(f"❌ Ошибка фаусета: {response.text}")
                return False
                
        except Exception as e:
            logger.error(f"❌ Ошибка при запросе фаусета: {e}")
            return False


async def example_usage():
    """Пример использования клиента"""
    
    # Ваш приватный ключ (НИКОГДА не коммитьте в репозиторий!)
    PRIVATE_KEY = __import__("os").getenv("ION_PRIVATE_KEY", "")
    
    # Инициализация клиента
    client = IONClient(private_key=PRIVATE_KEY)
    
    # 1. Проверка баланса
    balance = await client.get_balance()
    print(f"💰 Баланс: {balance['formatted']}")
    
    # 2. Если баланс 0 - запросить с фаусета
    if balance['opn'] == 0:
        print("🪣 Запрашиваем токены с фаусета...")
        await client.request_faucet()
        await asyncio.sleep(10)  # Ждем зачисления
        
        # Проверяем баланс снова
        balance = await client.get_balance()
        print(f"💰 Новый баланс: {balance['formatted']}")
    
    # 3. Подпись сообщения (для авторизации в dApp)
    message = "Подтверждаю вход в ION Testnet dApp"
    signature = await client.sign_message(message)
    print(f"🖋️ Подпись сообщения: {signature[:50]}...")
    
    # 4. Отправка тестовой транзакции (если есть баланс)
    if balance['opn'] > 0.1:
        # Отправляем 0.01 OPN самому себе
        tx_hash = await client.send_transaction(
            to_address=client.wallet_address,
            value_opn=0.01
        )
        
        if tx_hash:
            # Ждем подтверждения
            await client.wait_for_transaction(tx_hash)


if __name__ == "__main__":
    # Запуск примера
    asyncio.run(example_usage())