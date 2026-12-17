# database_models.py
"""
Модели базы данных для хранения кошельков и транзакций
"""

import os
from datetime import datetime
from typing import Optional
from sqlalchemy import create_engine, Column, Integer, String, Text, DateTime, Boolean, ForeignKey, JSON
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker, scoped_session, relationship
from sqlalchemy.sql import func
from loguru import logger

from config import DB_CONFIG, PATHS

# Создаем директорию для данных
os.makedirs(PATHS["data_dir"], exist_ok=True)
os.makedirs(PATHS["backup_dir"], exist_ok=True)
os.makedirs(PATHS["logs_dir"], exist_ok=True)

Base = declarative_base()

class EncryptedWallet(Base):
    """Зашифрованный кошелек"""
    __tablename__ = 'encrypted_wallets'
    
    id = Column(Integer, primary_key=True)
    address = Column(String(42), nullable=False, index=True)  # Ethereum адрес
    encrypted_private_key = Column(Text, nullable=False)  # Зашифрованный приватный ключ
    network = Column(String(50), nullable=False, default='opn_testnet')
    wallet_metadata = Column(JSON, default={})  # Дополнительные данные
    creation_date = Column(DateTime, default=datetime.utcnow)
    last_access = Column(DateTime, nullable=True)
    is_active = Column(Boolean, default=True)
    
    # Связи
    logs = relationship("WalletLog", back_populates="wallet", cascade="all, delete-orphan")
    transactions = relationship("TransactionLog", back_populates="wallet", cascade="all, delete-orphan")


class WalletLog(Base):
    """Логи доступа к кошелькам"""
    __tablename__ = 'wallet_logs'
    
    id = Column(Integer, primary_key=True)
    wallet_id = Column(Integer, ForeignKey('encrypted_wallets.id', ondelete='CASCADE'))
    action = Column(String(50), nullable=False)  # create, retrieve, delete, verify, etc.
    status = Column(String(20), nullable=False)  # success, failed, warning
    ip_address = Column(String(45))  # IPv4/IPv6
    user_agent = Column(String(255))
    details = Column(Text)
    timestamp = Column(DateTime, default=datetime.utcnow, index=True)
    
    # Связи
    wallet = relationship("EncryptedWallet", back_populates="logs")


class TransactionLog(Base):
    """Логи транзакций"""
    __tablename__ = 'transaction_logs'
    
    id = Column(Integer, primary_key=True)
    wallet_id = Column(Integer, ForeignKey('encrypted_wallets.id', ondelete='CASCADE'))
    tx_hash = Column(String(66), nullable=False, index=True)  # Ethereum tx hash
    from_address = Column(String(42), nullable=False)
    to_address = Column(String(42), nullable=False)
    value = Column(String(50))  # Сумма в wei
    gas_used = Column(Integer)
    gas_price = Column(String(50))  # Цена газа в wei
    network = Column(String(50), nullable=False)
    status = Column(String(20), nullable=False)  # pending, success, failed, timeout
    explorer_url = Column(String(500))
    timestamp = Column(DateTime, default=datetime.utcnow, index=True)
    
    # Связи
    wallet = relationship("EncryptedWallet", back_populates="transactions")


class FailedAttempt(Base):
    """Неудачные попытки доступа"""
    __tablename__ = 'failed_attempts'
    
    id = Column(Integer, primary_key=True)
    ip_address = Column(String(45), nullable=False, index=True)
    action = Column(String(50), nullable=False)
    details = Column(Text)
    timestamp = Column(DateTime, default=datetime.utcnow, index=True)
    is_blocked = Column(Boolean, default=False)


class DatabaseManager:
    """Менеджер базы данных"""
    
    def __init__(self, database_url: str = None):
        self.database_url = database_url or DB_CONFIG['database_url']
        
        # Создаем engine
        self.engine = create_engine(
            self.database_url,
            echo=DB_CONFIG['echo'],
            pool_pre_ping=DB_CONFIG['pool_pre_ping'],
            pool_recycle=DB_CONFIG['pool_recycle']
        )
        
        # Создаем сессию
        self.Session = scoped_session(
            sessionmaker(bind=self.engine, expire_on_commit=False)
        )
        
        # Создаем таблицы
        self._create_tables()
        
        logger.info(f"✅ База данных подключена: {self.database_url}")
    
    def _create_tables(self):
        """Создание таблиц"""
        Base.metadata.create_all(self.engine)
    
    def get_session(self):
        """Получение сессии"""
        return self.Session()
    
    def add_wallet(self, address: str, encrypted_private_key: str, 
                  network: str = 'opn_testnet', metadata: dict = None) -> Optional[int]:
        """Добавление кошелька в БД"""
        session = self.get_session()
        try:
            wallet = EncryptedWallet(
                address=address,
                encrypted_private_key=encrypted_private_key,
                network=network,
                wallet_metadata=metadata or {}
            )
            session.add(wallet)
            session.commit()
            
            # Логируем создание
            self.add_wallet_log(
                wallet_id=wallet.id,
                action='create',
                status='success',
                details=f'Кошелек создан для сети {network}'
            )
            
            return wallet.id
        except Exception as e:
            session.rollback()
            logger.error(f"❌ Ошибка добавления кошелька в БД: {e}")
            return None
        finally:
            session.close()
    
    def get_wallet(self, wallet_id: int) -> Optional[dict]:
        """Получение данных кошелька"""
        session = self.get_session()
        try:
            wallet = session.query(EncryptedWallet).get(wallet_id)
            if wallet:
                return {
                    'id': wallet.id,
                    'address': wallet.address,
                    'encrypted_private_key': wallet.encrypted_private_key,
                    'network': wallet.network,
                    'wallet_metadata': wallet.wallet_metadata,
                    'creation_date': wallet.creation_date,
                    'last_access': wallet.last_access,
                    'is_active': wallet.is_active
                }
            return None
        except Exception as e:
            logger.error(f"❌ Ошибка получения кошелька: {e}")
            return None
        finally:
            session.close()
    
    def list_wallets(self, network: str = None) -> list:
        """Список кошельков"""
        session = self.get_session()
        try:
            query = session.query(EncryptedWallet)
            if network:
                query = query.filter_by(network=network)
            
            wallets = query.all()
            result = []
            
            for wallet in wallets:
                result.append({
                    'id': wallet.id,
                    'address': wallet.address,
                    'network': wallet.network,
                    'wallet_metadata': wallet.wallet_metadata,
                    'creation_date': wallet.creation_date,
                    'last_access': wallet.last_access,
                    'is_active': wallet.is_active
                })
            
            return result
        except Exception as e:
            logger.error(f"❌ Ошибка получения списка кошельков: {e}")
            return []
        finally:
            session.close()
    
    def add_wallet_log(self, wallet_id: int, action: str, status: str, 
                      details: str = '', ip: str = '', user_agent: str = ''):
        """Добавление лога кошелька"""
        session = self.get_session()
        try:
            log = WalletLog(
                wallet_id=wallet_id,
                action=action,
                status=status,
                ip_address=ip,
                user_agent=user_agent,
                details=details
            )
            session.add(log)
            
            # Обновляем время последнего доступа
            wallet = session.query(EncryptedWallet).get(wallet_id)
            if wallet:
                wallet.last_access = datetime.utcnow()
            
            session.commit()
        except Exception as e:
            session.rollback()
            logger.error(f"❌ Ошибка добавления лога: {e}")
        finally:
            session.close()
    
    def log_wallet_access(self, wallet_id: int, action: str, ip_address: str = '', details: str = ''):
        """Логирование доступа к кошельку"""
        self.add_wallet_log(wallet_id, action, 'success', details, ip_address)
    
    def delete_wallet(self, wallet_id: int) -> bool:
        """Удаление кошелька"""
        session = self.get_session()
        try:
            wallet = session.query(EncryptedWallet).get(wallet_id)
            if wallet:
                session.delete(wallet)
                session.commit()
                return True
            return False
        except Exception as e:
            session.rollback()
            logger.error(f"❌ Ошибка удаления кошелька: {e}")
            return False
        finally:
            session.close()
    
    def add_transaction(self, wallet_id: int, tx_hash: str, from_address: str, 
                       to_address: str, value: str, gas_used: int, gas_price: str,
                       network: str, status: str, explorer_url: str = ''):
        """Добавление транзакции в лог"""
        session = self.get_session()
        try:
            tx = TransactionLog(
                wallet_id=wallet_id,
                tx_hash=tx_hash,
                from_address=from_address,
                to_address=to_address,
                value=value,
                gas_used=gas_used,
                gas_price=gas_price,
                network=network,
                status=status,
                explorer_url=explorer_url
            )
            session.add(tx)
            session.commit()
        except Exception as e:
            session.rollback()
            logger.error(f"❌ Ошибка добавления транзакции: {e}")
        finally:
            session.close()


# Глобальный менеджер БД
db_manager = DatabaseManager()