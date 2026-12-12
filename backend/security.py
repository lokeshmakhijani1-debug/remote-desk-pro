from datetime import datetime, timedelta, timezone
import secrets
import threading
import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from .config import settings

_hasher = PasswordHasher(time_cost=2, memory_cost=32_768, parallelism=1)
# Bound concurrent Argon2 verification memory use while retaining the encoded
# hash parameters and full verification strength.
_verify_semaphore = threading.BoundedSemaphore(4)

def hash_secret(value: str) -> str:
    return _hasher.hash(value)

def verify_secret(encoded: str, value: str) -> bool:
    try:
        with _verify_semaphore:
            return _hasher.verify(encoded, value)
    except Exception:
        return False

def issue_token(subject: str, role: str, ttl: int | None = None) -> str:
    now = datetime.now(timezone.utc)
    payload = {"sub": subject, "role": role, "iat": now, "exp": now + timedelta(seconds=ttl or settings.session_ttl_seconds)}
    return jwt.encode(payload, settings.app_secret_key, algorithm="HS256")

def read_token(token: str) -> dict:
    return jwt.decode(token, settings.app_secret_key, algorithms=["HS256"])

def new_device_id() -> str:
    return f"{secrets.randbelow(900_000_000) + 100_000_000}"

def new_dynamic_password() -> str:
    return f"{secrets.randbelow(900_000) + 100_000:06d}"
