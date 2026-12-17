# crypto_manager.py
"""
Менеджер шифрования для безопасного хранения приватных ключей
"""

import os
import base64
import hashlib
import json
import secrets
from datetime import datetime
from typing import Optional, Tuple
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from loguru import logger


class CryptoManager:
    """Менеджер шифрования с использованием PBKDF2 и Fernet"""
    
    def __init__(self, master_password: str = None):
        """
        Инициализация менеджера шифрования
        
        Args:
            master_password: Мастер-пароль (если None, берется из переменной окружения)
        """
        if master_password is None:
            master_password = os.getenv("OPN_MASTER_PASSWORD")
            if not master_password:
                raise ValueError("Мастер-пароль не указан и не найден в переменных окружения OPN_MASTER_PASSWORD")
        
        self.master_password = master_password
        self._initialize_fernet()
        logger.info("✅ Менеджер шифрования инициализирован")
    
    def _initialize_fernet(self):
        """Инициализация Fernet шифрования"""
        # Создаем ключ из мастер-пароля
        salt = b'opn_salt_' + self.master_password.encode()[:8]
        kdf = PBKDF2HMAC(
            algorithm=hashes.SHA256(),
            length=32,
            salt=salt,
            iterations=100000,
        )
        key = base64.urlsafe_b64encode(kdf.derive(self.master_password.encode()))
        self.fernet = Fernet(key)
    
    def encrypt_private_key(self, private_key: str) -> str:
        """
        Шифрование приватного ключа
        
        Args:
            private_key: Приватный ключ в hex формате (0x...)
            
        Returns:
            Зашифрованный ключ в base64
        """
        try:
            # Добавляем метку времени для уникальности
            data = {
                "private_key": private_key,
                "timestamp": datetime.utcnow().isoformat(),
                "version": "1.0"
            }
            
            json_data = json.dumps(data).encode('utf-8')
            encrypted = self.fernet.encrypt(json_data)
            
            return base64.b64encode(encrypted).decode('utf-8')
            
        except Exception as e:
            logger.error(f"❌ Ошибка шифрования ключа: {e}")
            raise
    
    def decrypt_private_key(self, encrypted_key: str) -> str:
        """
        Расшифровка приватного ключа
        
        Args:
            encrypted_key: Зашифрованный ключ в base64
            
        Returns:
            Расшифрованный приватный ключ
        """
        try:
            encrypted_bytes = base64.b64decode(encrypted_key)
            decrypted_bytes = self.fernet.decrypt(encrypted_bytes)
            
            data = json.loads(decrypted_bytes.decode('utf-8'))
            
            # Проверяем версию
            if data.get("version") != "1.0":
                logger.warning(f"Версия данных отличается: {data.get('version')}")
            
            return data["private_key"]
            
        except Exception as e:
            logger.error(f"❌ Ошибка расшифровки ключа: {e}")
            raise
    
    def generate_salt(self, length: int = 16) -> str:
        """Генерация соли"""
        return secrets.token_hex(length)
    
    def hash_password(self, password: str, salt: str = None) -> Tuple[str, str]:
        """
        Хэширование пароля с солью
        
        Returns:
            Tuple[хешированный_пароль, соль]
        """
        if salt is None:
            salt = self.generate_salt()
        
        # Создаем хэш пароля с солью
        dk = hashlib.pbkdf2_hmac(
            'sha256',
            password.encode(),
            salt.encode(),
            100000
        )
        hashed = base64.b64encode(dk).decode('utf-8')
        
        return hashed, salt
    
    def verify_password(self, password: str, hashed_password: str, salt: str) -> bool:
        """Проверка пароля"""
        new_hash, _ = self.hash_password(password, salt)
        return new_hash == hashed_password


class KeyVault:
    """Безопасное хранилище ключей с доступом по паролю"""
    
    def __init__(self, crypto_manager: CryptoManager, db_manager):
        """
        Инициализация хранилища ключей
        
        Args:
            crypto_manager: Менеджер шифрования
            db_manager: Менеджер базы данных
        """
        self.crypto = crypto_manager
        self.db = db_manager
        self._session_key = None
        
        # Создаем таблицы если их нет
        self._create_tables()
        logger.info("✅ Хранилище ключей инициализировано")
    
    def _create_tables(self):
        """Создание необходимых таблиц"""
        # Таблицы будут созданы через SQLAlchemy models
        pass
    
    def store_wallet(self, private_key: str, address: str, 
                    network: str = 'opn_testnet', 
                    metadata: dict = None) -> Optional[int]:
        """
        Сохранение кошелька в защищенном хранилище
        
        Args:
            private_key: Приватный ключ
            address: Адрес кошелька
            network: Сеть
            metadata: Дополнительные метаданные
            
        Returns:
            ID сохраненного кошелька или None при ошибке
        """
        try:
            # Шифруем приватный ключ
            encrypted_key = self.crypto.encrypt_private_key(private_key)
            
            # Сохраняем в базу данных
            wallet_id = self.db.add_wallet(
                address=address,
                encrypted_private_key=encrypted_key,
                network=network,
                metadata=metadata or {}
            )
            
            logger.info(f"✅ Кошелек {address} сохранен с ID: {wallet_id}")
            return wallet_id
            
        except Exception as e:
            logger.error(f"❌ Ошибка сохранения кошелька: {e}")
            return None
    
    def retrieve_wallet(self, wallet_id: int, request_ip: str = '') -> Optional[str]:
        """
        Получение приватного ключа из хранилища
        
        Args:
            wallet_id: ID кошелька
            request_ip: IP адрес запроса (для логирования)
            
        Returns:
            Расшифрованный приватный ключ или None
        """
        try:
            # Получаем зашифрованный ключ из БД
            wallet_data = self.db.get_wallet(wallet_id)
            if not wallet_data:
                logger.error(f"Кошелек с ID {wallet_id} не найден")
                return None
            
            # Расшифровываем ключ
            private_key = self.crypto.decrypt_private_key(
                wallet_data['encrypted_private_key']
            )
            
            # Логируем доступ
            self.db.log_wallet_access(
                wallet_id=wallet_id,
                action='retrieve',
                ip_address=request_ip,
                details=f"Ключ получен из хранилища"
            )
            
            logger.info(f"✅ Ключ для кошелька {wallet_data['address']} получен")
            return private_key
            
        except Exception as e:
            logger.error(f"❌ Ошибка получения ключа: {e}")
            
            # Логируем неудачную попытку
            self.db.log_wallet_access(
                wallet_id=wallet_id,
                action='retrieve_failed',
                ip_address=request_ip,
                details=f"Ошибка: {str(e)[:100]}"
            )
            
            return None
    
    def list_wallets(self, network: str = None) -> list:
        """Список кошельков"""
        try:
            return self.db.list_wallets(network)
        except Exception as e:
            logger.error(f"❌ Ошибка получения списка кошельков: {e}")
            return []
    
    def verify_wallet_address(self, wallet_id: int) -> bool:
        """Проверка соответствия адреса приватному ключу"""
        try:
            private_key = self.retrieve_wallet(wallet_id, 'verification')
            if not private_key:
                return False
            
            from eth_account import Account
            account = Account.from_key(private_key)
            
            wallet_data = self.db.get_wallet(wallet_id)
            if not wallet_data:
                return False
            
            result = account.address.lower() == wallet_data['address'].lower()
            
            # Логируем проверку
            self.db.log_wallet_access(
                wallet_id=wallet_id,
                action='verify_address',
                ip_address='system',
                details=f"Проверка адреса: {'успешно' if result else 'неудачно'}"
            )
            
            return result
            
        except Exception as e:
            logger.error(f"❌ Ошибка проверки адреса: {e}")
            return False
    
    def delete_wallet(self, wallet_id: int, request_ip: str = '') -> bool:
        """
        Удаление кошелька
        
        Args:
            wallet_id: ID кошелька
            request_ip: IP адрес запроса
            
        Returns:
            Успешно ли удаление
        """
        try:
            # Логируем удаление
            wallet_data = self.db.get_wallet(wallet_id)
            if wallet_data:
                self.db.log_wallet_access(
                    wallet_id=wallet_id,
                    action='delete',
                    ip_address=request_ip,
                    details=f"Кошелек удален: {wallet_data['address']}"
                )
            
            result = self.db.delete_wallet(wallet_id)
            
            if result:
                logger.warning(f"⚠️ Кошелек ID {wallet_id} удален")
            else:
                logger.error(f"❌ Не удалось удалить кошелек ID {wallet_id}")
            
            return result
            
        except Exception as e:
            logger.error(f"❌ Ошибка удаления кошелька: {e}")
            return False