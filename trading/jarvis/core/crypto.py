"""Symmetric encryption for secrets kept in the database (TOTP seeds, generated VAPID private key)."""
from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken


class SecretBox:
    def __init__(self, key: bytes):
        self._f = Fernet(key)

    def encrypt(self, plaintext: str) -> str:
        return self._f.encrypt(plaintext.encode()).decode()

    def decrypt(self, token: str) -> str:
        try:
            return self._f.decrypt(token.encode()).decode()
        except InvalidToken as e:  # wrong JARVIS_SECRET_KEY or tampered value
            raise ValueError("cannot decrypt stored secret (was JARVIS_SECRET_KEY changed?)") from e
