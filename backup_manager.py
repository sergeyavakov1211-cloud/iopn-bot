"""
Менеджер резервного копирования базы данных
"""
import os
import shutil
import hashlib
import gzip
import json
from datetime import datetime, timedelta
from cryptography.fernet import Fernet
import asyncio
from loguru import logger


class BackupManager:
    """Управление резервными копиями БД"""
    
    def __init__(self, db_path: str, backup_dir: str, encryption_key: str = None):
        self.db_path = db_path
        self.backup_dir = backup_dir
        self.encryption_key = encryption_key
        
        # Создаем директорию для бэкапов
        os.makedirs(backup_dir, exist_ok=True)
        
        if encryption_key:
            self.cipher = Fernet(encryption_key.encode())
    
    async def create_backup(self, description: str = "") -> str:
        """Создание зашифрованной резервной копии"""
        try:
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            backup_name = f"wallet_backup_{timestamp}.db"
            backup_path = os.path.join(self.backup_dir, backup_name)
            
            # Копируем базу данных
            shutil.copy2(self.db_path, backup_path)
            
            # Если включено шифрование
            if self.encryption_key:
                with open(backup_path, 'rb') as f:
                    data = f.read()
                
                encrypted_data = self.cipher.encrypt(data)
                
                with open(backup_path + '.enc', 'wb') as f:
                    f.write(encrypted_data)
                
                os.remove(backup_path)
                backup_path += '.enc'
            
            # Создаем метаданные бэкапа
            metadata = {
                'filename': os.path.basename(backup_path),
                'timestamp': timestamp,
                'size': os.path.getsize(backup_path),
                'description': description,
                'checksum': self._calculate_checksum(backup_path),
                'encrypted': bool(self.encryption_key)
            }
            
            # Сохраняем метаданные
            metadata_path = backup_path + '.meta'
            with open(metadata_path, 'w') as f:
                json.dump(metadata, f, indent=2)
            
            logger.success(f"✅ Резервная копия создана: {backup_path}")
            return backup_path
            
        except Exception as e:
            logger.error(f"❌ Ошибка создания бэкапа: {e}")
            return ""
    
    def _calculate_checksum(self, filepath: str) -> str:
        """Расчет контрольной суммы файла"""
        sha256_hash = hashlib.sha256()
        with open(filepath, "rb") as f:
            for byte_block in iter(lambda: f.read(4096), b""):
                sha256_hash.update(byte_block)
        return sha256_hash.hexdigest()
    
    async def restore_backup(self, backup_path: str) -> bool:
        """Восстановление из резервной копии"""
        try:
            # Проверяем метаданные
            metadata_path = backup_path + '.meta'
            if not os.path.exists(metadata_path):
                logger.error(f"Метаданные не найдены для {backup_path}")
                return False
            
            with open(metadata_path, 'r') as f:
                metadata = json.load(f)
            
            # Проверяем контрольную сумму
            current_checksum = self._calculate_checksum(backup_path)
            if current_checksum != metadata['checksum']:
                logger.error("Контрольная сумма не совпадает!")
                return False
            
            # Если файл зашифрован
            if metadata.get('encrypted') and self.encryption_key:
                with open(backup_path, 'rb') as f:
                    encrypted_data = f.read()
                
                decrypted_data = self.cipher.decrypt(encrypted_data)
                
                temp_path = backup_path + '.decrypted'
                with open(temp_path, 'wb') as f:
                    f.write(decrypted_data)
                
                shutil.copy2(temp_path, self.db_path)
                os.remove(temp_path)
            else:
                shutil.copy2(backup_path, self.db_path)
            
            logger.success(f"✅ База данных восстановлена из {backup_path}")
            return True
            
        except Exception as e:
            logger.error(f"❌ Ошибка восстановления: {e}")
            return False
    
    async def cleanup_old_backups(self, days_to_keep: int = 7):
        """Удаление старых резервных копий"""
        try:
            cutoff_date = datetime.now() - timedelta(days=days_to_keep)
            
            for filename in os.listdir(self.backup_dir):
                filepath = os.path.join(self.backup_dir, filename)
                
                # Удаляем только файлы бэкапов
                if filename.startswith('wallet_backup_'):
                    file_time = datetime.fromtimestamp(os.path.getctime(filepath))
                    
                    if file_time < cutoff_date:
                        os.remove(filepath)
                        
                        # Удаляем метаданные если есть
                        meta_path = filepath + '.meta'
                        if os.path.exists(meta_path):
                            os.remove(meta_path)
                        
                        logger.info(f"🗑️ Удален старый бэкап: {filename}")
            
            logger.success(f"✅ Очистка старых бэкапов завершена")
            
        except Exception as e:
            logger.error(f"❌ Ошибка очистки бэкапов: {e}")