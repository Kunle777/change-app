import os
import time

import jwt as pyjwt
from jwt import PyJWKClient
from slowapi import Limiter
from slowapi.util import get_remote_address
from passlib.context import CryptContext

from app.db_config import load_database_environment
from app.request_metrics import record_auth_timing

load_database_environment()


def rate_limit_storage_uri() -> str | None:
    return os.getenv("RATE_LIMIT_STORAGE_URI") or os.getenv("REDIS_URL")


_rate_limit_storage_uri = rate_limit_storage_uri()
limiter = Limiter(
    key_func=get_remote_address,
    key_prefix="elvyn:api:",
    **(
        {"storage_uri": _rate_limit_storage_uri}
        if _rate_limit_storage_uri
        else {}
    ),
)
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

SUPABASE_URL = os.getenv("SUPABASE_URL", "https://jcflmvahszgqikxtnuwn.supabase.co").rstrip("/")
SUPABASE_JWT_SECRET = os.getenv("SUPABASE_JWT_SECRET")
JWKS_URL = f"{SUPABASE_URL}/auth/v1/.well-known/jwks.json"
_jwks_client = PyJWKClient(JWKS_URL)


def decode_supabase_token(token: str) -> dict:
    started_at = time.perf_counter()
    auth_verify_ms = 0.0
    jwks_lookup_ms = 0.0
    try:
        header = pyjwt.get_unverified_header(token)
        token_algorithm = header.get("alg")

        if token_algorithm not in {"ES256", "HS256"}:
            raise ValueError(f"Unsupported Supabase token algorithm: {token_algorithm}")

        if token_algorithm == "HS256":
            if not SUPABASE_JWT_SECRET:
                raise RuntimeError(
                    "SUPABASE_JWT_SECRET is required for HS256 token verification"
                )
            key = SUPABASE_JWT_SECRET
        else:
            jwks_started_at = time.perf_counter()
            try:
                key = _jwks_client.get_signing_key_from_jwt(token).key
            finally:
                jwks_lookup_ms = (time.perf_counter() - jwks_started_at) * 1000

        verify_started_at = time.perf_counter()
        try:
            return pyjwt.decode(
                token,
                key,
                algorithms=[token_algorithm],
                audience="authenticated",
            )
        finally:
            auth_verify_ms = (time.perf_counter() - verify_started_at) * 1000
    finally:
        record_auth_timing(
            auth_total_ms=(time.perf_counter() - started_at) * 1000,
            auth_verify_ms=auth_verify_ms,
            jwks_lookup_ms=jwks_lookup_ms,
        )

def hash_secret(raw: str) -> str:
    return pwd_context.hash(raw)  # same pwd_context already used for... actually wait, Supabase owns passwords now

def verify_secret(raw: str, hashed: str) -> bool:
    return pwd_context.verify(raw, hashed)



