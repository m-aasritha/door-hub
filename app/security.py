import hashlib
import hmac
import os
import time

import jwt

from . import config

_ITER = 200_000


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _ITER)
    return f"{salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        salt_hex, dk_hex = stored.split("$")
    except ValueError:
        return False
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt_hex), _ITER)
    return hmac.compare_digest(dk.hex(), dk_hex)


def make_token(user_id: int, mfa: bool = True) -> str:
    """Session token. `mfa` records whether the one-time-code step was completed (False only when AUTH_REQUIRE_2FA=0)."""
    return jwt.encode({"sub": str(user_id), "mfa": mfa, "exp": int(time.time()) + 7 * 86400},
                      config.SECRET_KEY, algorithm="HS256")


def read_token(token: str) -> int | None:
    """User id for a valid session token, else None. Tokens without the `mfa` claim (issued before two-step
    verification existed) are rejected, so everyone signs in again through the new flow."""
    try:
        data = jwt.decode(token, config.SECRET_KEY, algorithms=["HS256"])
        if data.get("mfa") is not True and config.AUTH_REQUIRE_2FA:  # password-only tokens stop working once 2FA is required again
            return None
        return int(data["sub"])
    except (jwt.PyJWTError, KeyError, ValueError, TypeError):
        return None
