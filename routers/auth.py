import os
import json
import hmac
import base64
import hashlib
import logging
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import jwt
from dotenv import load_dotenv
from fastapi import APIRouter, Header, HTTPException, Depends, Request
from pydantic import BaseModel, Field

from webauthn import (
    generate_registration_options,
    verify_registration_response,
    generate_authentication_options,
    verify_authentication_response,
    options_to_json,
    base64url_to_bytes,
)
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    UserVerificationRequirement,
    ResidentKeyRequirement,
)

from database import get_db
from ratelimit import check_global_rate_limit, check_rate_limit, client_ip
from runtime import is_production_environment

load_dotenv()

logger = logging.getLogger(__name__)

ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")
RP_ID = os.getenv("RP_ID", "localhost")
RP_EXPECTED_ORIGIN = os.getenv("RP_EXPECTED_ORIGIN", "http://localhost:5173")
RP_NAME = "CINEROOMS Admin"
ADMIN_USER_ID = b"admin_user_001"

_configured_jwt_secret = os.getenv("JWT_SECRET", "")
# Keep the historical password-derived fallback so currently deployed installs
# remain usable, but production should set an independent high-entropy secret.
JWT_SECRET = _configured_jwt_secret or (
    hashlib.sha256(f"cinerooms-jwt:{ADMIN_PASSWORD}".encode("utf-8")).digest()
    if ADMIN_PASSWORD
    else secrets.token_bytes(32)
)
JWT_ALGO = "HS256"
try:
    _jwt_hours = max(1, min(int(os.getenv("JWT_TTL_HOURS", "24")), 168))
except ValueError:
    _jwt_hours = 24
JWT_TTL = timedelta(hours=_jwt_hours)
JWT_ISSUER = os.getenv("JWT_ISSUER", "cinerooms-api")
JWT_AUDIENCE = os.getenv("JWT_AUDIENCE", "cinerooms-admin")

if not _configured_jwt_secret and ADMIN_PASSWORD:
    logger.warning("JWT_SECRET is not configured; using legacy password-derived signing key")
elif not _configured_jwt_secret:
    logger.warning("JWT_SECRET and ADMIN_PASSWORD are unset; using an ephemeral signing key")
elif len(_configured_jwt_secret.encode("utf-8")) < 32:
    logger.warning("JWT_SECRET should be at least 32 bytes")

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _canonical_https_origin(value: str) -> str | None:
    """Return a comparable HTTPS origin, or None for unsafe/non-origin input."""
    if not value or "*" in value:
        return None
    try:
        parsed = urlparse(value.strip())
        hostname = (parsed.hostname or "").lower()
        port = parsed.port
    except ValueError:
        return None
    if (
        parsed.scheme.lower() != "https"
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
        or hostname == "localhost"
        or hostname.endswith(".localhost")
        or hostname in {"127.0.0.1", "::1"}
    ):
        return None
    host = f"[{hostname}]" if ":" in hostname else hostname
    return f"https://{host}" if port in {None, 443} else f"https://{host}:{port}"


def validate_runtime_config() -> None:
    """Fail production startup when authentication settings are unsafe."""
    if not is_production_environment():
        return

    errors: list[str] = []
    if not ADMIN_PASSWORD:
        errors.append("ADMIN_PASSWORD is required")
    if len(_configured_jwt_secret.encode("utf-8")) < 32:
        errors.append("JWT_SECRET must be an independent value of at least 32 bytes")
    elif ADMIN_PASSWORD and hmac.compare_digest(_configured_jwt_secret, ADMIN_PASSWORD):
        errors.append("JWT_SECRET must be independent from ADMIN_PASSWORD")

    rp_id = RP_ID.strip().lower()
    if not rp_id or rp_id == "localhost" or rp_id.endswith(".localhost") or rp_id in {"127.0.0.1", "::1"}:
        errors.append("RP_ID must be the production hostname")

    expected_origin = _canonical_https_origin(RP_EXPECTED_ORIGIN)
    if expected_origin is None:
        errors.append("RP_EXPECTED_ORIGIN must be the production HTTPS origin")

    configured_origins = [
        value.strip()
        for value in os.getenv("ALLOWED_ORIGINS", "").split(",")
        if value.strip()
    ]
    canonical_origins = [_canonical_https_origin(value) for value in configured_origins]
    if not configured_origins:
        errors.append("ALLOWED_ORIGINS is required")
    elif any(origin is None for origin in canonical_origins):
        errors.append("ALLOWED_ORIGINS must contain only explicit production HTTPS origins")
    if expected_origin is not None and expected_origin not in canonical_origins:
        errors.append("ALLOWED_ORIGINS must include RP_EXPECTED_ORIGIN")

    if errors:
        raise RuntimeError("Unsafe production auth configuration: " + "; ".join(errors))


# --- Password auth ---

class PasswordBody(BaseModel):
    password: str = Field(max_length=512)


def _password_matches(candidate: str) -> bool:
    """Constant-time comparison against the configured admin password."""
    if not ADMIN_PASSWORD:
        return False
    # Encode to bytes so the comparison works for any character (incl. non-ASCII)
    # while staying constant-time; hmac.compare_digest on str rejects non-ASCII.
    return hmac.compare_digest(candidate.encode("utf-8"), ADMIN_PASSWORD.encode("utf-8"))


# --- Token auth (preferred) ---

def create_admin_token() -> str:
    """Issue a short-lived signed admin token."""
    now = datetime.now(timezone.utc)
    payload = {
        "sub": "admin",
        "iat": now,
        "nbf": now,
        "exp": now + JWT_TTL,
        "iss": JWT_ISSUER,
        "aud": JWT_AUDIENCE,
        "jti": uuid.uuid4().hex,
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGO)


def _token_is_valid(token: str) -> bool:
    if not JWT_SECRET:
        return False
    try:
        payload = jwt.decode(
            token,
            JWT_SECRET,
            algorithms=[JWT_ALGO],
            issuer=JWT_ISSUER,
            audience=JWT_AUDIENCE,
            options={"require": ["sub", "iat", "nbf", "exp", "iss", "aud", "jti"]},
        )
    except jwt.PyJWTError:
        # Temporary compatibility path for tokens minted by the previous
        # deployment, which had exp/iat/sub but no issuer or audience.
        try:
            payload = jwt.decode(
                token,
                JWT_SECRET,
                algorithms=[JWT_ALGO],
                options={"verify_aud": False, "verify_iss": False, "require": ["sub", "iat", "exp"]},
            )
        except jwt.PyJWTError:
            return False
        if "iss" in payload or "aud" in payload:
            return False
    return payload.get("sub") == "admin"


def _enforce_public_limit(
    request: Request,
    scope: str,
    *,
    max_requests: int,
    window: float,
    global_max: int,
) -> None:
    allowed = check_rate_limit(
        client_ip(request), scope=scope, max_requests=max_requests, window=window
    ) and check_global_rate_limit(
        scope=scope, max_requests=global_max, window=window
    )
    if not allowed:
        raise HTTPException(status_code=429, detail="Too many attempts; please try again later")


@router.post("/verify")
async def verify_password(body: PasswordBody, request: Request):
    """Public endpoint: check the admin password; on success also return a token."""
    _enforce_public_limit(
        request, "password_verify", max_requests=5, window=300, global_max=100
    )
    if _password_matches(body.password):
        return {"success": True, "token": create_admin_token()}
    return {"success": False}


def verify_admin(authorization: str = Header(None)) -> str:
    """Dependency: authorize via a Bearer admin token."""
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
        if _token_is_valid(token):
            return "admin"
    raise HTTPException(status_code=403, detail="Not authorized")


def is_admin_authorization(authorization: str | None) -> bool:
    """Non-raising token check for endpoints with an optional admin legacy path."""
    if not authorization or not authorization.lower().startswith("bearer "):
        return False
    return _token_is_valid(authorization[7:].strip())


# --- Challenge Management ---
# These helpers operate on a connection supplied by the get_db dependency, so they
# participate in the request's transaction (committed/rolled back by get_db).

def _save_challenge(conn, challenge: str) -> None:
    with conn.cursor() as cur:
        cur.execute("DELETE FROM auth_challenges WHERE expires_at <= NOW()")
        cur.execute(
            "INSERT INTO auth_challenges (challenge, expires_at) "
            "VALUES (%s, NOW() + INTERVAL '2 minutes') "
            "ON CONFLICT (challenge) DO UPDATE SET expires_at = EXCLUDED.expires_at",
            (challenge,),
        )


def _pop_challenge(conn, challenge: str) -> bool:
    """Atomically consume a non-expired challenge. Returns True if it existed."""
    with conn.cursor() as cur:
        cur.execute("DELETE FROM auth_challenges WHERE expires_at <= NOW()")
        cur.execute(
            "DELETE FROM auth_challenges "
            "WHERE challenge = %s AND expires_at > NOW() RETURNING challenge",
            (challenge,),
        )
        return cur.fetchone() is not None


def _extract_challenge(response: dict) -> str:
    """Pull the b64url challenge out of a WebAuthn response's clientDataJSON."""
    try:
        client_data_b64 = response["response"]["clientDataJSON"]
        client_data = json.loads(base64url_to_bytes(client_data_b64))
        challenge = client_data.get("challenge")
    except (KeyError, TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Malformed WebAuthn response")
    if not challenge:
        raise HTTPException(status_code=400, detail="Malformed WebAuthn response")
    return challenge


# --- WebAuthn Passkeys ---

@router.post("/passkey/register-challenge")
async def passkey_register_challenge(
    conn=Depends(get_db),
    _: str = Depends(verify_admin),
):
    """Generate options to register a new passkey. Requires admin password."""
    options = generate_registration_options(
        rp_id=RP_ID,
        rp_name=RP_NAME,
        user_id=ADMIN_USER_ID,
        user_name="admin",
        user_display_name="CINEROOMS Admin",
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.PREFERRED,
            user_verification=UserVerificationRequirement.REQUIRED,
        ),
    )
    # webauthn 2.x returns an object; round-trip through its JSON encoder so we
    # emit the exact wire format the browser expects.
    opts_json = json.loads(options_to_json(options))
    _save_challenge(conn, opts_json["challenge"])
    return opts_json


class RegisterVerifyBody(BaseModel):
    response: dict
    device_name: str = Field(min_length=1, max_length=100)


@router.post("/passkey/register-verify")
async def passkey_register_verify(
    body: RegisterVerifyBody,
    conn=Depends(get_db),
    _: str = Depends(verify_admin),
):
    """Verify registration response and save public key."""
    challenge_b64url = _extract_challenge(body.response)

    if not _pop_challenge(conn, challenge_b64url):
        raise HTTPException(status_code=400, detail="Challenge expired or invalid")

    try:
        verification = verify_registration_response(
            credential=body.response,
            expected_challenge=base64url_to_bytes(challenge_b64url),
            expected_origin=RP_EXPECTED_ORIGIN,
            expected_rp_id=RP_ID,
            require_user_verification=True,
        )
    except Exception:
        logger.exception("Passkey registration verification failed")
        raise HTTPException(status_code=400, detail="Registration verification failed")

    credential_id_b64 = base64.b64encode(verification.credential_id).decode("utf-8")
    public_key_b64 = base64.b64encode(verification.credential_public_key).decode("utf-8")
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO admin_passkeys (credential_id, public_key, sign_count, device_name)
            VALUES (%s, %s, %s, %s)
            """,
            (credential_id_b64, public_key_b64, verification.sign_count, body.device_name),
        )

    return {"status": "ok", "verified": True}


@router.post("/passkey/login-challenge")
async def passkey_login_challenge(request: Request, conn=Depends(get_db)):
    """Generate options to login with a passkey."""
    _enforce_public_limit(
        request, "passkey_challenge", max_requests=10, window=300, global_max=200
    )
    # We don't specify allow_credentials so the authenticator can discover any
    # passkey registered for this RP.
    options = generate_authentication_options(
        rp_id=RP_ID,
        user_verification=UserVerificationRequirement.REQUIRED,
    )
    opts_json = json.loads(options_to_json(options))
    _save_challenge(conn, opts_json["challenge"])
    return opts_json


@router.post("/passkey/login-verify")
async def passkey_login_verify(body: dict, request: Request, conn=Depends(get_db)):
    """Verify login response, update sign_count, and return an admin token."""
    _enforce_public_limit(
        request, "passkey_verify", max_requests=10, window=300, global_max=200
    )
    challenge_b64url = _extract_challenge(body)

    if not _pop_challenge(conn, challenge_b64url):
        raise HTTPException(status_code=400, detail="Challenge expired or invalid")

    credential_id_b64url = body.get("id")
    if not credential_id_b64url:
        raise HTTPException(status_code=400, detail="Missing credential id")
    credential_id_b64 = base64.b64encode(
        base64url_to_bytes(credential_id_b64url)
    ).decode("utf-8")

    # Look up the stored credential and consume/update sign_count on the same
    # connection so the read and the write are in one transaction.
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id, public_key, sign_count FROM admin_passkeys WHERE credential_id = %s",
            (credential_id_b64,),
        )
        row = cur.fetchone()

    if not row:
        raise HTTPException(status_code=404, detail="Credential not found")
    pk_id, public_key_b64, current_sign_count = row
    public_key_bytes = base64.b64decode(public_key_b64)

    try:
        verification = verify_authentication_response(
            credential=body,
            expected_challenge=base64url_to_bytes(challenge_b64url),
            expected_origin=RP_EXPECTED_ORIGIN,
            expected_rp_id=RP_ID,
            credential_public_key=public_key_bytes,
            credential_current_sign_count=current_sign_count,
            require_user_verification=True,
        )
    except Exception:
        logger.exception("Passkey authentication verification failed")
        raise HTTPException(status_code=400, detail="Authentication verification failed")

    with conn.cursor() as cur:
        cur.execute(
            "UPDATE admin_passkeys SET sign_count = %s WHERE id = %s",
            (verification.new_sign_count, pk_id),
        )

    return {"status": "ok", "token": create_admin_token()}


@router.get("/passkey/devices")
async def passkey_devices(conn=Depends(get_db), _: str = Depends(verify_admin)):
    """List all registered devices."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id, device_name, created_at FROM admin_passkeys ORDER BY created_at DESC"
        )
        devices = [
            {"id": r[0], "device_name": r[1], "created_at": r[2]}
            for r in cur.fetchall()
        ]
    return {"devices": devices}


@router.delete("/passkey/devices/{device_id}")
async def delete_passkey_device(
    device_id: int,
    conn=Depends(get_db),
    _: str = Depends(verify_admin),
):
    """Revoke a device."""
    with conn.cursor() as cur:
        cur.execute("DELETE FROM admin_passkeys WHERE id = %s", (device_id,))
    return {"status": "ok"}
