import os
import base64
from typing import Any, List, Optional
from datetime import datetime, timezone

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
    RegistrationCredential,
    AuthenticationCredential,
    AuthenticatorSelectionCriteria,
    UserVerificationRequirement,
    ResidentKeyRequirement,
    PublicKeyCredentialDescriptor,
)

from database import get_db

load_dotenv()

ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")
RP_ID = os.getenv("RP_ID", "localhost")
RP_EXPECTED_ORIGIN = os.getenv("RP_EXPECTED_ORIGIN", "http://localhost:5173")
RP_NAME = "CINEROOMS Admin"
ADMIN_USER_ID = b"admin_user_001"

router = APIRouter(prefix="/api/auth", tags=["auth"])

class PasswordBody(BaseModel):
    password: str

@router.post("/verify")
async def verify_password(body: PasswordBody):
    """Public endpoint: check if the supplied password matches the admin password."""
    if not ADMIN_PASSWORD:
         return {"success": False}
    return {"success": body.password == ADMIN_PASSWORD}

def verify_admin(x_admin_password: str = Header(..., alias="X-Admin-Password")) -> str:
    """Dependency: raise 403 if the header doesn't match the admin password."""
    if not ADMIN_PASSWORD or x_admin_password != ADMIN_PASSWORD:
        raise HTTPException(status_code=403, detail="Invalid admin password")
    return x_admin_password

# --- Challenge Management ---
def _save_challenge(challenge: str):
    db_gen = get_db()
    conn = next(db_gen)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO auth_challenges (challenge, expires_at) VALUES (%s, NOW() + INTERVAL '2 minutes')",
                (challenge,)
            )
    finally:
        try: next(db_gen, None)
        except Exception: pass

def _pop_challenge(challenge: str) -> bool:
    db_gen = get_db()
    conn = next(db_gen)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM auth_challenges WHERE challenge = %s AND expires_at > NOW() RETURNING challenge",
                (challenge,)
            )
            return cur.fetchone() is not None
    finally:
        try: next(db_gen, None)
        except Exception: pass


# --- WebAuthn Passkeys ---

@router.post("/passkey/register-challenge")
async def passkey_register_challenge(x_admin_password: str = Depends(verify_admin)):
    """Generate options to register a new passkey. Requires admin password."""
    try:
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
        # webauthn 2.x returns an object. Convert it to JSON string, then parse it back to send as a FastAPI dict
        import json
        opts_json = json.loads(options_to_json(options))
        _save_challenge(opts_json["challenge"])
        return opts_json
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

class RegisterVerifyBody(BaseModel):
    response: dict
    device_name: str

@router.post("/passkey/register-verify")
async def passkey_register_verify(body: RegisterVerifyBody, x_admin_password: str = Depends(verify_admin)):
    """Verify registration response and save public key."""
    try:
        challenge = body.response.get("response", {}).get("clientDataJSON")
        # In actual webauthn, challenge is inside clientDataJSON, but the library extracts it.
        # We need to know what challenge to pop. We'll rely on the library to check challenge, but we must retrieve it.
        # But wait, python-webauthn's verify_* functions EXPECT the expected_challenge.
        # Let's extract challenge from the clientDataJSON manually to pop it.
        import json
        client_data_bytes = base64url_to_bytes(body.response["response"]["clientDataJSON"])
        client_data = json.loads(client_data_bytes)
        challenge_b64url = client_data.get("challenge")
        
        if not challenge_b64url or not _pop_challenge(challenge_b64url):
            raise HTTPException(status_code=400, detail="Challenge expired or invalid")

        expected_challenge_bytes = base64url_to_bytes(challenge_b64url)

        verification = verify_registration_response(
            credential=body.response,
            expected_challenge=expected_challenge_bytes,
            expected_origin=RP_EXPECTED_ORIGIN,
            expected_rp_id=RP_ID,
            require_user_verification=True,
        )

        # Save to DB
        db_gen = get_db()
        conn = next(db_gen)
        try:
            with conn.cursor() as cur:
                # Store public key and credential_id as base64 strings
                credential_id_b64 = base64.b64encode(verification.credential_id).decode('utf-8')
                public_key_b64 = base64.b64encode(verification.credential_public_key).decode('utf-8')
                
                cur.execute(
                    """
                    INSERT INTO admin_passkeys (credential_id, public_key, sign_count, device_name)
                    VALUES (%s, %s, %s, %s)
                    """,
                    (credential_id_b64, public_key_b64, verification.sign_count, body.device_name)
                )
        finally:
            try: next(db_gen, None)
            except Exception: pass

        return {"status": "ok", "verified": True}
    except Exception as e:
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=400, detail=str(e))

@router.post("/passkey/login-challenge")
async def passkey_login_challenge():
    """Generate options to login with a passkey."""
    try:
        # We don't specify allowed_credentials so it can discover any passkey for this RP
        options = generate_authentication_options(
            rp_id=RP_ID,
            user_verification=UserVerificationRequirement.REQUIRED,
        )
        import json
        opts_json = json.loads(options_to_json(options))
        _save_challenge(opts_json["challenge"])
        return opts_json
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.post("/passkey/login-verify")
async def passkey_login_verify(body: dict):
    """Verify login response, update sign_count, and return the admin password if successful."""
    try:
        # Extract challenge
        import json
        client_data_bytes = base64url_to_bytes(body.get("response", {}).get("clientDataJSON", ""))
        client_data = json.loads(client_data_bytes)
        challenge_b64url = client_data.get("challenge")
        
        if not challenge_b64url or not _pop_challenge(challenge_b64url):
            raise HTTPException(status_code=400, detail="Challenge expired or invalid")

        expected_challenge_bytes = base64url_to_bytes(challenge_b64url)

        # Get credential from DB
        credential_id_b64url = body.get("id")
        credential_id_bytes = base64url_to_bytes(credential_id_b64url)
        credential_id_b64 = base64.b64encode(credential_id_bytes).decode('utf-8')
        
        db_gen = get_db()
        conn = next(db_gen)
        
        public_key_bytes = None
        current_sign_count = 0
        pk_id = None
        
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, public_key, sign_count FROM admin_passkeys WHERE credential_id = %s",
                    (credential_id_b64,)
                )
                row = cur.fetchone()
                if not row:
                    raise HTTPException(status_code=404, detail="Credential not found")
                pk_id, public_key_b64, current_sign_count = row
                public_key_bytes = base64.b64decode(public_key_b64)
        finally:
            try: next(db_gen, None)
            except Exception: pass

        verification = verify_authentication_response(
            credential=body,
            expected_challenge=expected_challenge_bytes,
            expected_origin=RP_EXPECTED_ORIGIN,
            expected_rp_id=RP_ID,
            credential_public_key=public_key_bytes,
            credential_current_sign_count=current_sign_count,
            require_user_verification=True,
        )

        # Update sign_count
        db_gen2 = get_db()
        conn2 = next(db_gen2)
        try:
            with conn2.cursor() as cur:
                cur.execute(
                    "UPDATE admin_passkeys SET sign_count = %s WHERE id = %s",
                    (verification.new_sign_count, pk_id)
                )
        finally:
            try: next(db_gen2, None)
            except Exception: pass

        return {"status": "ok", "admin_password": ADMIN_PASSWORD}
    except Exception as e:
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=400, detail=str(e))

@router.get("/passkey/devices")
async def passkey_devices(x_admin_password: str = Depends(verify_admin)):
    """List all registered devices."""
    db_gen = get_db()
    conn = next(db_gen)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id, device_name, created_at FROM admin_passkeys ORDER BY created_at DESC")
            devices = [{"id": r[0], "device_name": r[1], "created_at": r[2]} for r in cur.fetchall()]
            return {"devices": devices}
    finally:
        try: next(db_gen, None)
        except Exception: pass

@router.delete("/passkey/devices/{device_id}")
async def delete_passkey_device(device_id: int, x_admin_password: str = Depends(verify_admin)):
    """Revoke a device."""
    db_gen = get_db()
    conn = next(db_gen)
    try:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM admin_passkeys WHERE id = %s", (device_id,))
            return {"status": "ok"}
    finally:
        try: next(db_gen, None)
        except Exception: pass
