import base64
import binascii
import os
import secrets
from typing import Literal
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from pydantic import SecretStr

from ahoy.config import ConfigError

KEY_BYTES = 32
NONCE_BYTES = 12


class CryptoError(Exception):
    pass


def load_key(key: SecretStr | None) -> bytes:
    raw = key.get_secret_value().strip() if key is not None else ""
    if not raw:
        raise ConfigError("Missing required setting TOKEN_ENCRYPTION_KEY")
    try:
        decoded = base64.b64decode(raw + "=" * (-len(raw) % 4), altchars=b"-_", validate=True)
    except (binascii.Error, ValueError):
        raise ConfigError("TOKEN_ENCRYPTION_KEY is not valid base64url") from None
    if len(decoded) != KEY_BYTES:
        raise ConfigError(
            f"TOKEN_ENCRYPTION_KEY must decode to {KEY_BYTES} bytes (got {len(decoded)})"
        )
    return decoded


def generate_key() -> SecretStr:
    return SecretStr(base64.urlsafe_b64encode(secrets.token_bytes(KEY_BYTES)).decode())


TokenField = Literal["access", "refresh"]


def token_aad(user_id: UUID, field: TokenField) -> str:
    return f"{user_id}:{field}"


def encrypt(key: SecretStr, plaintext: str, aad: str) -> tuple[bytes, bytes]:
    nonce = os.urandom(NONCE_BYTES)
    ciphertext = AESGCM(load_key(key)).encrypt(nonce, plaintext.encode(), aad.encode())
    return ciphertext, nonce


def decrypt(key: SecretStr, ciphertext: bytes, nonce: bytes, aad: str) -> SecretStr:
    try:
        plain = AESGCM(load_key(key)).decrypt(nonce, ciphertext, aad.encode())
    except (InvalidTag, ValueError):
        raise CryptoError("token decryption failed") from None
    return SecretStr(plain.decode())


def derive_subkey(key: SecretStr, info: bytes) -> bytes:
    if not info:
        raise ValueError("derive_subkey needs a non-empty info label")
    hkdf = HKDF(algorithm=hashes.SHA256(), length=KEY_BYTES, salt=None, info=info)
    return hkdf.derive(load_key(key))
