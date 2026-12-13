from dataclasses import dataclass

from sqlalchemy import text


@dataclass(frozen=True)
class MemoryAccess:
    allowed: bool
    reason: str  # ok | no_user | ai_disabled | memory_off | consent_off


def _decide_ai(consent, ai_on) -> MemoryAccess:
    if ai_on is False:
        return MemoryAccess(False, "ai_disabled")
    if not consent:
        return MemoryAccess(False, "consent_off")
    return MemoryAccess(True, "ok")


def decide_memory(memory_on, ai_on, consent) -> MemoryAccess:
    """Shared row mapping for memory_access and the indexer's locking re-check."""
    if ai_on is False:
        return MemoryAccess(False, "ai_disabled")
    if not memory_on:
        return MemoryAccess(False, "memory_off")
    if not consent:
        return MemoryAccess(False, "consent_off")
    return MemoryAccess(True, "ok")


async def ai_processing_allowed(db, user_id, user=None) -> MemoryAccess:
    """Whether the account may run AI processing (model or embedding calls).

    Requires explicit user consent AND a plan entitlement. Missing
    entitlements default to allowed; missing consent never does.
    Pass the authenticated user to decide from the preloaded row with
    no extra query; otherwise the lookup runs as before.
    """
    if user is not None and hasattr(user, "feature_ai_enabled"):
        return _decide_ai(user.ai_processing_enabled, user.feature_ai_enabled)
    row = (await db.execute(text(
        "SELECT u.ai_processing_enabled, f.ai_enabled FROM users u "
        "LEFT JOIN feature_entitlements f ON f.user_id = u.id "
        "WHERE u.id = :u"
    ), {"u": user_id})).first()
    if row is None:
        return MemoryAccess(False, "no_user")
    consent, ai_on = row
    return _decide_ai(consent, ai_on)


async def lock_ai_processing_access(db, user_id) -> MemoryAccess:
    """Recheck consent and hold the user's row until the provider call ends.

    Consent updates take an exclusive row lock. Once this share lock is
    acquired, revocation waits for the already-authorized provider request
    to finish; after revocation commits, a new provider request cannot pass.
    """
    row = (
        await db.execute(
            text(
                "SELECT u.ai_processing_enabled, f.ai_enabled FROM users u "
                "LEFT JOIN feature_entitlements f ON f.user_id = u.id "
                "WHERE u.id = :u FOR SHARE OF u"
            ),
            {"u": user_id},
        )
    ).first()
    if row is None:
        return MemoryAccess(False, "no_user")
    consent, ai_on = row
    return _decide_ai(consent, ai_on)


async def lock_memory_access(db, user_id) -> MemoryAccess:
    """Recheck memory permissions while serializing with consent changes."""
    row = (
        await db.execute(
            text(
                "SELECT u.personal_memory_enabled, f.ai_enabled, "
                "u.ai_processing_enabled FROM users u "
                "LEFT JOIN feature_entitlements f ON f.user_id = u.id "
                "WHERE u.id = :u FOR SHARE OF u"
            ),
            {"u": user_id},
        )
    ).first()
    if row is None:
        return MemoryAccess(False, "no_user")
    return decide_memory(*row)


async def combined_access(db, user_id, user=None) -> tuple[MemoryAccess, MemoryAccess]:
    """Memory and AI-processing decisions from one consent lookup.

    Applies exactly the memory_access() and ai_processing_allowed() rules;
    the settings endpoint uses this so one request costs one round trip.
    Pass the authenticated user to decide with no extra query at all.
    """
    if user is not None and hasattr(user, "feature_ai_enabled"):
        return (
            decide_memory(
                user.personal_memory_enabled,
                user.feature_ai_enabled,
                user.ai_processing_enabled,
            ),
            _decide_ai(user.ai_processing_enabled, user.feature_ai_enabled),
        )
    row = (await db.execute(text(
        "SELECT u.personal_memory_enabled, f.ai_enabled, u.ai_processing_enabled "
        "FROM users u LEFT JOIN feature_entitlements f ON f.user_id = u.id "
        "WHERE u.id = :u"
    ), {"u": user_id})).first()
    if row is None:
        return MemoryAccess(False, "no_user"), MemoryAccess(False, "no_user")
    memory_on, ai_on, consent = row
    return decide_memory(memory_on, ai_on, consent), _decide_ai(consent, ai_on)


async def memory_access(db, user_id, user=None) -> MemoryAccess:
    """The single permission decision for indexing, search, and browse.

    Derived memory requires personal-memory opt-in AND AI processing
    permission (explicit consent plus entitlement). Pass the
    authenticated user to decide with no extra query.
    """
    if user is not None and hasattr(user, "feature_ai_enabled"):
        return decide_memory(
            user.personal_memory_enabled,
            user.feature_ai_enabled,
            user.ai_processing_enabled,
        )
    row = (await db.execute(text(
        "SELECT u.personal_memory_enabled, f.ai_enabled, u.ai_processing_enabled "
        "FROM users u LEFT JOIN feature_entitlements f ON f.user_id = u.id "
        "WHERE u.id = :u"
    ), {"u": user_id})).first()
    if row is None:
        return MemoryAccess(False, "no_user")
    return decide_memory(*row)


async def purge_user_memory(db, user_id) -> int:
    """Delete derived chunks only; original Brain Dumps and check-ins remain."""
    result = await db.execute(
        text("DELETE FROM memory_chunks WHERE user_id = :u"), {"u": user_id}
    )
    return result.rowcount or 0


async def set_personal_memory(db, user_id, enabled: bool) -> dict:
    await db.execute(
        text("UPDATE users SET personal_memory_enabled = :enabled WHERE id = :u"),
        {"enabled": enabled, "u": user_id},
    )
    purged = 0 if enabled else await purge_user_memory(db, user_id)
    await db.commit()
    return {"enabled": enabled, "purged": purged}


async def set_ai_processing(db, user_id, enabled: bool) -> dict:
    """Turn AI processing on or off without deleting source content.

    A revocation waits for provider calls that already hold the consent
    share lock. When this update commits, no new provider call can start.
    """
    await db.execute(
        text("UPDATE users SET ai_processing_enabled = :enabled WHERE id = :u"),
        {"enabled": enabled, "u": user_id},
    )
    await db.commit()
    return {"ai_processing": enabled}
