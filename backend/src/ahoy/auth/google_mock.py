"""In-process Google OIDC fixture for development and tests."""

from __future__ import annotations

import os
import secrets
import time
from dataclasses import dataclass
from hmac import compare_digest
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from ahoy.auth.github_oauth import code_challenge


@dataclass(frozen=True)
class MockGoogleUser:
    sub: str
    email: str


USERS: dict[str, MockGoogleUser] = {
    "carol": MockGoogleUser("g-carol", "carol@example.test"),
    "dave": MockGoogleUser("g-dave", "dave@example.test"),
    "erin": MockGoogleUser("g-erin", "erin@example.test"),
}


class MockGoogle:
    """RSA-signed Google-shaped assertions with single-use, challenge-bound codes."""

    def __init__(self, *, ahoy_env: str, client_id: str) -> None:
        env_var = os.environ.get("AHOY_ENV")
        if ahoy_env not in {"dev", "test"} or (
            env_var is not None and env_var not in {"dev", "test"}
        ):
            raise RuntimeError("mock Google is only allowed when AHOY_ENV is dev or test")
        self.users = USERS
        self.client_id = client_id
        self._key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self._kid = secrets.token_urlsafe(12)
        self._codes: dict[str, tuple[str, str, str]] = {}

    def issue_code(self, user: str, challenge: str, nonce: str) -> str:
        if user not in self.users:
            raise ValueError("unknown mock user")
        code = secrets.token_urlsafe(32)
        self._codes[code] = (user, challenge, nonce)
        return code

    async def exchange_code(self, code: str, verifier: str, redirect_uri: str) -> dict[str, Any]:
        del redirect_uri
        issued = self._codes.pop(code, None)
        if issued is None:
            raise ValueError("invalid mock code")
        user, challenge, nonce = issued
        if not compare_digest(code_challenge(verifier), challenge):
            raise ValueError("invalid mock verifier")
        now = int(time.time())
        fixture = self.users[user]
        token = jwt.encode(
            {
                "iss": "https://accounts.google.com",
                "aud": self.client_id,
                "azp": self.client_id,
                "sub": fixture.sub,
                "email": fixture.email,
                "email_verified": True,
                "iat": now,
                "exp": now + 600,
                "nonce": nonce,
            },
            self._key,
            algorithm="RS256",
            headers={"kid": self._kid},
        )
        return {
            "id_token": token,
            "access_token": "ya29.mock-google-access",
            "token_type": "Bearer",
        }

    async def jwks(self) -> tuple[list[dict[str, Any]], str]:
        jwk = jwt.algorithms.RSAAlgorithm.to_jwk(self._key.public_key(), as_dict=True)
        return [{**jwk, "kid": self._kid, "use": "sig", "alg": "RS256"}], "max-age=3600"

    async def signing_key(self, kid: str, *, force: bool = False) -> Any | None:
        del force
        if kid != self._kid:
            return None
        jwk = (await self.jwks())[0][0]
        return jwt.PyJWK.from_dict(jwk, algorithm="RS256").key
