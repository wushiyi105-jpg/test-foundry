from __future__ import annotations

import contextlib
import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken


class KeyVault:
    def __init__(self, data_dir: Path) -> None:
        data_dir.mkdir(parents=True, exist_ok=True)
        key_path = data_dir / "secret.key"
        if key_path.exists():
            self.key = key_path.read_bytes().strip()
        else:
            self.key = Fernet.generate_key()
            key_path.write_bytes(self.key + b"\n")
            with contextlib.suppress(OSError):
                os.chmod(key_path, 0o600)
        self.fernet = Fernet(self.key)

    def encrypt(self, plaintext: str) -> str:
        return self.fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")

    def decrypt(self, ciphertext: str) -> str:
        try:
            return self.fernet.decrypt(ciphertext.encode("ascii")).decode("utf-8")
        except (InvalidToken, ValueError) as exc:
            raise ValueError("保存的 API Key 无法解密，请重新保存配置") from exc

    def mask(self, ciphertext: str) -> str:
        plaintext = self.decrypt(ciphertext)
        if len(plaintext) <= 8:
            return "••••"
        return f"{plaintext[:3]}••••{plaintext[-3:]}"
