from datetime import datetime, timedelta, timezone

import jwt
import pytest

from routers import auth


def test_new_and_legacy_admin_tokens_are_accepted(monkeypatch):
    secret = "x" * 40
    monkeypatch.setattr(auth, "JWT_SECRET", secret)

    current = auth.create_admin_token()
    assert auth._token_is_valid(current)

    now = datetime.now(timezone.utc)
    legacy = jwt.encode(
        {"sub": "admin", "iat": now, "exp": now + timedelta(minutes=5)},
        secret,
        algorithm="HS256",
    )
    assert auth._token_is_valid(legacy)


def test_challenge_save_cleans_expired_rows_first():
    calls = []

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql, params=None):
            calls.append((" ".join(sql.split()), params))

    class Conn:
        def cursor(self):
            return Cursor()

    auth._save_challenge(Conn(), "challenge")
    assert calls[0][0] == "DELETE FROM auth_challenges WHERE expires_at <= NOW()"
    assert "ON CONFLICT" in calls[1][0]


def test_production_runtime_config_rejects_local_or_derived_settings(monkeypatch):
    monkeypatch.setenv("ENV", "production")
    monkeypatch.setattr(auth, "ADMIN_PASSWORD", "same-secret")
    monkeypatch.setattr(auth, "_configured_jwt_secret", "same-secret")
    monkeypatch.setattr(auth, "RP_ID", "localhost")
    monkeypatch.setattr(auth, "RP_EXPECTED_ORIGIN", "http://localhost:5173")

    with pytest.raises(RuntimeError) as exc:
        auth.validate_runtime_config()

    message = str(exc.value)
    assert "JWT_SECRET" in message
    assert "RP_ID" in message
    assert "RP_EXPECTED_ORIGIN" in message


def test_production_runtime_config_accepts_independent_secure_values(monkeypatch):
    monkeypatch.setenv("ENV", "production")
    monkeypatch.setattr(auth, "ADMIN_PASSWORD", "admin-password")
    monkeypatch.setattr(auth, "_configured_jwt_secret", "z" * 40)
    monkeypatch.setattr(auth, "RP_ID", "cinerooms.example")
    monkeypatch.setattr(auth, "RP_EXPECTED_ORIGIN", "https://cinerooms.example")
    monkeypatch.setenv(
        "ALLOWED_ORIGINS",
        "https://cinerooms.example,https://admin.cinerooms.example",
    )

    auth.validate_runtime_config()


def test_production_runtime_config_rejects_unsafe_or_mismatched_origins(monkeypatch):
    monkeypatch.setenv("ENV", "production")
    monkeypatch.setattr(auth, "ADMIN_PASSWORD", "admin-password")
    monkeypatch.setattr(auth, "_configured_jwt_secret", "z" * 40)
    monkeypatch.setattr(auth, "RP_ID", "cinerooms.example")
    monkeypatch.setattr(auth, "RP_EXPECTED_ORIGIN", "https://cinerooms.example")
    monkeypatch.setenv(
        "ALLOWED_ORIGINS",
        "*,http://localhost:5173,https://different.example",
    )

    with pytest.raises(RuntimeError) as exc:
        auth.validate_runtime_config()
    assert "ALLOWED_ORIGINS" in str(exc.value)


def test_render_runtime_rejects_unsafe_config_without_env(monkeypatch):
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.setenv("RENDER", "true")
    monkeypatch.setattr(auth, "ADMIN_PASSWORD", "")
    monkeypatch.setattr(auth, "_configured_jwt_secret", "")
    monkeypatch.setattr(auth, "RP_ID", "localhost")
    monkeypatch.setattr(auth, "RP_EXPECTED_ORIGIN", "http://localhost:5173")

    with pytest.raises(RuntimeError):
        auth.validate_runtime_config()


def test_new_token_missing_jti_cannot_fall_back_to_legacy(monkeypatch):
    secret = "x" * 40
    monkeypatch.setattr(auth, "JWT_SECRET", secret)
    now = datetime.now(timezone.utc)
    token = jwt.encode(
        {
            "sub": "admin",
            "iat": now,
            "nbf": now,
            "exp": now + timedelta(minutes=5),
            "iss": auth.JWT_ISSUER,
            "aud": auth.JWT_AUDIENCE,
        },
        secret,
        algorithm="HS256",
    )
    assert not auth._token_is_valid(token)
