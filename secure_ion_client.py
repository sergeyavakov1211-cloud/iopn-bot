"""
Безопасный клиент для работы с OPN Testnet с интеграцией БД
"""
import asyncio
import hashlib
import time
from typing import Optional, Dict, Any, List
from web3 import Web3
from web3.contract import Contract
from eth_account import Account as EthAccount
from eth_account.messages import encode_defunct
from loguru import logger
import ipaddress
import re

from database_models import db_manager, EncryptedWallet, TransactionLog, WalletLog, FailedAttempt
from crypto_manager import CryptoManager, KeyVault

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


class SecureIONClient:
    """Безопасный клиент с интеграцией БД и шифрованием"""
    
    def __init__(self, wallet_id: int, crypto_manager: CryptoManager, 
                 key_vault: KeyVault, request_ip: str = ''):
        """
        Инициализация безопасного клиента
        
        Args:
            wallet_id: ID кошелька в БД
            crypto_manager: Менеджер шифрования
            key_vault: Хранилище ключей
            request_ip: IP адрес для безопасности
        """
        self.wallet_id = wallet_id
        self.crypto = crypto_manager
        self.key_vault = key_vault
        self.request_ip = self._validate_ip(request_ip)
        
        # Получаем приватный ключ из защищенного хранилища
        self.private_key = self._retrieve_private_key()
        if not self.private_key:
            raise ValueError(f"Не удалось получить ключ для кошелька {wallet_id}")
        
        # Инициализация аккаунта и Web3
        self.account = EthAccount.from_key(self.private_key)
        self.wallet_address = self.account.address
        
        # Настройка Web3
        self.web3 = Web3(Web3.HTTPProvider(OPN_CONFIG['rpc_url']))
        self.check_connection()
        
        # Логирование успешной инициализации
        self._log_action('client_initialized', 'success', 
                        f'Client initialized for {self.wallet_address}')
        
        logger.info(f"✅ Безопасный клиент инициализирован для {self.wallet_address}")
    
    def _validate_ip(self, ip: str) -> str:
        """Валидация IP адреса"""
        if not ip:
            return 'unknown'
        try:
            ipaddress.ip_address(ip)
            return ip
        except ValueError:
            logger.warning(f"Невалидный IP адрес: {ip}")
            return 'invalid'
    
    def _retrieve_private_key(self) -> Optional[str]:
        """Безопасное получение приватного ключа"""
        private_key = self.key_vault.retrieve_wallet(self.wallet_id, self.request_ip)
        
        if not private_key:
            logger.error(f"Не удалось получить приватный ключ для кошелька {self.wallet_id}")
            self._log_action('key_retrieval', 'failed', 
                           f'Failed to retrieve key for wallet {self.wallet_id}')
        
        return private_key
    
    def _log_action(self, action: str, status: str, details: str = ''):
        """Логирование действия"""
        db_manager.add_wallet_log(
            wallet_id=self.wallet_id,
            action=action,
            status=status,
            details=details[:4000],
            ip=self.request_ip,
            user_agent='SecureIONClient/1.0'
        )
    
    def check_connection(self):
        """Проверка подключения к сети"""
        if not self.web3.is_connected():
            self._log_action('network_check', 'failed', 'Cannot connect to RPC')
            raise ConnectionError(f"Не удалось подключиться к {OPN_CONFIG['rpc_url']}")
        
        network_id = self.web3.eth.chain_id
        if network_id != OPN_CONFIG['chain_id']:
            logger.warning(f"Chain ID сети ({network_id}) не совпадает с ожидаемым ({OPN_CONFIG['chain_id']})")
        
        self._log_action('network_check', 'success', 
                        f'Connected to network ID {network_id}')
    
    async def get_balance(self) -> Dict[str, Any]:
        """Получение баланса с логированием"""
        try:
            balance_wei = self.web3.eth.get_balance(self.wallet_address)
            balance_opn = self.web3.from_wei(balance_wei, 'ether')
            
            result = {
                'wei': balance_wei,
                'opn': float(balance_opn),
                'formatted': f"{balance_opn} {OPN_CONFIG['currency_symbol']}"
            }
            
            self._log_action('get_balance', 'success', 
                           f'Balance: {result["formatted"]}')
            
            return result
            
        except Exception as e:
            logger.error(f"Ошибка при получении баланса: {e}")
            self._log_action('get_balance', 'failed', str(e))
            return {'wei': 0, 'opn': 0, 'formatted': '0 OPN'}
    
    async def sign_message(self, message: str) -> Optional[str]:
        """Безопасное подписание сообщения"""
        try:
            message_hash = hashlib.sha256(message.encode()).hexdigest()[:16]
            
            message_encoded = encode_defunct(text=message)
            signed_message = self.web3.eth.account.sign_message(
                message_encoded, 
                private_key=self.private_key
            )
            signature = signed_message.signature.hex()
            
            self._log_action('sign_message', 'success', 
                           f'Message hash: {message_hash}, Signature: {signature[:20]}...')
            
            return signature
            
        except Exception as e:
            logger.error(f"Ошибка подписания сообщения: {e}")
            self._log_action('sign_message', 'failed', str(e))
            return None
    
    async def send_transaction(self, to_address: str, value_opn: float,
                              data: Optional[str] = None) -> Optional[str]:
        """
        Безопасная отправка транзакции с полным логированием
        """
        try:
            # Валидация адреса
            if not self._validate_address(to_address):
                self._log_action('send_transaction', 'failed', 
                               f'Invalid address: {to_address}')
                return None
            
            # Проверка баланса
            balance = await self.get_balance()
            value_wei = self.web3.to_wei(value_opn, 'ether')
            
            if balance['wei'] < value_wei:
                self._log_action('send_transaction', 'failed',
                               f'Insufficient balance: {balance["formatted"]}')
                return None
            
            # Подготовка транзакции
            nonce = self.web3.eth.get_transaction_count(self.wallet_address)
            gas_price = max(
                OPN_CONFIG['min_gas_price'],
                self.web3.eth.gas_price
            )
            
            transaction = {
                'chainId': OPN_CONFIG['chain_id'],
                'nonce': nonce,
                'to': self.web3.to_checksum_address(to_address),
                'value': value_wei,
                'gasPrice': gas_price,
                'data': data or '0x',
            }
            
            # Оценка газа
            gas_estimate = self.web3.eth.estimate_gas(transaction)
            transaction['gas'] = int(gas_estimate * 1.1)
            
            # Расчет комиссии
            fee_wei = transaction['gas'] * gas_price
            fee_opn = self.web3.from_wei(fee_wei, 'ether')
            
            # Подпись и отправка
            signed_txn = self.web3.eth.account.sign_transaction(
                transaction, 
                self.private_key
            )
            
            tx_hash = self.web3.eth.send_raw_transaction(signed_txn.raw_transaction)
            tx_hash_hex = tx_hash.hex()
            
            # Сохранение транзакции в БД
            self._save_transaction(
                tx_hash=tx_hash_hex,
                to_address=to_address,
                value_wei=value_wei,
                gas_used=transaction['gas'],
                gas_price=gas_price,
                status='pending'
            )
            
            # Логирование
            log_details = (f"Tx: {tx_hash_hex}, "
                          f"To: {to_address}, "
                          f"Value: {value_opn} OPN, "
                          f"Fee: {fee_opn} OPN")
            
            self._log_action('send_transaction', 'success', log_details)
            
            logger.success(f"✅ Транзакция отправлена: {tx_hash_hex}")
            logger.info(f"📊 Explorer: {OPN_CONFIG['explorer_url']}/tx/{tx_hash_hex}")
            
            # Запуск мониторинга подтверждения
            asyncio.create_task(self._monitor_transaction(tx_hash_hex))
            
            return tx_hash_hex
            
        except Exception as e:
            logger.error(f"❌ Ошибка отправки транзакции: {e}")
            self._log_action('send_transaction', 'failed', str(e))
            return None
    
    def _validate_address(self, address: str) -> bool:
        """Валидация Ethereum адреса"""
        if not re.match(r'^0x[a-fA-F0-9]{40}$', address):
            return False
        try:
            self.web3.to_checksum_address(address)
            return True
        except ValueError:
            return False
    
    def _save_transaction(self, tx_hash: str, to_address: str, value_wei: int,
                         gas_used: int, gas_price: int, status: str):
        """Сохранение транзакции в БД"""
        with db_manager.get_session() as session:
            tx = TransactionLog(
                wallet_id=self.wallet_id,
                tx_hash=tx_hash,
                from_address=self.wallet_address,
                to_address=to_address,
                value=value_wei,
                gas_used=gas_used,
                gas_price=gas_price,
                status=status,
                network='opn_testnet',
                explorer_url=f"{OPN_CONFIG['explorer_url']}/tx/{tx_hash}"
            )
            session.add(tx)
    
    async def _monitor_transaction(self, tx_hash: str, max_attempts: int = 40):
        """
        Мониторинг подтверждения транзакции
        
        Args:
            tx_hash: Хэш транзакции
            max_attempts: Максимальное количество проверок
        """
        for attempt in range(max_attempts):
            try:
                receipt = self.web3.eth.get_transaction_receipt(tx_hash)
                
                if receipt is not None:
                    status = 'success' if receipt.get('status') == 1 else 'failed'
                    
                    # Обновляем статус в БД
                    with db_manager.get_session() as session:
                        tx = session.query(TransactionLog).filter_by(tx_hash=tx_hash).first()
                        if tx:
                            tx.status = status
                            tx.gas_used = receipt.get('gasUsed', tx.gas_used)
                    
                    # Логируем результат
                    log_action = 'tx_confirmed' if status == 'success' else 'tx_failed'
                    self._log_action(log_action, status, f"Tx: {tx_hash}")
                    
                    logger.info(f"📦 Транзакция {tx_hash}: {status}")
                    return
                    
            except Exception as e:
                logger.debug(f"Ожидание подтверждения tx {tx_hash}: {e}")
            
            await asyncio.sleep(3)  # Проверяем каждые 3 секунды
        
        # Таймаут
        with db_manager.get_session() as session:
            tx = session.query(TransactionLog).filter_by(tx_hash=tx_hash).first()
            if tx:
                tx.status = 'timeout'
        
        self._log_action('tx_monitor', 'timeout', f"Tx: {tx_hash}")
        logger.warning(f"⏱️ Таймаут ожидания транзакции {tx_hash}")
    
    async def request_faucet(self, captcha_solution: str = None) -> Dict[str, Any]:
        """
        Запрос тестовых токенов с фаусета OPN (с учетом капчи)
        
        Args:
            captcha_solution: Решение капчи (если известно)
        
        Returns:
            Статус и инструкции
        """
        # Проверяем частоту запросов (макс 1 раз в 24 часа на кошелек)
        day_ago = time.time() - 86400  # 24 часа
        
        with db_manager.get_session() as session:
            recent_requests = session.query(WalletLog).filter(
                WalletLog.wallet_id == self.wallet_id,
                WalletLog.action == 'faucet_request',
                WalletLog.timestamp >= time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(day_ago))
            ).count()
            
            if recent_requests >= 1:
                logger.warning("Фаусет можно запрашивать не чаще 1 раза в 24 часа")
                self._log_action('faucet_request', 'rate_limited', 'Too many requests')
                return {
                    'success': False,
                    'message': 'Можно запрашивать не чаще 1 раза в 24 часа',
                    'next_request': time.strftime('%Y-%m-%d %H:%M', time.localtime(day_ago + 86400))
                }
        
        try:
            # Информация о фаусете
            result = {
                'success': True,
                'requires_captcha': True,
                'faucet_url': OPN_CONFIG['faucet_url'],
                'wallet_address': self.wallet_address,
                'return_address': '0x05b2fe1d1Ae9B69dAeb16090Af4841E7DA09B111',
                'instructions': [
                    '1. Перейдите по ссылке фаусета',
                    '2. Решите капчу',
                    f'3. Введите адрес: {self.wallet_address}',
                    '4. Нажмите "Request"',
                    '5. Токены поступят в течение 1-5 минут'
                ]
            }
            
            # Логируем запрос
            self._log_action('faucet_request', 'manual_required', 
                           f'Manual faucet request required for {self.wallet_address}')
            
            logger.info(f"ℹ️ Фаусет OPN требует капчу")
            logger.info(f"🔗 Ссылка: {OPN_CONFIG['faucet_url']}")
            logger.info(f"📝 Адрес для ввода: {self.wallet_address}")
            logger.info(f"↩️ Адрес для возврата: 0x05b2fe1d1Ae9B69dAeb16090Af4841E7DA09B111")
            
            return result
            
        except Exception as e:
            self._log_action('faucet_request', 'failed', str(e))
            logger.error(f"❌ Ошибка при работе с фаусетом: {e}")
            return {
                'success': False,
                'message': str(e)
            }


class SecurityAuditor:
    """Аудитор безопасности для проверки активности"""
    
    def __init__(self, db_manager):
        self.db = db_manager
    
    def check_suspicious_activity(self, hours: int = 24) -> List[dict]:
        """Проверка подозрительной активности за указанный период"""
        import time
        
        with self.db.get_session() as session:
            # Неудачные попытки доступа
            hour_ago = time.time() - hours * 3600
            failed_attempts = session.query(FailedAttempt).filter(
                FailedAttempt.timestamp >= time.strftime('%Y-%m-%d %H:%M:%S', 
                                                        time.localtime(hour_ago))
            ).all()
            
            # Подозрительные паттерны транзакций
            suspicious_txs = session.query(TransactionLog).filter(
                TransactionLog.status.in_(['failed', 'timeout'])
            ).all()
            
            return {
                'failed_attempts': len(failed_attempts),
                'suspicious_txs': len(suspicious_txs),
                'blocked_ips': [a.ip_address for a in failed_attempts if a.is_blocked],
                'recent_details': [
                    {
                        'type': 'failed_attempt',
                        'ip': a.ip_address,
                        'time': a.timestamp,
                        'details': a.details
                    } for a in failed_attempts[:10]  # Последние 10
                ]
            }
    
    def generate_security_report(self) -> dict:
        """Генерация отчета о безопасности"""
        import time
        
        with self.db.get_session() as session:
            total_wallets = session.query(EncryptedWallet).count()
            active_wallets = session.query(EncryptedWallet).filter_by(is_active=True).count()
            total_txs = session.query(TransactionLog).count()
            failed_txs = session.query(TransactionLog).filter_by(status='failed').count()
            blocked_ips = session.query(FailedAttempt).filter_by(is_blocked=True).count()
            
            success_rate = "N/A"
            if total_txs > 0:
                success_rate = f"{((total_txs - failed_txs) / total_txs * 100):.1f}%"
            
            return {
                'total_wallets': total_wallets,
                'active_wallets': active_wallets,
                'inactive_wallets': total_wallets - active_wallets,
                'total_transactions': total_txs,
                'success_rate': success_rate,
                'blocked_ips': blocked_ips,
                'last_audit': time.strftime('%Y-%m-%d %H:%M:%S')
            }