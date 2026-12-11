"""Google OIDC token verification and provider-bound pre-auth behavior."""

import base64
import json
import time
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
import respx
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ahoy.app import create_app
from ahoy.auth import crypto, github_oauth, google_oidc
from ahoy.auth.sessions import AuthState, preauth_cookie_name
from ahoy.config import Settings
from ahoy.github.mock import MockGitHub
from conftest import SameSession


def _auth() -> AuthState:
    settings = Settings(
        _env_file=None,
        ahoy_env="test",
        app_origin="http://127.0.0.1:5173",
        token_encryption_key=crypto.generate_key(),
    )
    return AuthState(settings, crypto.generate_key(), MockGitHub(ahoy_env="test"), "mock")


def _payload(value: str) -> dict[str, Any]:
    encoded = value.split(".")[0]
    return json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))


def _app(*, google_name: str = "mock") -> FastAPI:
    settings = Settings(
        _env_file=None,
        ahoy_env="test",
        app_origin="http://127.0.0.1:5173",
        token_encryption_key=crypto.generate_key(),
        google_client_id="google-client-id",
        google_client_secret=SecretStr("google-client-secret"),
    )
    return create_app(settings, "mock", "mock", google_name)  # type: ignore[arg-type]


def test_preauth_cookie_is_versioned_and_bound_to_provider() -> None:
    auth = _auth()
    value = github_oauth.encode_preauth(
        auth, "state", "verifier", int(time.time()) + 60, provider="google", nonce="n"
    )
    assert _payload(value) == {
        "v": 1,
        "provider": "google",
        "state": "state",
        "verifier": "verifier",
        "intent": "login",
        "exp": _payload(value)["exp"],
        "nonce": "n",
    }
    assert github_oauth.decode_preauth(auth, value, "google")["nonce"] == "n"
    assert github_oauth.decode_preauth(auth, value, "github") is None
    assert github_oauth.decode_preauth(auth, "a.b", "google") is None
    old_payload = github_oauth._b64(
        json.dumps(
            {"state": "state", "verifier": "verifier", "exp": int(time.time()) + 60},
            separators=(",", ":"),
        ).encode()
    )
    old_cookie = f"{old_payload}.{github_oauth._b64(github_oauth._mac(auth, old_payload))}"
    assert github_oauth.decode_preauth(auth, old_cookie, "google") is None


def test_preauth_login_defaults_and_link_intent_are_validated() -> None:
    auth = _auth()
    expires = int(time.time()) + 60
    login = github_oauth.encode_preauth(auth, "s", "v", expires)
    link = github_oauth.encode_preauth(
        auth, "s", "v", expires, intent="link", link_user_id="user-id"
    )
    assert github_oauth.decode_preauth(auth, login, "github")["intent"] == "login"
    assert github_oauth.decode_preauth(auth, link, "github")["link_user_id"] == "user-id"
    google_without_nonce = github_oauth.encode_preauth(auth, "s", "v", expires, provider="google")
    empty_link = github_oauth.encode_preauth(
        auth, "s", "v", expires, intent="link", link_user_id=""
    )
    assert github_oauth.decode_preauth(auth, google_without_nonce, "google") is None
    assert github_oauth.decode_preauth(auth, empty_link, "github") is None


async def test_google_login_uses_pkce_nonce_and_select_account() -> None:
    app = _app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        response = await client.get("/auth/google/login")
    params = parse_qs(urlsplit(response.headers["location"]).query)
    assert urlsplit(response.headers["location"]).scheme == "https"
    assert params["scope"] == ["openid email"]
    assert params["prompt"] == ["select_account"]
    assert params["code_challenge_method"] == ["S256"]
    cookie = _payload(response.headers["set-cookie"].split(";", 1)[0].split("=", 1)[1])
    assert params["state"] == [cookie["state"]]
    assert params["nonce"] == [cookie["nonce"]]
    assert cookie["provider"] == "google" and cookie["v"] == 1
    assert cookie["verifier"] not in response.headers["location"]


async def test_providers_is_public_and_reports_google_configuration() -> None:
    app = _app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        response = await client.get("/auth/providers")
    assert response.status_code == 200
    assert response.json() == {"github": True, "google": True}
    assert response.headers["cache-control"] == "max-age=300"

    settings = Settings(
        _env_file=None,
        ahoy_env="test",
        app_origin="http://127.0.0.1:5173",
        token_encryption_key=crypto.generate_key(),
    )
    disabled = create_app(settings, "mock", "mock", "real")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=disabled), base_url="http://testserver"
    ) as client:
        assert (await client.get("/auth/google/login")).status_code == 404
        assert (await client.get("/auth/providers")).json() == {"github": True, "google": False}


async def test_google_callback_rejects_cross_provider_cookie_and_other_tab() -> None:
    app = _app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        first = await client.get("/auth/google/login")
        first_state = parse_qs(urlsplit(first.headers["location"]).query)["state"][0]
        await client.get("/auth/google/login")
        replaced = await client.get(
            "/auth/google/callback", params={"code": "code", "state": first_state}
        )
        assert replaced.status_code == 400
        github = await client.get("/auth/github/login")
        github_state = parse_qs(urlsplit(github.headers["location"]).query)["state"][0]
        google_cross = await client.get(
            "/auth/google/callback", params={"code": "code", "state": github_state}
        )
        assert google_cross.status_code == 400
        google = await client.get("/auth/google/login")
        google_state = parse_qs(urlsplit(google.headers["location"]).query)["state"][0]
        github_cross = await client.get(
            "/auth/github/callback", params={"code": "code", "state": google_state}
        )
        assert github_cross.status_code == 400


@pytest.mark.db
async def test_mock_google_signin_binds_pkce_nonce_and_rejects_replay(db: AsyncSession) -> None:
    app = _app()
    app.state.auth.sessionmaker = SameSession(db).maker()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        start = await client.get("/auth/google/login")
        params = parse_qs(urlsplit(start.headers["location"]).query)
        code = app.state.google_oidc.issue_code(
            "carol", params["code_challenge"][0], params["nonce"][0]
        )
        cookie_name = preauth_cookie_name(app.state.auth.settings)
        preauth_cookie = (
            next(
                value
                for value in start.headers.get_list("set-cookie")
                if value.startswith(f"{cookie_name}=")
            )
            .split(";", 1)[0]
            .split("=", 1)[1]
        )
        callback = await client.get(
            "/auth/google/callback", params={"code": code, "state": params["state"][0]}
        )
        assert callback.status_code == 303
        me = await client.get("/api/me")
        assert me.status_code == 200 and me.json()["google"] is True
        client.cookies.set(cookie_name, preauth_cookie)
        replay = await client.get(
            "/auth/google/callback", params={"code": code, "state": params["state"][0]}
        )
        assert replay.status_code == 400
    assert int((await db.execute(text("SELECT count(*) FROM users"))).scalar_one()) == 1
    assert int((await db.execute(text("SELECT count(*) FROM github_tokens"))).scalar_one()) == 0
    await db.commit()


@pytest.mark.db
async def test_mock_google_rejects_wrong_verifier_and_nonce(db: AsyncSession) -> None:
    app = _app()
    app.state.auth.sessionmaker = SameSession(db).maker()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        start = await client.get("/auth/google/login")
        params = parse_qs(urlsplit(start.headers["location"]).query)
        wrong_verifier_code = app.state.google_oidc.issue_code(
            "carol", "a-different-s256-challenge", params["nonce"][0]
        )
        wrong_verifier = await client.get(
            "/auth/google/callback",
            params={"code": wrong_verifier_code, "state": params["state"][0]},
        )
        assert wrong_verifier.status_code == 400

        start = await client.get("/auth/google/login")
        params = parse_qs(urlsplit(start.headers["location"]).query)
        wrong_nonce_code = app.state.google_oidc.issue_code(
            "carol", params["code_challenge"][0], "wrong-nonce"
        )
        wrong_nonce = await client.get(
            "/auth/google/callback",
            params={"code": wrong_nonce_code, "state": params["state"][0]},
        )
        assert wrong_nonce.status_code == 400
    assert int((await db.execute(text("SELECT count(*) FROM users"))).scalar_one()) == 0
    assert int((await db.execute(text("SELECT count(*) FROM auth_sessions"))).scalar_one()) == 0
    await db.commit()


@pytest.mark.db
async def test_http_google_callback_creates_google_only_session(db: AsyncSession) -> None:
    settings = Settings(
        _env_file=None,
        ahoy_env="test",
        app_origin="http://127.0.0.1:5173",
        token_encryption_key=crypto.generate_key(),
        google_client_id="google-client-id",
        google_client_secret=SecretStr("google-client-secret-32-bytes-long"),
    )
    app = create_app(settings, "mock", "mock", "real")
    app.state.auth.sessionmaker = SameSession(db).maker()
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private_key.public_key()))
    jwk.update(kid="google-key", use="sig", alg="RS256")
    token_endpoint = "https://oauth2.googleapis.com/token"
    jwks_endpoint = "https://www.googleapis.com/oauth2/v3/certs"
    with respx.mock() as mocked:
        token_route = mocked.post(token_endpoint)
        mocked.get(jwks_endpoint).mock(
            return_value=httpx.Response(
                200, json={"keys": [jwk]}, headers={"cache-control": "max-age=60"}
            )
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            start = await client.get("/auth/google/login")
            params = parse_qs(urlsplit(start.headers["location"]).query)
            preauth_value = start.headers["set-cookie"].split(";", 1)[0].split("=", 1)[1]
            preauth = _payload(preauth_value)
            claims = {
                "iss": "accounts.google.com",
                "aud": "google-client-id",
                "sub": "google-sub",
                "email": "user@example.test",
                "email_verified": True,
                "iat": int(time.time()),
                "exp": int(time.time()) + 300,
                "nonce": params["nonce"][0],
            }
            token = jwt.encode(
                claims, private_key, algorithm="RS256", headers={"kid": "google-key"}
            )
            token_route.mock(
                return_value=httpx.Response(
                    200,
                    json={"id_token": token, "access_token": "ya29.discard-me"},
                )
            )
            callback = await client.get(
                "/auth/google/callback",
                params={"code": "one-time-code", "state": params["state"][0]},
            )
            assert callback.status_code == 303
            assert callback.headers["location"] == "/"
            assert parse_qs(token_route.calls[0].request.content) == {
                b"code": [b"one-time-code"],
                b"client_id": [b"google-client-id"],
                b"client_secret": [b"google-client-secret-32-bytes-long"],
                b"redirect_uri": [b"http://127.0.0.1:5173/auth/google/callback"],
                b"grant_type": [b"authorization_code"],
                b"code_verifier": [preauth["verifier"].encode()],
            }
            assert (await client.get("/api/me")).status_code == 200
    assert int((await db.execute(text("SELECT count(*) FROM users"))).scalar_one()) == 1
    assert int((await db.execute(text("SELECT count(*) FROM github_tokens"))).scalar_one()) == 0
    assert int((await db.execute(text("SELECT count(*) FROM auth_sessions"))).scalar_one()) == 1
    await db.commit()


def test_google_claim_checks_pin_rs256_and_required_claims() -> None:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = int(time.time())
    claims = {
        "iss": "https://accounts.google.com",
        "aud": "client-id",
        "sub": "google-sub",
        "email": "user@example.test",
        "email_verified": True,
        "iat": now,
        "exp": now + 300,
        "nonce": "expected",
    }
    token = jwt.encode(claims, private_key, algorithm="RS256", headers={"kid": "test"})
    public_key = private_key.public_key()
    verified = google_oidc._claims(token, public_key, "client-id")
    assert verified["sub"] == "google-sub"
    with pytest.raises(jwt.PyJWTError):
        google_oidc._claims(token, public_key, "another-client")
    with pytest.raises(ValueError):
        google_oidc._claims(
            jwt.encode(claims | {"email": ""}, private_key, algorithm="RS256"),
            public_key,
            "client-id",
        )


def test_google_nonce_compare_rejects_non_ascii_surrogate() -> None:
    assert google_oidc._nonce_matches("good", "good")
    assert not google_oidc._nonce_matches("bad", "good")
    assert not google_oidc._nonce_matches("\ud800", "good")


async def test_jwks_cache_caps_max_age_and_refetches_unknown_kid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = google_oidc.GoogleOIDCClient("client-id", SecretStr("secret"))
    calls = 0
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private_key.public_key()))
    jwk.update(kid="known", use="sig", alg="RS256")

    async def jwks() -> tuple[list[dict[str, Any]], str]:
        nonlocal calls
        calls += 1
        return [jwk], "max-age=9999999"

    monkeypatch.setattr(client, "jwks", jwks)

    await client.signing_key("known")
    assert client._expires_at - time.monotonic() <= 24 * 60 * 60
    assert await client.signing_key("unknown") is None
    assert calls == 2


@pytest.mark.db
@pytest.mark.parametrize(
    "change",
    [
        "audience",
        "issuer",
        "authorized_party",
        "expired",
        "future_iat",
        "bad_signature",
        "none_algorithm",
        "hs256",
        "nonce",
        "unverified_email",
        "missing_sub",
        "empty_sub",
        "missing_email",
        "empty_email",
        "unknown_kid",
    ],
)
async def test_callback_rejects_invalid_id_tokens(db: AsyncSession, change: str) -> None:
    settings = Settings(
        _env_file=None,
        ahoy_env="test",
        app_origin="http://127.0.0.1:5173",
        token_encryption_key=crypto.generate_key(),
        google_client_id="google-client-id",
        google_client_secret=SecretStr("google-client-secret-32-bytes-long"),
    )
    app = create_app(settings, "mock", "mock", "real")
    app.state.auth.sessionmaker = SameSession(db).maker()
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    wrong_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = int(time.time())
    claims: dict[str, Any] = {
        "iss": "https://accounts.google.com",
        "aud": "google-client-id",
        "sub": "google-sub",
        "email": "user@example.test",
        "email_verified": True,
        "iat": now,
        "exp": now + 300,
        "nonce": "placeholder",
    }
    headers: dict[str, Any] = {"kid": "google-key"}
    algorithm = "RS256"
    signing_key: Any = private_key
    if change == "audience":
        claims["aud"] = "wrong-client"
    elif change == "issuer":
        claims["iss"] = "https://attacker.test"
    elif change == "authorized_party":
        claims["azp"] = "wrong-client"
    elif change == "expired":
        claims["exp"] = now - 120
    elif change == "future_iat":
        claims["iat"] = now + 120
    elif change == "bad_signature":
        signing_key = wrong_key
    elif change == "none_algorithm":
        algorithm, signing_key = "none", None
    elif change == "hs256":
        algorithm, signing_key = "HS256", "google-client-secret-32-bytes-long"
    elif change == "nonce":
        claims["nonce"] = "wrong-nonce"
    elif change == "unverified_email":
        claims["email_verified"] = False
    elif change == "missing_sub":
        claims.pop("sub")
    elif change == "empty_sub":
        claims["sub"] = ""
    elif change == "missing_email":
        claims.pop("email")
    elif change == "empty_email":
        claims["email"] = ""
    elif change == "unknown_kid":
        headers["kid"] = "unknown-key"

    public_jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private_key.public_key()))
    public_jwk.update(kid="google-key", use="sig", alg="RS256")
    token_endpoint = "https://oauth2.googleapis.com/token"
    jwks_endpoint = "https://www.googleapis.com/oauth2/v3/certs"
    with respx.mock(assert_all_called=False) as mocked:
        token_route = mocked.post(token_endpoint)
        jwks_route = mocked.get(jwks_endpoint)
        jwks_route.mock(
            return_value=httpx.Response(
                200, json={"keys": [public_jwk]}, headers={"cache-control": "max-age=60"}
            )
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            start = await client.get("/auth/google/login")
            params = parse_qs(urlsplit(start.headers["location"]).query)
            cookie_name = preauth_cookie_name(settings)
            nonce = params["nonce"][0]
            if change != "nonce":
                claims["nonce"] = nonce
            token = jwt.encode(claims, signing_key, algorithm=algorithm, headers=headers)
            token_route.mock(return_value=httpx.Response(200, json={"id_token": token}))
            response = await client.get(
                "/auth/google/callback",
                params={"code": "one-time-code", "state": params["state"][0]},
            )
            missing_state = await client.get(
                "/auth/google/callback", params={"code": "another-code"}
            )
    assert response.status_code == 400
    assert any(
        value.startswith(f"{cookie_name}=") and "max-age=0" in value.lower()
        for value in response.headers.get_list("set-cookie")
    )
    assert not any(
        value.startswith("ahoy_sid=") for value in response.headers.get_list("set-cookie")
    )
    assert int((await db.execute(text("SELECT count(*) FROM users"))).scalar_one()) == 0
    await db.commit()
    if change == "unknown_kid":
        assert jwks_route.call_count == 2
    assert missing_state.status_code == 400


@pytest.mark.db
async def test_jwks_unreachable_returns_503_without_user_or_session(db: AsyncSession) -> None:
    settings = Settings(
        _env_file=None,
        ahoy_env="test",
        app_origin="http://127.0.0.1:5173",
        token_encryption_key=crypto.generate_key(),
        google_client_id="google-client-id",
        google_client_secret=SecretStr("google-client-secret"),
    )
    app = create_app(settings, "mock", "mock", "real")
    app.state.auth.sessionmaker = SameSession(db).maker()
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    token_endpoint = "https://oauth2.googleapis.com/token"
    jwks_endpoint = "https://www.googleapis.com/oauth2/v3/certs"
    with respx.mock(assert_all_called=False) as mocked:
        token_route = mocked.post(token_endpoint)
        mocked.get(jwks_endpoint).mock(side_effect=httpx.ConnectError("offline"))
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            start = await client.get("/auth/google/login")
            params = parse_qs(urlsplit(start.headers["location"]).query)
            claims = {
                "iss": "https://accounts.google.com",
                "aud": "google-client-id",
                "sub": "google-sub",
                "email": "user@example.test",
                "email_verified": True,
                "iat": int(time.time()),
                "exp": int(time.time()) + 300,
                "nonce": params["nonce"][0],
            }
            token = jwt.encode(
                claims, private_key, algorithm="RS256", headers={"kid": "google-key"}
            )
            token_route.mock(return_value=httpx.Response(200, json={"id_token": token}))
            response = await client.get(
                "/auth/google/callback",
                params={"code": "one-time-code", "state": params["state"][0]},
            )
    assert response.status_code == 503
    assert int((await db.execute(text("SELECT count(*) FROM users"))).scalar_one()) == 0
    assert int((await db.execute(text("SELECT count(*) FROM auth_sessions"))).scalar_one()) == 0
    await db.commit()
