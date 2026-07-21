import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from .settings import Settings


class SecretBox:
    def __init__(self, settings: Settings):
        key = self._load_or_create_key(settings)
        self._fernet = Fernet(key)

    @staticmethod
    def _load_or_create_key(settings: Settings) -> bytes:
        if settings.master_key:
            return settings.master_key.encode()

        key_path = Path(settings.secret_dir) / "master.key"
        if key_path.exists():
            return key_path.read_bytes().strip()

        key = Fernet.generate_key()
        key_path.write_bytes(key)
        os.chmod(key_path, 0o600)
        return key

    def encrypt(self, value: str) -> str:
        if not value:
            return ""
        return self._fernet.encrypt(value.encode()).decode()

    def decrypt(self, value: str) -> str:
        if not value:
            return ""
        try:
            return self._fernet.decrypt(value.encode()).decode()
        except InvalidToken as exc:
            raise ValueError("API key 无法解密；请重新保存该模型配置") from exc


def mask_secret(value: str) -> str:
    if not value:
        return "未配置"
    if len(value) <= 8:
        return "••••••••"
    return f"{value[:3]}••••{value[-4:]}"

