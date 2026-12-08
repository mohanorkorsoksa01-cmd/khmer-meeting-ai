import hashlib
import hmac
import os
import secrets
import time
from typing import Optional

from app import database

DEFAULT_APP_PASSWORD = os.getenv("APP_PASSWORD", "").strip() or "ChangeMe@2026"
COOKIE_NAME = "meeting_ai_session"
SESSION_TTL_SECONDS = 30 * 24 * 3600  # 30 days once unlocked on a trusted device


def _default_auth_secret() -> str:
    explicit = os.getenv("AUTH_SECRET", "").strip()
    if explicit:
        return explicit
    env_pw = os.getenv("APP_PASSWORD", "").strip()
    if env_pw:
        return hashlib.sha256(f"khmer-meeting-ai-session::{env_pw}".encode("utf-8")).hexdigest()
    return secrets.token_hex(32)


def hash_password(password: str, salt_hex: Optional[str] = None) -> str:
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 120_000)
    return f"{salt.hex()}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    if not password or not stored_hash or "$" not in stored_hash:
        return False
    salt_hex, expected_hex = stored_hash.split("$", 1)
    try:
        candidate = hash_password(password, salt_hex).split("$", 1)[1]
    except Exception:
        return False
    return hmac.compare_digest(candidate, expected_hex)


def ensure_security_initialized() -> None:
    if not database.get_setting("auth_secret"):
        database.update_settings({"auth_secret": _default_auth_secret()})
    if not database.get_setting("auth_password_hash"):
        database.update_settings({"auth_password_hash": hash_password(DEFAULT_APP_PASSWORD)})


def check_app_password(password: str) -> bool:
    ensure_security_initialized()
    stored = database.get_setting("auth_password_hash")
    return verify_password(password, stored)


def change_app_password(new_password: str) -> None:
    ensure_security_initialized()
    # Rotate auth_secret too so all old sessions are immediately invalidated!
    database.update_settings(
        {
            "auth_password_hash": hash_password(new_password),
            "auth_secret": secrets.token_hex(32),
        }
    )


def create_session_token() -> str:
    ensure_security_initialized()
    secret = database.get_setting("auth_secret").encode("utf-8")
    exp = str(int(time.time()) + SESSION_TTL_SECONDS)
    nonce = secrets.token_hex(12)
    payload = f"{exp}.{nonce}"
    sig = hmac.new(secret, payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def verify_session_token(token: Optional[str]) -> bool:
    if not token or token.count(".") != 2:
        return False
    ensure_security_initialized()
    secret = database.get_setting("auth_secret").encode("utf-8")
    exp_str, nonce, sig = token.split(".", 2)
    try:
        if int(exp_str) < int(time.time()):
            return False
    except ValueError:
        return False
    payload = f"{exp_str}.{nonce}"
    expected = hmac.new(secret, payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected)
