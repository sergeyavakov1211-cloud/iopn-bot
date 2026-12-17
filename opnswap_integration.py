"""
Интеграция с официальным DEX OPNswap на OPN Testnet
Адрес: https://swap.iopn.tech
"""
import asyncio
import time
from typing import Dict, Any, Optional, List
from web3 import Web3
from web3.contract import Contract
from eth_account import Account as EthAccount
from loguru import logger

# ============================================================================
# КОНФИГУРАЦИЯ OPNswap (РЕАЛЬНЫЕ ДАННЫЕ)
# ============================================================================
OPN_DEX_CONFIG = {
    "name": "OPNswap",
    "website": "https://swap.iopn.tech",
    "chain_id": 984,
    "rpc_url": "https://testnet-rpc.iopn.tech",
    
    # РЕАЛЬНЫЕ КОНТРАКТЫ OPNswap
    "router": "0xB489bce5c9c9364da2D1D1Bc5CE4274F63141885",
    "factory": "0x8860242B65611dfd077aEe26C3C7920813dF9208",  # Из логов
    "weth": "0x4200000000000000000000000000000000000006",
    
    # ТОКЕНЫ
    "tokens": {
        "OPN": "0x0000000000000000000000000000000000000000",
        "WOPN": "0xbc022c9deb5af250a526321d16ef52e39b4dbd84",
        "OPNT": "0x2aEc1Db9197Ff284011A6A1d0752AD03F5782B0d",
    },
    
    "slippage": 1.0,
    "deadline_minutes": 30,
}

# ============================================================================
# ABI КОНТРАКТОВ
# ============================================================================
UNISWAP_V2_ROUTER_ABI = [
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

FACTORY_ABI = [
    {
        "inputs": [
            {"internalType": "address", "name": "tokenA", "type": "address"},
            {"internalType": "address", "name": "tokenB", "type": "address"}
        ],
        "name": "getPair",
        "outputs": [{"internalType": "address", "name": "pair", "type": "address"}],
        "stateMutability": "view",
        "type": "function"
    }
]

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
# КЛАСС OPNSWAP
# ============================================================================
class OPNSwap:
    def __init__(self, private_key: str = None, rpc_url: str = None):
        self.private_key = private_key
        self.rpc_url = rpc_url or OPN_DEX_CONFIG["rpc_url"]
        
        self.w3 = Web3(Web3.HTTPProvider(self.rpc_url))
        if not self.w3.is_connected():
            raise ConnectionError(f"Не удалось подключиться к RPC: {self.rpc_url}")
        
        logger.info(f"✅ Подключено к OPN Testnet (Chain ID: {self.w3.eth.chain_id})")
        
        if private_key:
            self.account = EthAccount.from_key(private_key)
            self.address = self.account.address
            logger.info(f"📱 Кошелек: {self.address}")
        else:
            self.account = None
            self.address = None
            logger.info("🔍 Режим только для чтения")
        
        self._load_contracts()
    
    def _load_contracts(self):
        try:
            router_address = OPN_DEX_CONFIG["router"]
            logger.info(f"🔄 Загружаю роутер: {router_address}")
            
            self.router = self.w3.eth.contract(
                address=self.w3.to_checksum_address(router_address),
                abi=UNISWAP_V2_ROUTER_ABI
            )
            
            # Получаем реальные адреса из роутера
            try:
                weth_address = self.router.functions.WETH().call()
                OPN_DEX_CONFIG["weth"] = weth_address
                logger.info(f"🔗 WETH адрес: {weth_address}")
            except Exception as e:
                logger.warning(f"Не удалось получить WETH: {e}")
            
            try:
                factory_address = self.router.functions.factory().call()
                OPN_DEX_CONFIG["factory"] = factory_address
                logger.info(f"🏭 Фабрика: {factory_address}")
            except Exception as e:
                logger.warning(f"Не удалось получить фабрику: {e}")
            
            # Загружаем WETH
            self.weth = self.w3.eth.contract(
                address=self.w3.to_checksum_address(OPN_DEX_CONFIG["weth"]),
                abi=ERC20_ABI
            )
            
            # Загружаем фабрику
            self.factory = self.w3.eth.contract(
                address=self.w3.to_checksum_address(OPN_DEX_CONFIG["factory"]),
                abi=FACTORY_ABI
            )
            
            logger.success("✅ Контракты загружены")
            
        except Exception as e:
            logger.error(f"❌ Ошибка загрузки контрактов: {e}")
            raise
    
    async def check_available_pools(self):
        """Проверяет доступные пулы ликвидности"""
        print("\n" + "="*60)
        print("ПРОВЕРКА ДОСТУПНЫХ ПУЛОВ ЛИКВИДНОСТИ")
        print("="*60)
        
        pairs_to_check = [
            ("WETH", OPN_DEX_CONFIG["weth"], "WOPN", OPN_DEX_CONFIG["tokens"]["WOPN"]),
            ("WETH", OPN_DEX_CONFIG["weth"], "OPNT", OPN_DEX_CONFIG["tokens"]["OPNT"]),
            ("WOPN", OPN_DEX_CONFIG["tokens"]["WOPN"], "OPNT", OPN_DEX_CONFIG["tokens"]["OPNT"]),
        ]
        
        existing_pools = []
        
        for token1_name, token1_addr, token2_name, token2_addr in pairs_to_check:
            try:
                pool_address = self.factory.functions.getPair(
                    self.w3.to_checksum_address(token1_addr),
                    self.w3.to_checksum_address(token2_addr)
                ).call()
                
                if pool_address != "0x0000000000000000000000000000000000000000":
                    print(f"✅ Пул {token1_name}/{token2_name} существует")
                    print(f"   Адрес пула: {pool_address}")
                    
                    # Проверяем балансы в пуле
                    pool_contract = self.w3.eth.contract(
                        address=pool_address,
                        abi=ERC20_ABI
                    )
                    try:
                        pool_balance = pool_contract.functions.balanceOf(self.address).call()
                        if pool_balance > 0:
                            print(f"   У вас есть доля в пуле: {pool_balance}")
                    except:
                        pass
                    
                    existing_pools.append({
                        "token1": token1_name,
                        "token2": token2_name,
                        "address": pool_address,
                        "token1_addr": token1_addr,
                        "token2_addr": token2_addr
                    })
                else:
                    print(f"❌ Пул {token1_name}/{token2_name} не найден")
                    
            except Exception as e:
                print(f"⚠️ Ошибка проверки пары {token1_name}/{token2_name}: {e}")
        
        return existing_pools
    
    async def get_token_info(self, token_address: str) -> Dict[str, Any]:
        """Получает информацию о токене"""
        try:
            token = self.w3.eth.contract(
                address=self.w3.to_checksum_address(token_address),
                abi=ERC20_ABI
            )
            
            return {
                "address": token_address,
                "name": token.functions.name().call(),
                "symbol": token.functions.symbol().call(),
                "decimals": token.functions.decimals().call(),
                "balance": token.functions.balanceOf(self.address).call() if self.address else 0
            }
        except Exception as e:
            return {"address": token_address, "error": str(e)}
    
    async def get_balance(self, token_address: str = None) -> Dict[str, Any]:
        """Получает баланс"""
        try:
            if not self.address:
                return {"error": "Кошелек не инициализирован"}
            
            if token_address is None or token_address == OPN_DEX_CONFIG["tokens"]["OPN"]:
                balance_wei = self.w3.eth.get_balance(self.address)
                balance_opn = self.w3.from_wei(balance_wei, 'ether')
                
                return {
                    'token': 'OPN',
                    'balance_human': float(balance_opn),
                    'formatted': f"{balance_opn} OPN",
                }
            else:
                token = self.w3.eth.contract(
                    address=self.w3.to_checksum_address(token_address),
                    abi=ERC20_ABI
                )
                
                symbol = token.functions.symbol().call()
                decimals = token.functions.decimals().call()
                balance = token.functions.balanceOf(self.address).call()
                balance_human = balance / (10 ** decimals)
                
                return {
                    'token': symbol,
                    'balance_human': float(balance_human),
                    'formatted': f"{balance_human:.6f} {symbol}",
                }
                
        except Exception as e:
            logger.error(f"Ошибка получения баланса: {e}")
            return {"error": str(e)}
    
    async def get_quote(self, amount_in: float, token_in: str, token_out: str) -> Dict[str, Any]:
        """Получает котировку"""
        try:
            # Определяем адреса токенов
            if token_in == "OPN":
                token_in_addr = OPN_DEX_CONFIG["tokens"]["OPN"]
            else:
                token_in_addr = OPN_DEX_CONFIG["tokens"].get(token_in.upper(), token_in)
            
            if token_out == "OPN":
                token_out_addr = OPN_DEX_CONFIG["tokens"]["OPN"]
            else:
                token_out_addr = OPN_DEX_CONFIG["tokens"].get(token_out.upper(), token_out)
            
            # Получаем decimals
            token_in_decimals = 18 if token_in_addr == OPN_DEX_CONFIG["tokens"]["OPN"] else await self._get_token_decimals(token_in_addr)
            token_out_decimals = 18 if token_out_addr == OPN_DEX_CONFIG["tokens"]["OPN"] else await self._get_token_decimals(token_out_addr)
            
            amount_in_wei = int(amount_in * (10 ** token_in_decimals))
            
            # Строим путь
            path = []
            if token_in_addr == OPN_DEX_CONFIG["tokens"]["OPN"]:
                path.append(self.weth.address)
            else:
                path.append(token_in_addr)
            
            if token_out_addr == OPN_DEX_CONFIG["tokens"]["OPN"]:
                path.append(self.weth.address)
            else:
                path.append(token_out_addr)
            
            # Если токены одинаковые, возвращаем 1:1
            if len(path) == 1:
                return {
                    'success': True,
                    'amount_in': amount_in,
                    'amount_out': amount_in,
                    'price': 1.0,
                    'path': path,
                }
            
            # Получаем котировку
            amounts = self.router.functions.getAmountsOut(amount_in_wei, path).call()
            amount_out_wei = amounts[-1]
            amount_out_human = amount_out_wei / (10 ** token_out_decimals)
            
            return {
                'success': True,
                'amount_in': amount_in,
                'amount_out': amount_out_human,
                'price': amount_out_human / amount_in if amount_in > 0 else 0,
                'path': path,
            }
            
        except Exception as e:
            logger.error(f"Ошибка котировки: {e}")
            return {"success": False, "error": str(e)}
    
    async def _get_token_decimals(self, token_address: str) -> int:
        """Получает decimals токена"""
        if token_address == OPN_DEX_CONFIG["tokens"]["OPN"]:
            return 18
        
        try:
            token = self.w3.eth.contract(
                address=self.w3.to_checksum_address(token_address),
                abi=ERC20_ABI
            )
            return token.functions.decimals().call()
        except:
            return 18
    
    async def swap_exact_opn_for_token(self, opn_amount: float, token_out: str, slippage: float = None) -> Dict[str, Any]:
        """Свап OPN на токен"""
        if not self.private_key:
            return {"success": False, "error": "Нет приватного ключа"}
        
        try:
            slippage = slippage or OPN_DEX_CONFIG["slippage"]
            
            # Получаем котировку
            quote = await self.get_quote(opn_amount, "OPN", token_out)
            if not quote.get("success"):
                return quote
            
            # Проверяем баланс
            balance = await self.get_balance()
            if balance.get("balance_human", 0) < opn_amount:
                return {"success": False, "error": "Недостаточно OPN"}
            
            # Определяем адрес выходного токена
            if token_out == "OPN":
                token_out_addr = OPN_DEX_CONFIG["tokens"]["OPN"]
            else:
                token_out_addr = OPN_DEX_CONFIG["tokens"].get(token_out.upper(), token_out)
            
            # Получаем информацию о токене
            token_info = await self.get_token_info(token_out_addr)
            token_symbol = token_info.get("symbol", token_out)
            
            # Конвертируем
            amount_in_wei = self.w3.to_wei(opn_amount, 'ether')
            amount_out_min = quote["amount_out"] * (1 - slippage / 100)
            
            # Получаем decimals выходного токена
            token_out_decimals = await self._get_token_decimals(token_out_addr)
            amount_out_min_wei = int(amount_out_min * (10 ** token_out_decimals))
            
            # Строим путь
            path = [self.weth.address, token_out_addr]
            
            # Подготавливаем транзакцию
            deadline = int(time.time()) + (OPN_DEX_CONFIG["deadline_minutes"] * 60)
            nonce = self.w3.eth.get_transaction_count(self.address)
            gas_price = self.w3.eth.gas_price
            
            tx = self.router.functions.swapExactETHForTokens(
                amount_out_min_wei,
                path,
                self.address,
                deadline
            ).build_transaction({
                'chainId': OPN_DEX_CONFIG["chain_id"],
                'value': amount_in_wei,
                'gas': 250000,
                'gasPrice': gas_price,
                'nonce': nonce,
            })
            
            # Подписываем и отправляем
            signed_tx = self.w3.eth.account.sign_transaction(tx, self.private_key)
            tx_hash = self.w3.eth.send_raw_transaction(signed_tx.raw_transaction)
            tx_hash_hex = tx_hash.hex()
            
            logger.success(f"✅ Свап отправлен: {tx_hash_hex}")
            
            # Ждем подтверждения
            receipt = await self._wait_for_transaction(tx_hash_hex)
            
            if receipt and receipt.get('status') == 1:
                return {
                    "success": True,
                    "tx_hash": tx_hash_hex,
                    "amount_in": opn_amount,
                    "amount_out": quote["amount_out"],
                    "token_out": token_symbol,
                    "explorer_url": f"https://testnet.iopn.tech/tx/{tx_hash_hex}"
                }
            else:
                return {
                    "success": False,
                    "error": "Транзакция не подтверждена",
                    "tx_hash": tx_hash_hex
                }
            
        except Exception as e:
            logger.error(f"❌ Ошибка свапа: {e}")
            return {"success": False, "error": str(e)}
    
    async def _wait_for_transaction(self, tx_hash: str, timeout: int = 120) -> Optional[Dict]:
        """Ожидает подтверждения транзакции"""
        start_time = time.time()
        
        while time.time() - start_time < timeout:
            try:
                receipt = self.w3.eth.get_transaction_receipt(tx_hash)
                if receipt is not None:
                    return receipt
            except:
                pass
            
            await asyncio.sleep(3)
        
        return None

# ============================================================================
# ОСНОВНАЯ ФУНКЦИЯ
# ============================================================================
async def main():
    print("="*70)
    print("OPNSWAP ИНТЕГРАЦИЯ - ПОЛНАЯ ВЕРСИЯ")
    print("="*70)
    
    # Ваш приватный ключ
    private_key = __import__("os").getenv("IOPN_PRIVATE_KEY", "")
    
    try:
        print("\n1. 🔐 Инициализация...")
        swap = OPNSwap(private_key=private_key)
        
        print("\n2. 💰 Балансы:")
        # OPN баланс
        opn_balance = await swap.get_balance()
        print(f"   • OPN: {opn_balance.get('formatted', '0')}")
        
        # Балансы токенов
        for token_name in ["WOPN", "OPNT"]:
            token_addr = OPN_DEX_CONFIG["tokens"][token_name]
            balance = await swap.get_balance(token_addr)
            print(f"   • {token_name}: {balance.get('formatted', '0')}")
        
        print("\n3. 🔍 Проверка пулов ликвидности...")
        pools = await swap.check_available_pools()
        
        if not pools:
            print("\n⚠️  Нет доступных пулов!")
            print("   Возможные причины:")
            print("   1. Ликвидность не добавлена в OPNswap")
            print("   2. Неверные адреса контрактов")
            print("   3. Сеть не синхронизирована")
            return
        
        print("\n4. 💱 Доступные для свапа пары:")
        for pool in pools:
            print(f"   • {pool['token1']} ↔ {pool['token2']}")
        
        # Если есть OPN, пробуем сделать тестовый свап
        if opn_balance.get('balance_human', 0) > 0.001:
            print("\n5. 🚀 Тестовый свап")
            
            # Пробуем свапнуть на WOPN если есть пул
            wopn_pool = next((p for p in pools if p['token2'] == 'WOPN'), None)
            
            if wopn_pool:
                print(f"   Доступен свап OPN → WOPN")
                print(f"   Ваш баланс OPN: {opn_balance['balance_human']}")
                
                confirm = input("   Свапнуть 0.001 OPN на WOPN? (y/n): ")
                
                if confirm.lower() == 'y':
                    print("\n   🔄 Выполняю свап...")
                    result = await swap.swap_exact_opn_for_token(0.001, "WOPN", slippage=15.0)
                    
                    if result.get("success"):
                        print(f"\n   ✅ УСПЕХ!")
                        print(f"   Транзакция: {result['tx_hash']}")
                        print(f"   Explorer: {result['explorer_url']}")
                        print(f"   Получено: ~{result['amount_out']} WOPN")
                    else:
                        print(f"\n   ❌ Ошибка: {result.get('error')}")
                else:
                    print("   ⏸️ Свап отменен")
            else:
                print("   ⚠️ Нет доступного пула для свапа OPN → WOPN")
        else:
            print("\n⚠️  Недостаточно OPN для теста")
            print("   Получите OPN: https://faucet.iopn.tech")
        
    except Exception as e:
        print(f"\n❌ Критическая ошибка: {e}")
        import traceback
        traceback.print_exc()
    
    print("\n" + "="*70)
    print("✅ Завершено")
    print("="*70)

if __name__ == "__main__":
    asyncio.run(main())