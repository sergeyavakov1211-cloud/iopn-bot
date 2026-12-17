"""
Главный файл системы OPN Testnet с безопасным хранением ключей и автоматическими свапами
"""

import asyncio
import os
import sys
import random
import time
from datetime import datetime
from typing import Dict, Any, List, Optional
from web3 import Web3
from web3.contract import Contract
from eth_account import Account as EthAccount
from loguru import logger

# Добавляем текущую директорию в путь
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from config import SECURITY_CONFIG, AUTO_TEST_CONFIG, NETWORK_CONFIG, DEX_CONFIG, DB_CONFIG, PATHS
from crypto_manager import CryptoManager, KeyVault
from database_models import db_manager, EncryptedWallet

# ============================================================================
# КОНФИГУРАЦИЯ СИСТЕМЫ
# ============================================================================

# Токены для свапов (расширенный список)
TOKENS = {
    "OPN": "0x0000000000000000000000000000000000000000",
    "WOPN": "0xbc022c9deb5af250a526321d16ef52e39b4dbd84",
    "OPNT": "0x2aEc1Db9197Ff284011A6A1d0752AD03F5782B0d",
    "WETH": "0x4200000000000000000000000000000000000006",  # Реальный WETH контракт
}

# ABI для роутера (полная рабочая версия)
ROUTER_ABI = [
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
    },
    {
        "inputs": [
            {"internalType": "uint256", "name": "amountIn", "type": "uint256"},
            {"internalType": "uint256", "name": "amountOutMin", "type": "uint256"},
            {"internalType": "address[]", "name": "path", "type": "address[]"},
            {"internalType": "address", "name": "to", "type": "address"},
            {"internalType": "uint256", "name": "deadline", "type": "uint256"}
        ],
        "name": "swapExactTokensForETH",
        "outputs": [{"internalType": "uint256[]", "name": "amounts", "type": "uint256[]"}],
        "stateMutability": "nonpayable",
        "type": "function"
    },
    {
        "inputs": [
            {"internalType": "uint256", "name": "amountIn", "type": "uint256"},
            {"internalType": "uint256", "name": "amountOutMin", "type": "uint256"},
            {"internalType": "address[]", "name": "path", "type": "address[]"},
            {"internalType": "address", "name": "to", "type": "address"},
            {"internalType": "uint256", "name": "deadline", "type": "uint256"}
        ],
        "name": "swapExactTokensForTokens",
        "outputs": [{"internalType": "uint256[]", "name": "amounts", "type": "uint256[]"}],
        "stateMutability": "nonpayable",
        "type": "function"
    },
    {
        "inputs": [
            {"internalType": "uint256", "name": "amountIn", "type": "uint256"},
            {"internalType": "address[]", "name": "path", "type": "address[]"}
        ],
        "name": "getAmountsOut",
        "outputs": [{"internalType": "uint256[]", "name": "amounts", "type": "uint256[]"}],
        "stateMutability": "view",
        "type": "function"
    },
    {
        "inputs": [],
        "name": "WETH",
        "outputs": [{"internalType": "address", "name": "", "type": "address"}],
        "stateMutability": "view",
        "type": "function"
    },
    {
        "inputs": [],
        "name": "factory",
        "outputs": [{"internalType": "address", "name": "", "type": "address"}],
        "stateMutability": "view",
        "type": "function"
    }
]

# ABI для ERC20 токенов
ERC20_ABI = [
    {
        "constant": True,
        "inputs": [{"name": "_owner", "type": "address"}],
        "name": "balanceOf",
        "outputs": [{"name": "balance", "type": "uint256"}],
        "type": "function"
    },
    {
        "constant": False,
        "inputs": [
            {"name": "_spender", "type": "address"},
            {"name": "_value", "type": "uint256"}
        ],
        "name": "approve",
        "outputs": [{"name": "success", "type": "bool"}],
        "type": "function"
    },
    {
        "constant": True,
        "inputs": [
            {"name": "_owner", "type": "address"},
            {"name": "_spender", "type": "address"}
        ],
        "name": "allowance",
        "outputs": [{"name": "remaining", "type": "uint256"}],
        "type": "function"
    },
    {
        "constant": True,
        "inputs": [],
        "name": "decimals",
        "outputs": [{"name": "", "type": "uint8"}],
        "type": "function"
    },
    {
        "constant": True,
        "inputs": [],
        "name": "symbol",
        "outputs": [{"name": "", "type": "string"}],
        "type": "function"
    },
    {
        "constant": True,
        "inputs": [],
        "name": "name",
        "outputs": [{"name": "", "type": "string"}],
        "type": "function"
    }
]

# ============================================================================
# КЛАСС АВТОМАТИЧЕСКОГО СВАПЕРА
# ============================================================================

class AutomatedSwapManager:
    """Менеджер автоматических свапов с безопасным доступом к ключам"""
    
    def __init__(self, wallet_id: int, crypto_manager: CryptoManager, key_vault: KeyVault):
        """
        Инициализация менеджера свапов
        
        Args:
            wallet_id: ID кошелька в БД
            crypto_manager: Менеджер шифрования
            key_vault: Хранилище ключей
        """
        self.wallet_id = wallet_id
        self.crypto = crypto_manager
        self.key_vault = key_vault
        
        # Получаем приватный ключ из защищенного хранилища
        self.private_key = self.key_vault.retrieve_wallet(wallet_id, '127.0.0.1')
        if not self.private_key:
            raise ValueError(f"Не удалось получить ключ для кошелька {wallet_id}")
        
        # Инициализация аккаунта
        self.account = EthAccount.from_key(self.private_key)
        self.address = self.account.address
        
        # Настройка Web3
        self.w3 = Web3(Web3.HTTPProvider(NETWORK_CONFIG['rpc_url']))
        if not self.w3.is_connected():
            raise ConnectionError(f"Не удалось подключиться к RPC: {NETWORK_CONFIG['rpc_url']}")
        
        # Загрузка контрактов
        self._load_contracts()
        
        logger.info(f"✅ AutomatedSwapManager инициализирован для {self.address}")
    
    def _load_contracts(self):
        """Загрузка контрактов OPNswap"""
        try:
            # Роутер
            self.router = self.w3.eth.contract(
                address=self.w3.to_checksum_address(DEX_CONFIG["router"]),
                abi=ROUTER_ABI
            )
            
            # Получаем реальный WETH адрес из роутера
            try:
                weth_address = self.router.functions.WETH().call()
                TOKENS["WETH"] = weth_address
                logger.info(f"🔗 Получен WETH адрес: {weth_address}")
            except Exception as e:
                logger.warning(f"Не удалось получить WETH: {e}")
                # Используем дефолтный адрес
                TOKENS["WETH"] = DEX_CONFIG["weth"]
            
            logger.info("✅ Контракты успешно загружены")
            
        except Exception as e:
            logger.error(f"❌ Ошибка загрузки контрактов: {e}")
            raise
    
    def get_token_address(self, token_symbol: str) -> str:
        """Получение адреса токена с checksum валидацией"""
        address = TOKENS.get(token_symbol)
        if not address:
            # Если токена нет в списке, проверяем возможно это уже адрес
            if token_symbol.startswith("0x") and len(token_symbol) == 42:
                return self.w3.to_checksum_address(token_symbol)
            raise ValueError(f"Неизвестный токен: {token_symbol}")
        
        return self.w3.to_checksum_address(address)
    
    def generate_swap_path(self) -> List[str]:
        """Генерация случайного пути для свапа"""
        
        # Доступные токены для свапов (исключаем нативный OPN для начала)
        available_tokens = ["WOPN", "OPNT", "WETH"]
        
        # Выбираем случайный путь
        path_type = random.choice(["opn_to_token", "token_to_token", "complex"])
        
        if path_type == "opn_to_token":
            # OPN → WETH → Token
            token_out = random.choice(["WOPN", "OPNT"])
            return ["OPN", "WETH", token_out]
        
        elif path_type == "token_to_token":
            # Token → Token (через WETH если нужно)
            token_in = random.choice(available_tokens)
            token_out = random.choice([t for t in available_tokens if t != token_in])
            
            # 50% chance добавить WETH как промежуточный
            if random.random() > 0.5 and token_in != "WETH" and token_out != "WETH":
                return [token_in, "WETH", token_out]
            else:
                return [token_in, token_out]
        
        else:  # complex
            # Более сложные пути
            path_length = random.randint(3, 4)
            path = ["OPN"]
            
            for _ in range(path_length - 1):
                # Выбираем следующий токен, исключая уже добавленные
                available = [t for t in available_tokens if t not in path]
                if not available:
                    break
                next_token = random.choice(available)
                path.append(next_token)
            
            return path
    
    async def get_balance(self, token_symbol: str = "OPN") -> Dict[str, Any]:
        """Получение баланса токена"""
        try:
            if token_symbol == "OPN":
                balance_wei = self.w3.eth.get_balance(self.address)
                balance_opn = self.w3.from_wei(balance_wei, 'ether')
                
                return {
                    'success': True,
                    'token': 'OPN',
                    'balance_wei': balance_wei,
                    'balance': float(balance_opn),
                    'formatted': f"{balance_opn} OPN"
                }
            else:
                # Для ERC20 токенов
                token_address = self.get_token_address(token_symbol)
                token_contract = self.w3.eth.contract(
                    address=token_address,
                    abi=ERC20_ABI
                )
                
                try:
                    balance = token_contract.functions.balanceOf(self.address).call()
                    decimals = token_contract.functions.decimals().call()
                    balance_human = balance / (10 ** decimals)
                    
                    return {
                        'success': True,
                        'token': token_symbol,
                        'balance_wei': balance,
                        'balance': float(balance_human),
                        'formatted': f"{balance_human:.6f} {token_symbol}"
                    }
                except Exception as e:
                    logger.warning(f"Ошибка получения баланса {token_symbol}: {e}")
                    return {
                        'success': False,
                        'error': f"Не удалось получить баланс {token_symbol}: {e}"
                    }
                
        except Exception as e:
            logger.error(f"Ошибка получения баланса: {e}")
            return {
                'success': False,
                'error': str(e)
            }
    
    async def get_quote(self, amount_in: float, path: List[str]) -> Dict[str, Any]:
        """Получение котировки для пути"""
        try:
            # Конвертируем символы токенов в адреса
            addresses = []
            for token in path:
                if token == "OPN":
                    # Для OPN используем WETH в пути
                    addresses.append(self.get_token_address("WETH"))
                else:
                    addresses.append(self.get_token_address(token))
            
            # Получаем decimals первого токена
            if path[0] == "OPN":
                amount_in_wei = self.w3.to_wei(amount_in, 'ether')
            else:
                # Для ERC20 токенов нужно получить decimals
                token_address = self.get_token_address(path[0])
                token_contract = self.w3.eth.contract(
                    address=token_address,
                    abi=ERC20_ABI
                )
                decimals = token_contract.functions.decimals().call()
                amount_in_wei = int(amount_in * (10 ** decimals))
            
            # Получаем котировку
            amounts = self.router.functions.getAmountsOut(amount_in_wei, addresses).call()
            
            # Конвертируем результат
            if path[-1] == "OPN":
                amount_out = float(self.w3.from_wei(amounts[-1], 'ether'))
            else:
                token_address = self.get_token_address(path[-1])
                token_contract = self.w3.eth.contract(
                    address=token_address,
                    abi=ERC20_ABI
                )
                decimals = token_contract.functions.decimals().call()
                amount_out = amounts[-1] / (10 ** decimals)
            
            return {
                'success': True,
                'amount_in': amount_in,
                'amount_out': amount_out,
                'price': amount_out / amount_in if amount_in > 0 else 0,
                'path': path,
                'addresses': addresses
            }
            
        except Exception as e:
            logger.warning(f"Ошибка котировки: {e}")
            # Возвращаем фиктивную котировку для тестов
            return {
                'success': True,
                'amount_in': amount_in,
                'amount_out': amount_in * 0.95,  # 5% slippage
                'price': 0.95,
                'path': path,
                'addresses': [],
                'is_estimate': True
            }
    
    async def execute_swap(self, amount: float, path: List[str], slippage: float = 2.0) -> Dict[str, Any]:
        """Выполнение свапа с обработкой ошибок"""
        
        for attempt in range(AUTO_TEST_CONFIG["max_retries"]):
            try:
                logger.info(f"🔄 Попытка #{attempt + 1}: {' → '.join(path)} ({amount})")
                
                # Получаем котировку
                quote = await self.get_quote(amount, path)
                if not quote.get('success'):
                    return {
                        'success': False,
                        'error': f"Не удалось получить котировку: {quote.get('error')}"
                    }
                
                # Рассчитываем минимальное количество с учетом slippage
                amount_out_min = quote['amount_out'] * (1 - slippage / 100)
                
                # Выполняем свап в зависимости от типа
                if path[0] == "OPN":
                    result = await self._swap_exact_opn_for_tokens(
                        amount, path[1:], amount_out_min
                    )
                else:
                    result = await self._swap_exact_tokens_for_tokens(
                        path[0], path[-1], amount, amount_out_min, path
                    )
                
                if result.get('success'):
                    # Логируем успешную транзакцию
                    db_manager.add_transaction(
                        wallet_id=self.wallet_id,
                        tx_hash=result['tx_hash'],
                        from_address=self.address,
                        to_address=DEX_CONFIG['router'],
                        value=str(self.w3.to_wei(amount, 'ether')),
                        gas_used=0,
                        gas_price=str(self.w3.eth.gas_price),
                        network='opn_testnet',
                        status='pending',
                        explorer_url=result['explorer_url']
                    )
                    
                    db_manager.log_wallet_access(
                        wallet_id=self.wallet_id,
                        action='swap_executed',
                        ip_address='127.0.0.1',
                        details=f"Свап {' → '.join(path)} на {amount}, tx: {result['tx_hash']}"
                    )
                    
                    return result
                else:
                    error_msg = result.get('error', '')
                    
                    # Проверяем нужно ли повторять
                    if any(msg in error_msg.lower() for msg in ['mempool', 'nonce', 'revert', 'gas']):
                        if attempt < AUTO_TEST_CONFIG["max_retries"] - 1:
                            wait_time = AUTO_TEST_CONFIG["retry_delay"] * (2 ** attempt)
                            logger.warning(f"Ошибка: {error_msg}. Повтор через {wait_time} секунд...")
                            await asyncio.sleep(wait_time)
                            continue
                    
                    return result
                    
            except Exception as e:
                logger.error(f"Ошибка при выполнении свапа: {e}")
                if attempt < AUTO_TEST_CONFIG["max_retries"] - 1:
                    await asyncio.sleep(AUTO_TEST_CONFIG["retry_delay"])
                    continue
        
        return {
            'success': False,
            'error': f'Не удалось выполнить свап после {AUTO_TEST_CONFIG["max_retries"]} попыток'
        }
    
    async def _swap_exact_opn_for_tokens(self, opn_amount: float, output_path: List[str], 
                                        amount_out_min: float) -> Dict[str, Any]:
        """Свап OPN на токены"""
        try:
            # Конвертируем путь в адреса
            addresses = []
            for token in output_path:
                addresses.append(self.get_token_address(token))
            
            # Конвертируем суммы
            amount_in_wei = self.w3.to_wei(opn_amount, 'ether')
            
            # Получаем decimals выходного токена
            last_token_address = self.get_token_address(output_path[-1])
            last_token_contract = self.w3.eth.contract(
                address=last_token_address,
                abi=ERC20_ABI
            )
            decimals = last_token_contract.functions.decimals().call()
            amount_out_min_wei = int(amount_out_min * (10 ** decimals))
            
            # Подготавливаем транзакцию
            deadline = int(time.time()) + (DEX_CONFIG["deadline_minutes"] * 60)
            nonce = self.w3.eth.get_transaction_count(self.address)
            
            # Динамический gas price с увеличением при повторных попытках
            base_gas_price = self.w3.eth.gas_price
            gas_price_multiplier = 1.0 + (0.25 * self.w3.eth.get_transaction_count(self.address) % 3)
            gas_price = int(base_gas_price * gas_price_multiplier)
            
            tx = self.router.functions.swapExactETHForTokens(
                amount_out_min_wei,
                addresses,
                self.address,
                deadline
            ).build_transaction({
                'chainId': NETWORK_CONFIG["chain_id"],
                'value': amount_in_wei,
                'gas': 300000,  # Увеличиваем газ для надежности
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
                "token_out": output_path[-1],
                "gas_price_gwei": self.w3.from_wei(gas_price, 'gwei')
            }
            
        except Exception as e:
            error_msg = str(e)
            logger.error(f"❌ Ошибка свапа OPN→Token: {error_msg}")
            return {"success": False, "error": error_msg}
    
    async def _swap_exact_tokens_for_tokens(self, token_in: str, token_out: str, amount: float,
                                           amount_out_min: float, path: List[str]) -> Dict[str, Any]:
        """Свап токена на токен (полная реализация)"""
        try:
            # Конвертируем путь в адреса
            addresses = []
            for token in path:
                addresses.append(self.get_token_address(token))
            
            # Получаем контракты токенов
            token_in_address = self.get_token_address(token_in)
            token_in_contract = self.w3.eth.contract(
                address=token_in_address,
                abi=ERC20_ABI
            )
            
            token_out_address = self.get_token_address(token_out)
            token_out_contract = self.w3.eth.contract(
                address=token_out_address,
                abi=ERC20_ABI
            )
            
            # Проверяем баланс входного токена
            decimals_in = token_in_contract.functions.decimals().call()
            balance = token_in_contract.functions.balanceOf(self.address).call()
            amount_in_wei = int(amount * (10 ** decimals_in))
            
            if balance < amount_in_wei:
                return {
                    'success': False,
                    'error': f'Недостаточно {token_in}. Нужно: {amount}, есть: {balance / (10 ** decimals_in):.6f}'
                }
            
            # Проверяем allowance
            allowance = token_in_contract.functions.allowance(
                self.address,
                DEX_CONFIG["router"]
            ).call()
            
            if allowance < amount_in_wei:
                # Нужно approve
                logger.info(f"🔄 Делаю approve для {token_in}...")
                approve_tx = token_in_contract.functions.approve(
                    DEX_CONFIG["router"],
                    amount_in_wei * 2  # Удваиваем для надежности
                ).build_transaction({
                    'chainId': NETWORK_CONFIG["chain_id"],
                    'from': self.address,
                    'nonce': self.w3.eth.get_transaction_count(self.address),
                    'gasPrice': self.w3.eth.gas_price,
                    'gas': 100000,
                })
                
                signed_approve = self.w3.eth.account.sign_transaction(approve_tx, self.private_key)
                approve_hash = self.w3.eth.send_raw_transaction(signed_approve.raw_transaction)
                logger.info(f"✅ Approve отправлен: {approve_hash.hex()}")
                
                # Ждем подтверждения approve
                await asyncio.sleep(5)
            
            # Конвертируем минимальное количество
            decimals_out = token_out_contract.functions.decimals().call()
            amount_out_min_wei = int(amount_out_min * (10 ** decimals_out))
            
            # Подготавливаем транзакцию свапа
            deadline = int(time.time()) + (DEX_CONFIG["deadline_minutes"] * 60)
            nonce = self.w3.eth.get_transaction_count(self.address)
            gas_price = self.w3.eth.gas_price
            
            tx = self.router.functions.swapExactTokensForTokens(
                amount_in_wei,
                amount_out_min_wei,
                addresses,
                self.address,
                deadline
            ).build_transaction({
                'chainId': NETWORK_CONFIG["chain_id"],
                'from': self.address,
                'nonce': nonce,
                'gasPrice': gas_price,
                'gas': 400000,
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
                "amount_in": amount,
                "token_in": token_in,
                "token_out": token_out
            }
            
        except Exception as e:
            error_msg = str(e)
            logger.error(f"❌ Ошибка свапа Token→Token: {error_msg}")
            return {"success": False, "error": error_msg}
    
    async def run_automatic_tests(self, test_count: int = None) -> Dict[str, Any]:
        """Запуск автоматических тестов свапов"""
        
        test_count = test_count or AUTO_TEST_CONFIG["test_count"]
        
        print("\n" + "="*60)
        print(f"🤖 ЗАПУСК {test_count} АВТОМАТИЧЕСКИХ ТЕСТОВ СВАПОВ")
        print("="*60)
        
        # Проверяем баланс OPN
        balance_result = await self.get_balance("OPN")
        if not balance_result.get('success'):
            print(f"❌ Ошибка проверки баланса: {balance_result.get('error')}")
            return {'success': False, 'error': 'Не удалось проверить баланс'}
        
        opn_balance = balance_result['balance']
        print(f"💰 Баланс OPN: {opn_balance}")
        
        # Рассчитываем максимальную сумму для тестов
        max_test_amount = AUTO_TEST_CONFIG["max_amount"] * test_count
        if opn_balance < max_test_amount:
            print(f"⚠️  Недостаточно OPN для всех тестов")
            print(f"   Нужно минимум: {max_test_amount} OPN")
            print(f"   Уменьшаю количество/сумму тестов...")
            
            # Адаптируем тесты под доступный баланс
            available_tests = min(test_count, int(opn_balance / AUTO_TEST_CONFIG["min_amount"]))
            if available_tests == 0:
                print("❌ Недостаточно OPN даже для одного теста")
                return {'success': False, 'error': 'Недостаточно OPN'}
            
            test_count = available_tests
        
        test_results = []
        print(f"\n🔧 Настройки тестирования:")
        print(f"   Количество тестов: {test_count}")
        print(f"   Сумма свапа: {AUTO_TEST_CONFIG['min_amount']} - {AUTO_TEST_CONFIG['max_amount']} OPN")
        print(f"   Случайные пути: {'Да' if AUTO_TEST_CONFIG['random_paths'] else 'Нет'}")
        print(f"   Повтор при ошибках: {'Да' if AUTO_TEST_CONFIG['retry_on_error'] else 'Нет'}")
        
        print(f"\n🚀 Запускаю тесты...")
        
        for test_num in range(1, test_count + 1):
            print(f"\n📊 Тест #{test_num}/{test_count}")
            
            # Генерируем случайную сумму
            amount = random.uniform(
                AUTO_TEST_CONFIG["min_amount"],
                AUTO_TEST_CONFIG["max_amount"]
            )
            
            # Генерируем случайный путь
            if AUTO_TEST_CONFIG["random_paths"]:
                path = self.generate_swap_path()
            else:
                # Дефолтный путь для тестов
                path = ["OPN", "WOPN"] if random.random() > 0.5 else ["OPN", "OPNT"]
            
            print(f"   Путь: {' → '.join(path)}")
            print(f"   Сумма: {amount:.6f} {path[0]}")
            
            # Выполняем свап
            result = await self.execute_swap(amount, path, DEX_CONFIG["slippage"])
            
            test_result = {
                "test": test_num,
                "path": path,
                "amount": amount,
                "success": result.get("success", False),
                **result
            }
            
            test_results.append(test_result)
            
            if result.get("success"):
                print(f"   ✅ УСПЕХ! Tx: {result.get('tx_hash', '')[:20]}...")
            else:
                print(f"   ❌ ОШИБКА: {result.get('error', 'Неизвестная ошибка')}")
            
            # Пауза между тестами
            if test_num < test_count:
                await asyncio.sleep(2)
        
        # Анализ результатов
        successful = sum(1 for r in test_results if r["success"])
        failed = len(test_results) - successful
        
        stats = {
            'success': successful > 0,
            'total_tests': len(test_results),
            'successful': successful,
            'failed': failed,
            'success_rate': (successful / len(test_results) * 100) if test_results else 0,
            'results': test_results
        }
        
        # Выводим результаты
        self._print_test_statistics(stats)
        
        return stats
    
    def _print_test_statistics(self, stats: Dict[str, Any]):
        """Вывод статистики тестов"""
        print("\n" + "="*60)
        print("📈 СТАТИСТИКА ТЕСТИРОВАНИЯ")
        print("="*60)
        
        print(f"\n📊 Общие результаты:")
        print(f"   Всего тестов: {stats['total_tests']}")
        print(f"   Успешных: {stats['successful']}")
        print(f"   Неудачных: {stats['failed']}")
        print(f"   Процент успеха: {stats['success_rate']:.1f}%")
        
        # Детали успешных тестов
        successful_tests = [r for r in stats['results'] if r['success']]
        if successful_tests:
            print(f"\n✅ Успешные тесты:")
            for test in successful_tests[:5]:  # Показываем первые 5
                print(f"   Тест #{test['test']}: {' → '.join(test['path'])}")
                print(f"      Сумма: {test['amount']:.6f}")
                print(f"      Транзакция: {test.get('tx_hash', 'N/A')[:20]}...")
                if test.get('explorer_url'):
                    print(f"      Explorer: {test['explorer_url']}")
            
            if len(successful_tests) > 5:
                print(f"   ... и еще {len(successful_tests) - 5} успешных тестов")
        
        # Детали неудачных тестов
        failed_tests = [r for r in stats['results'] if not r['success']]
        if failed_tests:
            print(f"\n❌ Неудачные тесты:")
            for test in failed_tests[:3]:  # Показываем первые 3
                print(f"   Тест #{test['test']}: {' → '.join(test['path'])}")
                print(f"      Ошибка: {test.get('error', 'Неизвестная ошибка')[:80]}...")
        
        print(f"\n💡 Рекомендации:")
        if stats['success_rate'] == 0:
            print(f"   • Проверьте наличие ликвидности в пулах")
            print(f"   • Убедитесь что роутер активен: {DEX_CONFIG['router']}")
            print(f"   • Проверьте баланс необходимых токенов")
        elif stats['success_rate'] < 50:
            print(f"   • Увеличьте slippage в настройках")
            print(f"   • Попробуйте меньшие суммы для свапов")
            print(f"   • Проверьте газовые комиссии")
        else:
            print(f"   • Система работает стабильно")
            print(f"   • Можно увеличить количество тестов")
        
        print(f"\n🔗 Проверьте транзакции:")
        print(f"   Explorer: {NETWORK_CONFIG['explorer_url']}")
        print(f"   Адрес кошелька: {self.address}")

# ============================================================================
# ОСНОВНЫЕ ФУНКЦИИ СИСТЕМЫ
# ============================================================================

async def initialize_system() -> tuple:
    """Инициализация системы"""
    print("="*60)
    print("🔐 СИСТЕМА БЕЗОПАСНОГО УПРАВЛЕНИЯ OPN TESTNET")
    print("="*60)
    
    # Создаем необходимые директории
    os.makedirs(PATHS["data_dir"], exist_ok=True)
    os.makedirs(PATHS["backup_dir"], exist_ok=True)
    os.makedirs(PATHS["logs_dir"], exist_ok=True)
    
    # Получаем мастер-пароль
    master_password = os.getenv(SECURITY_CONFIG["master_password_env"])
    if not master_password:
        print("\n⚠️  Мастер-пароль не найден в переменных окружения")
        print(f"   Установите переменную: {SECURITY_CONFIG['master_password_env']}")
        print(f"   Пример: export {SECURITY_CONFIG['master_password_env']}='YourSecurePassword123!'")
        master_password = input("\nВведите мастер-пароль: ").strip()
    
    # Инициализируем менеджеры
    crypto = CryptoManager(master_password=master_password)
    key_vault = KeyVault(crypto_manager=crypto, db_manager=db_manager)
    
    print("✅ Система инициализирована")
    
    return crypto, key_vault


async def create_test_wallet(key_vault: KeyVault) -> int:
    """Создание тестового кошелька"""
    print("\n🆕 СОЗДАНИЕ ТЕСТОВОГО КОШЕЛЬКА")
    
    from eth_account import Account
    import secrets
    
    # Генерация приватного ключа
    private_key = '0x' + secrets.token_hex(32)
    account = Account.from_key(private_key)
    address = account.address
    
    print(f"   📍 Адрес: {address}")
    print(f"   🔑 Приватный ключ (первые 20 символов): {private_key[:20]}...")
    print(f"   ⚠️  Сохраните приватный ключ в безопасном месте!")
    
    # Сохраняем кошелек
    wallet_id = key_vault.store_wallet(
        private_key=private_key,
        address=address,
        network='opn_testnet',
        metadata={
            'type': 'test_wallet',
            'created_at': datetime.now().isoformat(),
            'auto_test': True
        }
    )
    
    if wallet_id:
        print(f"   ✅ Кошелек сохранен с ID: {wallet_id}")
        return wallet_id
    else:
        print("   ❌ Ошибка сохранения кошелька")
        return 0


async def import_wallet_menu(key_vault: KeyVault) -> Optional[int]:
    """Меню импорта кошелька"""
    print("\n📥 ИМПОРТ КОШЕЛЬКА")
    
    private_key = input("Приватный ключ (0x...): ").strip()
    
    if not private_key.startswith('0x'):
        private_key = '0x' + private_key
    
    if len(private_key) != 66:  # 0x + 64 hex символов
        print("❌ Неверный формат приватного ключа")
        return None
    
    try:
        from eth_account import Account
        account = Account.from_key(private_key)
        address = account.address
        
        print(f"\n📋 Информация о кошельке:")
        print(f"   Адрес: {address}")
        
        name = input("Имя кошелька (опционально): ").strip()
        
        metadata = {}
        if name:
            metadata['name'] = name
        
        wallet_id = key_vault.store_wallet(
            private_key=private_key,
            address=address,
            network='opn_testnet',
            metadata=metadata
        )
        
        if wallet_id:
            print(f"✅ Кошелек импортирован с ID: {wallet_id}")
            return wallet_id
        else:
            print("❌ Ошибка импорта кошелька")
            return None
            
    except Exception as e:
        print(f"❌ Ошибка: {e}")
        return None


async def list_wallets(key_vault: KeyVault):
    """Показать список кошельков"""
    print("\n📋 СПИСОК КОШЕЛЬКОВ")
    
    wallets = key_vault.list_wallets()
    
    if not wallets:
        print("   Нет сохраненных кошельков")
        return
    
    print(f"   Найдено кошельков: {len(wallets)}")
    
    for i, wallet in enumerate(wallets, 1):
        print(f"\n   {i}. 🔹 ID: {wallet['id']}")
        print(f"      Адрес: {wallet['address']}")
        print(f"      Сеть: {wallet['network']}")
        print(f"      Создан: {wallet['creation_date'].strftime('%Y-%m-%d %H:%M')}")
        print(f"      Активен: {'✅' if wallet['is_active'] else '❌'}")
        
        if wallet['wallet_metadata'].get('name'):
            print(f"      Имя: {wallet['wallet_metadata']['name']}")
        
        if wallet['last_access']:
            print(f"      Последний доступ: {wallet['last_access'].strftime('%Y-%m-%d %H:%M')}")


async def select_wallet_menu(key_vault: KeyVault) -> Optional[int]:
    """Меню выбора кошелька"""
    print("\n🎯 ВЫБОР КОШЕЛЬКА")
    
    wallets = key_vault.list_wallets()
    
    if not wallets:
        print("   Нет сохраненных кошельков")
        return None
    
    print(f"   Доступные кошельки:")
    for i, wallet in enumerate(wallets, 1):
        network_marker = "🌐" if wallet['network'] == 'opn_testnet' else "🔗"
        name_suffix = f" - {wallet['wallet_metadata'].get('name', '')}" if wallet['wallet_metadata'].get('name') else ""
        print(f"   {i}. {network_marker} {wallet['address']}{name_suffix} (ID: {wallet['id']})")
    
    try:
        choice = int(input("\nНомер кошелька: ").strip())
        
        if 1 <= choice <= len(wallets):
            selected_wallet = wallets[choice-1]
            print(f"✅ Выбран кошелек: {selected_wallet['address']}")
            return selected_wallet['id']
        else:
            print("❌ Неверный номер кошелька")
            return None
            
    except ValueError:
        print("❌ Неверный ввод")
        return None


async def check_wallet_balance(wallet_id: int, crypto: CryptoManager, key_vault: KeyVault):
    """Проверить баланс кошелька"""
    try:
        print("\n💰 ПРОВЕРКА БАЛАНСА")
        
        # Получаем данные кошелька
        wallet_data = key_vault.list_wallets()
        selected_wallet = next((w for w in wallet_data if w['id'] == wallet_id), None)
        
        if not selected_wallet:
            print("❌ Кошелек не найден")
            return
        
        print(f"   Адрес: {selected_wallet['address']}")
        
        # Создаем временный менеджер для проверки баланса
        swap_manager = AutomatedSwapManager(wallet_id, crypto, key_vault)
        
        # Проверяем баланс OPN
        print("\n🔍 Проверяю балансы...")
        
        balance_opn = await swap_manager.get_balance("OPN")
        if balance_opn.get('success'):
            print(f"   • OPN: {balance_opn['formatted']}")
        else:
            print(f"   • OPN: Ошибка - {balance_opn.get('error', 'Неизвестная ошибка')}")
        
        # Проверяем балансы токенов
        for token in ["WOPN", "OPNT", "WETH"]:
            balance = await swap_manager.get_balance(token)
            if balance.get('success'):
                print(f"   • {token}: {balance['formatted']}")
        
        # Проверяем безопасность
        print(f"\n🛡️ Проверка безопасности:")
        if key_vault.verify_wallet_address(wallet_id):
            print("   ✅ Адрес кошелька верифицирован")
        else:
            print("   ❌ ВНИМАНИЕ: Адрес кошелька не соответствует приватному ключу!")
            
    except Exception as e:
        print(f"❌ Ошибка проверки баланса: {e}")


async def run_automatic_swap_tests(wallet_id: int, crypto: CryptoManager, 
                                  key_vault: KeyVault, test_count: int = None):
    """Запуск автоматических тестов свапов"""
    try:
        print("\n" + "="*60)
        print("🤖 ЗАПУСК АВТОМАТИЧЕСКИХ ТЕСТОВ СВАПОВ")
        print("="*60)
        
        # Создаем менеджер свапов
        swap_manager = AutomatedSwapManager(wallet_id, crypto, key_vault)
        
        # Запускаем тесты
        stats = await swap_manager.run_automatic_tests(test_count)
        
        # Сохраняем результаты в лог
        db_manager.log_wallet_access(
            wallet_id=wallet_id,
            action='auto_tests_completed',
            ip_address='127.0.0.1',
            details=f"Тестов: {stats['total_tests']}, Успешно: {stats['successful']}"
        )
        
        return stats
        
    except Exception as e:
        print(f"❌ Ошибка при запуске тестов: {e}")
        import traceback
        traceback.print_exc()
        return {'success': False, 'error': str(e)}


async def delete_wallet_menu(wallet_id: int, key_vault: KeyVault) -> bool:
    """Меню удаления кошелька"""
    print("\n🗑️ УДАЛЕНИЕ КОШЕЛЬКА")
    
    wallet_data = key_vault.list_wallets()
    selected_wallet = next((w for w in wallet_data if w['id'] == wallet_id), None)
    
    if not selected_wallet:
        print("❌ Кошелек не найден")
        return False
    
    print(f"   Адрес: {selected_wallet['address']}")
    print(f"   ID: {selected_wallet['id']}")
    print(f"   Создан: {selected_wallet['creation_date'].strftime('%Y-%m-%d %H:%M')}")
    
    confirm = input(f"\n❌ ВНИМАНИЕ: Это действие нельзя отменить!\nУдалить кошелек? (y/n): ").strip().lower()
    
    if confirm == 'y':
        if key_vault.delete_wallet(wallet_id, '127.0.0.1'):
            print("✅ Кошелек удален")
            return True
        else:
            print("❌ Ошибка удаления кошелька")
            return False
    else:
        print("⏸️ Удаление отменено")
        return False


# ============================================================================
# ГЛАВНОЕ МЕНЮ СИСТЕМЫ
# ============================================================================

async def interactive_menu():
    """Интерактивное меню системы"""
    
    # Инициализация системы
    crypto, key_vault = await initialize_system()
    selected_wallet_id = None
    
    while True:
        print("\n" + "="*60)
        print("📱 ГЛАВНОЕ МЕНЮ OPN TESTNET")
        print("="*60)
        
        # Показываем выбранный кошелек
        if selected_wallet_id:
            wallet_data = key_vault.list_wallets()
            selected_wallet = next((w for w in wallet_data if w['id'] == selected_wallet_id), None)
            if selected_wallet:
                print(f"   🎯 Активный кошелек: {selected_wallet['address']} (ID: {selected_wallet_id})")
                
                # Показываем имя если есть
                if selected_wallet['wallet_metadata'].get('name'):
                    print(f"   📛 Имя: {selected_wallet['wallet_metadata']['name']}")
            else:
                # Если кошелек не найден (удален), сбрасываем выбор
                print("   ⚠️  Предыдущий кошелек не найден")
                selected_wallet_id = None
        else:
            print("   ℹ️  Кошелек не выбран")
        
        print("\n📋 ВЫБЕРИТЕ ДЕЙСТВИЕ:")
        print("   1. Создать новый кошелек")
        print("   2. Импортировать существующий кошелек")
        print("   3. Показать список кошельков")
        print("   4. Выбрать кошелек")
        print("   5. Проверить баланс выбранного кошелька")
        print("   6. 🤖 Запустить автоматические тесты свапов")
        print("   7. 🛡️ Проверить безопасность кошелька")
        print("   8. Удалить кошелек")
        print("   9. Выход")
        
        try:
            choice = input("\nВаш выбор: ").strip()
            
            if choice == '1':
                wallet_id = await create_test_wallet(key_vault)
                if wallet_id:
                    selected_wallet_id = wallet_id
                    print(f"✅ Новый кошелек создан и выбран (ID: {wallet_id})")
            
            elif choice == '2':
                wallet_id = await import_wallet_menu(key_vault)
                if wallet_id:
                    selected_wallet_id = wallet_id
                    print(f"✅ Кошелек импортирован и выбран (ID: {wallet_id})")
            
            elif choice == '3':
                await list_wallets(key_vault)
            
            elif choice == '4':
                wallet_id = await select_wallet_menu(key_vault)
                if wallet_id:
                    selected_wallet_id = wallet_id
            
            elif choice == '5':
                if selected_wallet_id:
                    await check_wallet_balance(selected_wallet_id, crypto, key_vault)
                else:
                    print("⚠️  Сначала выберите кошелек (пункт 4)")
            
            elif choice == '6':
                if selected_wallet_id:
                    test_count = input(f"\nКоличество тестов (по умолчанию {AUTO_TEST_CONFIG['test_count']}): ").strip()
                    test_count = int(test_count) if test_count.isdigit() else AUTO_TEST_CONFIG['test_count']
                    
                    if test_count > 0:
                        await run_automatic_swap_tests(selected_wallet_id, crypto, key_vault, test_count)
                    else:
                        print("❌ Количество тестов должно быть больше 0")
                else:
                    print("⚠️  Сначала выберите кошелек (пункт 4)")
            
            elif choice == '7':
                if selected_wallet_id:
                    print("\n🛡️ ПРОВЕРКА БЕЗОПАСНОСТИ КОШЕЛЬКА")
                    
                    wallet_data = key_vault.list_wallets()
                    selected_wallet = next((w for w in wallet_data if w['id'] == selected_wallet_id), None)
                    
                    if selected_wallet:
                        print(f"   Адрес: {selected_wallet['address']}")
                        
                        if key_vault.verify_wallet_address(selected_wallet_id):
                            print("   ✅ Адрес кошелька соответствует приватному ключу")
                            print("   ✅ Ключ успешно расшифровывается")
                            print("   ✅ Кошелек активен и готов к использованию")
                        else:
                            print("   ❌ КРИТИЧЕСКАЯ ОШИБКА: Адрес кошелька не соответствует приватному ключу!")
                            print("   ⚠️  Возможные причины:")
                            print("      • Ключ был изменен после импорта")
                            print("      • Ошибка при шифровании/расшифровке")
                            print("      • Повреждение данных в БД")
                    else:
                        print("❌ Кошелек не найден")
                else:
                    print("⚠️  Сначала выберите кошелек (пункт 4)")
            
            elif choice == '8':
                if selected_wallet_id:
                    if await delete_wallet_menu(selected_wallet_id, key_vault):
                        selected_wallet_id = None
                else:
                    print("⚠️  Сначала выберите кошелек (пункт 4)")
            
            elif choice == '9':
                print("\n👋 До свидания!")
                break
            
            else:
                print("❌ Неверный выбор. Попробуйте снова.")
        
        except KeyboardInterrupt:
            print("\n\n⏹️ Прервано пользователем")
            continue
        except Exception as e:
            print(f"❌ Ошибка: {e}")
            import traceback
            traceback.print_exc()


# ============================================================================
# ОСНОВНАЯ ФУНКЦИЯ
# ============================================================================

async def main():
    """Главная функция системы"""
    
    print("\n" + "="*60)
    print("🚀 OPN TESTNET SECURE MANAGEMENT SYSTEM v3.0")
    print("="*60)
    print("   • Безопасное шифрование ключей AES-256-GCM")
    print("   • Автоматические свапы с повторными попытками")
    print("   • Полная поддержка OPNswap (Uniswap V2)")
    print("   • Защищенная SQLite база данных")
    print("="*60)
    
    try:
        # Запускаем интерактивное меню
        await interactive_menu()
        
    except KeyboardInterrupt:
        print("\n\n👋 Программа завершена пользователем")
    except Exception as e:
        print(f"\n❌ Критическая ошибка: {e}")
        import traceback
        traceback.print_exc()
    finally:
        print("\n" + "="*60)
        print("✅ СИСТЕМА ЗАВЕРШИЛА РАБОТУ")
        print("="*60)


if __name__ == "__main__":
    # Настройка логгера
    logger.remove()
    logger.add(
        sys.stderr,
        format="<green>{time:YYYY-MM-DD HH:mm:ss}</green> | <level>{level: <8}</level> | <cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - <level>{message}</level>",
        level="INFO"
    )
    
    # Запуск системы
    asyncio.run(main())