import os
import json
import hmac
import base64
import hashlib
import logging
from datetime import datetime, timedelta, timezone

import jwt
from dotenv import load_dotenv
from fastapi import APIRouter, Header, HTTPException, Depends
from pydantic import BaseModel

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

load_dotenv()

logger = logging.getLogger(__name__)

ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")
RP_ID = os.getenv("RP_ID", "localhost")
RP_EXPECTED_ORIGIN = os.getenv("RP_EXPECTED_ORIGIN", "http://localhost:5173")
RP_NAME = "CINEROOMS Admin"
ADMIN_USER_ID = b"admin_user_001"

# JWT signing key. If JWT_SECRET isn't set, derive a 32-byte key from the admin
# password — so no extra env var is needed and we still meet HMAC-SHA256's
# recommended key length. Changing the admin password invalidates tokens (intended).
JWT_SECRET = os.getenv("JWT_SECRET") or hashlib.sha256(
    f"cinerooms-jwt:{ADMIN_PASSWORD}".encode("utf-8")
).digest()
JWT_ALGO = "HS256"
JWT_TTL = timedelta(days=7)

router = APIRouter(prefix="/api/auth", tags=["auth"])


# --- Password auth ---

class PasswordBody(BaseModel):
    password: str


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
    payload = {"sub": "admin", "iat": now, "exp": now + JWT_TTL}
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGO)


def _token_is_valid(token: str) -> bool:
    if not JWT_SECRET:
        return False
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGO])
    except jwt.PyJWTError:
        return False
    return payload.get("sub") == "admin"


@router.post("/verify")
async def verify_password(body: PasswordBody):
    """Public endpoint: check the admin password; on success also return a token."""
    if _password_matches(body.password):
        return {"success": True, "token": create_admin_token()}
    return {"success": False}


def verify_admin(
    authorization: str = Header(None),
    x_admin_password: str = Header(None, alias="X-Admin-Password"),
) -> str:
    """Dependency: authorize via a Bearer token (preferred) or the legacy
    X-Admin-Password header (kept for backward compatibility during migration)."""
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
        if _token_is_valid(token):
            return "admin"
    if x_admin_password and _password_matches(x_admin_password):
        return "admin"
    raise HTTPException(status_code=403, detail="Not authorized")


# --- Challenge Management ---
# These helpers operate on a connection supplied by the get_db dependency, so they
# participate in the request's transaction (committed/rolled back by get_db).

def _save_challenge(conn, challenge: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO auth_challenges (challenge, expires_at) "
            "VALUES (%s, NOW() + INTERVAL '2 minutes')",
            (challenge,),
        )


def _pop_challenge(conn, challenge: str) -> bool:
    """Atomically consume a non-expired challenge. Returns True if it existed."""
    with conn.cursor() as cur:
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
    device_name: str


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
async def passkey_login_challenge(conn=Depends(get_db)):
    """Generate options to login with a passkey."""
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
async def passkey_login_verify(body: dict, conn=Depends(get_db)):
    """Verify login response, update sign_count, and return the admin password if successful."""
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

    # Return a signed token (preferred). admin_password is kept temporarily for
    # backward compatibility with older frontends and will be removed later.
    return {"status": "ok", "token": create_admin_token(), "admin_password": ADMIN_PASSWORD}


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
