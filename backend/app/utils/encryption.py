"""Keep a secret that belongs to a user unreadable in the database and in Redis."""

import base64
from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.config import get_settings


@lru_cache(maxsize=4)
def _fernet(secret_key: str) -> Fernet:
    # A key of its own, so that what signs the login tokens is never used to encrypt.
    key = HKDF(algorithm=SHA256(), length=32, salt=None, info=b"wardrowbe user secrets")
    return Fernet(base64.urlsafe_b64encode(key.derive(secret_key.encode())))


def encrypt(value: str) -> str:
    return _fernet(get_settings().secret_key).encrypt(value.encode()).decode("ascii")


def decrypt(token: str) -> str | None:
    """The value, or None when it was encrypted under another SECRET_KEY."""
    try:
        return _fernet(get_settings().secret_key).decrypt(token).decode()
    except InvalidToken:
        return None
