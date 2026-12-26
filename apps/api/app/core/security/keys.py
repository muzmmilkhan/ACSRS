"""The API's JWT signing keys and the JWKS it publishes.

RS256 keeps one algorithm across AWS KMS, Azure Key Vault and GCP KMS. Here the private key is a
PEM from settings (local, test, and until KMS signing lands); verification uses the public keys
of the current and the previous key, so tokens survive a rotation.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.core.config import Settings

ALGORITHM = "RS256"
MIN_RSA_BITS = 2048


class KeyConfigError(RuntimeError):
    """The signing key settings are missing or invalid."""


@dataclass(frozen=True)
class KeySet:
    signing_kid: str
    signing_key: rsa.RSAPrivateKey
    verify_keys: dict[str, rsa.RSAPublicKey] = field(default_factory=dict)

    def jwks(self) -> dict[str, Any]:
        keys = []
        for kid, public in self.verify_keys.items():
            jwk: dict[str, Any] = jwt.algorithms.RSAAlgorithm.to_jwk(public, as_dict=True)
            jwk.update(kid=kid, use="sig", alg=ALGORITHM)
            keys.append(jwk)
        return {"keys": keys}


def _public_from_pem(pem: str) -> rsa.RSAPublicKey:
    key = serialization.load_pem_public_key(pem.encode())
    if not isinstance(key, rsa.RSAPublicKey):
        raise KeyConfigError("JWT_PREVIOUS_PUBLIC_KEY must be an RSA public key")
    return key


def load_keyset(settings: Settings) -> KeySet:
    if settings.jwt_signing_key is None or not settings.jwt_signing_key_id:
        raise KeyConfigError("JWT_SIGNING_KEY and JWT_SIGNING_KEY_ID must be set")
    private = serialization.load_pem_private_key(
        settings.jwt_signing_key.get_secret_value().encode(), password=None
    )
    if not isinstance(private, rsa.RSAPrivateKey) or private.key_size < MIN_RSA_BITS:
        raise KeyConfigError(f"JWT_SIGNING_KEY must be an RSA key of at least {MIN_RSA_BITS} bits")
    verify = {settings.jwt_signing_key_id: private.public_key()}
    if settings.jwt_previous_public_key and settings.jwt_previous_key_id:
        verify[settings.jwt_previous_key_id] = _public_from_pem(settings.jwt_previous_public_key)
    return KeySet(settings.jwt_signing_key_id, private, verify)


def generate_test_keyset(kid: str = "test") -> KeySet:
    """An in-memory key, for tests only."""
    private = rsa.generate_private_key(public_exponent=65537, key_size=MIN_RSA_BITS)
    return KeySet(kid, private, {kid: private.public_key()})
