import os

from dotenv import load_dotenv
from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel

load_dotenv()

ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")

router = APIRouter(prefix="/api/auth", tags=["auth"])


class PasswordBody(BaseModel):
    password: str


@router.post("/verify")
async def verify_password(body: PasswordBody):
    """Public endpoint: check if the supplied password matches the admin password."""
    return {"success": body.password == ADMIN_PASSWORD}


def verify_admin(x_admin_password: str = Header(..., alias="X-Admin-Password")) -> str:
    """Dependency: raise 403 if the header doesn't match the admin password."""
    if x_admin_password != ADMIN_PASSWORD:
        raise HTTPException(status_code=403, detail="Invalid admin password")
    return x_admin_password
