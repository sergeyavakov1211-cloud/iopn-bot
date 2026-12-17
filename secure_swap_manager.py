# secure_swap_manager.py
"""
Безопасный менеджер свапов с интеграцией БД
"""

import asyncio
import random
import time
from typing import Dict, Any, List, Optional
from web3 import Web3
from web3.contract import Contract
from eth_account import Account as EthAccount
from loguru import logger

from config import DEX_CONFIG, AUTO_TEST_CONFIG, NETWORK_CONFIG
from crypto_manager import CryptoManager, KeyVault
from database_models import db_manager


class SecureSwapManager:
    """Безопасный менеджер свапов с шифрованием ключей"""
    
    def __init__(self, wallet_id: int, crypto_manager: CryptoManager, 
                 key_vault: KeyVault, request_ip: str = ''):
        """
        Инициализация безопасного менеджера свапов
        
        Args:
            wallet_id: ID кошелька в БД
            crypto_manager: Менеджер шифрования
            key_vault: Хранилище ключей
            request_ip: IP адрес запроса
        """
        self.wallet_id = wallet_id
        self.crypto = crypto_manager
        self.key_vault = key_vault
        self.request_ip = request_ip
        
        # Получаем приватный ключ из защищенного хранилища
        self.private_key = self._retrieve_private_key()
        if not self.private_key:
            raise ValueError(f"Не удалось получить ключ для кошелька {wallet_id}")
        
        # Инициализация аккаунта
        self.account = EthAccount.from_key(self.private_key)
        self.address = self.account.address
        
        # Настройка Web3
        self.w3 = Web3(Web3.HTTPProvider(NETWORK_CONFIG['rpc_url']))
        self._check_connection()
        
        # Загрузка контрактов
        self._load_contracts()
        
        logger.info(f"✅ SecureSwapManager инициализирован для {self.address}")
    
    def _retrieve_private_key(self) -> Optional[str]:
        """Безопасное получение приватного ключа"""
        return self.key_vault.retrieve_wallet(self.wallet_id, self.request_ip)
    
    def _check_connection(self):
        """Проверка подключения к сети"""
        if not self.w3.is_connected():
            raise ConnectionError(f"Не удалось подключиться к RPC: {NETWORK_CONFIG['rpc_url']}")
        
        network_id = self.w3.eth.chain_id
        if network_id != NETWORK_CONFIG['chain_id']:
            logger.warning(f"Chain ID сети ({network_id}) не совпадает с ожидаемым ({NETWORK_CONFIG['chain_id']})")
        
        db_manager.log_wallet_access(
            wallet_id=self.wallet_id,
            action='network_check',
            ip_address=self.request_ip,
            details=f'Подключено к сети ID {network_id}'
        )
    
    def _load_contracts(self):
        """Загрузка контрактов"""
        try:
            # Упрощенный ABI для тестов
            router_abi = [
                {
                    "inputs": [
                        {"internalType": "uint256", "name": "amountOutMin", "type": "uint256"},
                        {"internalType": "address[]", "name": "path", "type": "address[]"},
                        {"internalType": "address", "name": "to", "type": "address"},
                        {"internalType": "uint256", "name": "deadline", "type": "uint256"}
                    ],
                    "name": "swapExactETHForTokens",
                    "outputs": [{"internalType": "uint256[]", "name": "amounts", "type": "uint256[]"}],
                    "stateMutability": "payable",
                    "type": "function"
                }
            ]
            
            self.router = self.w3.eth.contract(
                address=self.w3.to_checksum_address(DEX_CONFIG["router"]),
                abi=router_abi
            )
            
            logger.info("✅ Контракты загружены")
            
        except Exception as e:
            logger.error(f"❌ Ошибка загрузки контрактов: {e}")
            raise
    
    def get_random_swap_path(self) -> List[str]:
        """Генерирует случайный путь для свапа"""
        tokens = list(DEX_CONFIG["tokens"].keys())
        
        # Убираем нативный OPN если он есть
        if "OPN" in tokens:
            tokens.remove("OPN")
        
        if len(tokens) < 2:
            return ["OPN", "WOPN"]  # Дефолтный путь
        
        # Случайный выбор
        if random.random() > 0.5:
            # OPN → Token
            token_out = random.choice(tokens)
            return ["OPN", token_out]
        else:
            # Token → Token
            token_in = random.choice(tokens)
            remaining = [t for t in tokens if t != token_in]
            token_out = random.choice(remaining)
            return [token_in, token_out]
    
    async def get_balance(self, token_symbol: str = "OPN") -> float:
        """Получает баланс токена"""
        try:
            if token_symbol == "OPN":
                balance_wei = self.w3.eth.get_balance(self.address)
                return float(self.w3.from_wei(balance_wei, 'ether'))
            else:
                # Для ERC20 токенов нужно реализовать отдельно
                return 0.0
        except Exception as e:
            logger.error(f"Ошибка получения баланса: {e}")
            return 0.0
    
    async def execute_swap_with_retry(self, amount: float, path: List[str]) -> Dict[str, Any]:
        """Выполняет свап с повторными попытками"""
        
        for attempt in range(AUTO_TEST_CONFIG["max_retries"]):
            try:
                logger.info(f"🔄 Попытка #{attempt + 1} для пути: {' → '.join(path)}")
                
                # Проверяем баланс
                if path[0] == "OPN":
                    balance = await self.get_balance("OPN")
                    if balance < amount:
                        return {
                            "success": False,
                            "error": f"Недостаточно OPN. Нужно: {amount}, есть: {balance}"
                        }
                
                # Выполняем свап
                if path[0] == "OPN":
                    result = await self._swap_opn_to_token(amount, path[1])
                else:
                    result = await self._swap_token_to_token(path[0], path[1], amount)
                
                if result.get("success"):
                    # Логируем успешную транзакцию
                    db_manager.add_transaction(
                        wallet_id=self.wallet_id,
                        tx_hash=result["tx_hash"],
                        from_address=self.address,
                        to_address=DEX_CONFIG["router"],
                        value=str(self.w3.to_wei(amount, 'ether')),
                        gas_used=0,  # Будет обновлено при подтверждении
                        gas_price=str(self.w3.eth.gas_price),
                        network="opn_testnet",
                        status="pending",
                        explorer_url=result["explorer_url"]
                    )
                    
                    db_manager.log_wallet_access(
                        wallet_id=self.wallet_id,
                        action='swap_success',
                        ip_address=self.request_ip,
                        details=f"Свап {path[0]} → {path[1]}, сумма: {amount}, tx: {result['tx_hash']}"
                    )
                    
                    return result
                else:
                    error_msg = result.get("error", "")
                    
                    if "mempool is full" in error_msg.lower():
                        db_manager.log_wallet_access(
                            wallet_id=self.wallet_id,
                            action='swap_retry',
                            ip_address=self.request_ip,
                            details=f"Мемпул переполнен, попытка #{attempt + 1}"
                        )
                        
                        logger.warning(f"Мемпул переполнен, повтор через {AUTO_TEST_CONFIG['retry_delay']} секунд...")
                        await asyncio.sleep(AUTO_TEST_CONFIG["retry_delay"])
                        continue
                    else:
                        db_manager.log_wallet_access(
                            wallet_id=self.wallet_id,
                            action='swap_failed',
                            ip_address=self.request_ip,
                            details=f"Ошибка: {error_msg[:100]}"
                        )
                        
                        return result
                        
            except Exception as e:
                logger.error(f"Ошибка при выполнении свапа: {e}")
                if attempt < AUTO_TEST_CONFIG["max_retries"] - 1:
                    await asyncio.sleep(AUTO_TEST_CONFIG["retry_delay"])
                    continue
        
        db_manager.log_wallet_access(
            wallet_id=self.wallet_id,
            action='swap_failed_all_attempts',
            ip_address=self.request_ip,
            details=f"Не удалось после {AUTO_TEST_CONFIG['max_retries']} попыток"
        )
        
        return {
            "success": False,
            "error": f"Не удалось выполнить свап после {AUTO_TEST_CONFIG['max_retries']} попыток"
        }
    
    async def _swap_opn_to_token(self, opn_amount: float, token_out: str) -> Dict[str, Any]:
        """Свап OPN на токен"""
        try:
            # Получаем адрес токена
            token_address = DEX_CONFIG["tokens"].get(token_out)
            if not token_address:
                return {"success": False, "error": f"Неизвестный токен: {token_out}"}
            
            # Используем WOPN как WETH
            weth_address = DEX_CONFIG["tokens"]["WOPN"]
            path = [weth_address, token_address]
            
            # Конвертируем суммы
            amount_in_wei = self.w3.to_wei(opn_amount, 'ether')
            amount_out_min_wei = int(amount_in_wei * 0.95)  # 5% slippage
            
            # Подготавливаем транзакцию
            deadline = int(time.time()) + (DEX_CONFIG["deadline_minutes"] * 60)
            nonce = self.w3.eth.get_transaction_count(self.address)
            
            # Динамический gas price
            base_gas_price = self.w3.eth.gas_price
            gas_price = int(base_gas_price * AUTO_TEST_CONFIG["gas_multiplier"])
            
            tx = self.router.functions.swapExactETHForTokens(
                amount_out_min_wei,
                path,
                self.address,
                deadline
            ).build_transaction({
                'chainId': NETWORK_CONFIG["chain_id"],
                'value': amount_in_wei,
                'gas': 250000,
                'gasPrice': gas_price,
                'nonce': nonce,
            })
            
            # Подписываем и отправляем
            signed_tx = self.w3.eth.account.sign_transaction(tx, self.private_key)
            tx_hash = self.w3.eth.send_raw_transaction(signed_tx.raw_transaction)
            tx_hash_hex = tx_hash.hex()
            
            logger.success(f"✅ Транзакция отправлена: {tx_hash_hex}")
            
            return {
                "success": True,
                "tx_hash": tx_hash_hex,
                "explorer_url": f"{NETWORK_CONFIG['explorer_url']}/tx/{tx_hash_hex}",
                "amount_in": opn_amount,
                "token_out": token_out,
                "gas_price_gwei": self.w3.from_wei(gas_price, 'gwei')
            }
            
        except Exception as e:
            error_msg = str(e)
            logger.error(f"❌ Ошибка свапа: {error_msg}")
            return {"success": False, "error": error_msg}
    
    async def _swap_token_to_token(self, token_in: str, token_out: str, amount: float) -> Dict[str, Any]:
        """Свап токена на токен (заглушка)"""
        # Здесь должна быть полная реализация swapExactTokensForTokens
        return {
            "success": False,
            "error": f"Token-to-token свап ({token_in} → {token_out}) пока не реализован"
        }
    
    async def run_automatic_tests(self, test_count: int = None) -> Dict[str, Any]:
        """Запуск автоматических тестов"""
        
        test_count = test_count or AUTO_TEST_CONFIG["test_count"]
        test_results = []
        
        logger.info(f"🚀 Запуск {test_count} автоматических тестов...")
        
        for test_num in range(1, test_count + 1):
            logger.info(f"\n📊 Тест #{test_num}/{test_count}")
            
            # Генерируем случайную сумму
            amount = random.uniform(
                AUTO_TEST_CONFIG["min_amount"],
                AUTO_TEST_CONFIG["max_amount"]
            )
            
            # Генерируем случайный путь
            path = self.get_random_swap_path()
            
            logger.info(f"   Путь: {' → '.join(path)}")
            logger.info(f"   Сумма: {amount:.6f} {path[0]}")
            
            # Выполняем свап
            result = await self.execute_swap_with_retry(amount, path)
            
            test_results.append({
                "test": test_num,
                "success": result.get("success", False),
                "path": path,
                "amount": amount,
                **result
            })
            
            # Пауза между тестами
            if test_num < test_count:
                await asyncio.sleep(2)
        
        # Анализ результатов
        successful = sum(1 for r in test_results if r["success"])
        failed = len(test_results) - successful
        
        stats = {
            "total_tests": len(test_results),
            "successful": successful,
            "failed": failed,
            "success_rate": (successful / len(test_results) * 100) if test_results else 0,
            "results": test_results
        }
        
        # Логируем итоги
        db_manager.log_wallet_access(
            wallet_id=self.wallet_id,
            action='auto_tests_complete',
            ip_address=self.request_ip,
            details=f"Тестов: {len(test_results)}, Успешно: {successful}, Неудачно: {failed}"
        )
        
        return stats