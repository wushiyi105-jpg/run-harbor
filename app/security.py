"""Local secret storage.

The API key is encrypted at rest with a key that lives beside the database and
is created with owner-only permissions.  The plaintext key is never returned by
the HTTP layer or written into exports.
"""

from __future__ import annotations

import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken


class KeyVault:
    def __init__(self, data_dir):
        self.path = Path(data_dir) / ".secret.key"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.write_bytes(Fernet.generate_key())
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
        self._fernet = Fernet(self.path.read_bytes())

    def encrypt(self, value: str) -> str:
        return "enc:" + self._fernet.encrypt(value.encode("utf-8")).decode("ascii")

    def decrypt(self, value: str) -> str:
        if not value or not value.startswith("enc:"):
            return ""
        try:
            return self._fernet.decrypt(value[4:].encode("ascii")).decode("utf-8")
        except (InvalidToken, ValueError):
            return ""

    @staticmethod
    def mask(value: str) -> str:
        if not value:
            return "未配置"
        if len(value) <= 8:
            return "••••"
        return value[:3] + "••••" + value[-4:]
