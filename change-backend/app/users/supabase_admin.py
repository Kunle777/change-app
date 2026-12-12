"""Supabase Auth admin operations (provider-side identity lifecycle).

Requires SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY in the backend
environment. When either is absent, provider operations are skipped and
callers report provider_identity_removed=False. The service key travels
only as an Authorization header to the configured Supabase project; it
is never logged, returned, or persisted.
"""

import logging
import os
import uuid

import httpx

logger = logging.getLogger(__name__)

SERVICE_ROLE_ENV_VAR = "SUPABASE_SERVICE_ROLE_KEY"
_SUCCESS_STATUSES = frozenset({200, 201, 204, 404})


async def delete_auth_user(user_id: uuid.UUID) -> bool | None:
    """Delete the Supabase Auth identity. None when not configured.

    404 counts as success: the identity is already gone, which is the
    desired end state for repeated deletion requests.
    """
    base_url = (os.getenv("SUPABASE_URL") or "").rstrip("/")
    service_key = os.getenv(SERVICE_ROLE_ENV_VAR)
    if not base_url or not service_key:
        return None
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.delete(
                f"{base_url}/auth/v1/admin/users/{user_id}",
                headers={
                    "apikey": service_key,
                    "Authorization": f"Bearer {service_key}",
                },
            )
    except Exception:
        logger.warning("Supabase Auth deletion request failed")
        return False
    if response.status_code in _SUCCESS_STATUSES:
        return True
    logger.warning(
        "Supabase Auth deletion rejected status=%s", response.status_code
    )
    return False
