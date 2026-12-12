"""Progress facts: activity streaks and logged wins for coaching context.

First-party account data, like tasks: it flows whenever AI processing is
allowed and does not depend on personal-memory consent. Only recorded
activity is reported; absence is stated honestly, never filled in.
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.memory.retrieval import sanitize_for_prompt
from app.users.models import User
from app.wins.models import Win

logger = logging.getLogger(__name__)

WINDOW_DAYS = 30
MAX_WINS_IN_PROMPT = 5


@dataclass(frozen=True)
class ProgressFacts:
    state: str  # found | none_found | unavailable | not_needed
    prompt: str = ""
    streak_current: int = 0
    streak_longest: int = 0
    wins_count: int = 0


async def load_progress_facts(
    db: AsyncSession,
    user_id: UUID,
    *,
    needed: bool,
    now: datetime | None = None,
) -> ProgressFacts:
    if not needed:
        return ProgressFacts("not_needed")
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(days=WINDOW_DAYS)
    try:
        user = (
            await db.execute(select(User).where(User.id == user_id))
        ).scalar_one_or_none()
        if user is None:
            return ProgressFacts("none_found", "Progress: no account activity found.")
        wins_total = (
            await db.execute(
                select(func.count())
                .select_from(Win)
                .where(Win.user_id == user_id, Win.created_at >= since)
            )
        ).scalar_one()
        wins = (
            await db.execute(
                select(Win)
                .where(Win.user_id == user_id, Win.created_at >= since)
                .order_by(Win.created_at.desc())
                .limit(MAX_WINS_IN_PROMPT)
            )
        ).scalars().all()
    except Exception:
        logger.warning("Progress facts failed", exc_info=True)
        return ProgressFacts(
            "unavailable",
            "Progress: recent activity could not be retrieved because of a "
            "technical issue. Do not infer whether progress exists.",
        )
    streak_current = user.current_streak or 0
    streak_longest = user.longest_streak or 0
    if not wins_total and streak_current <= 0:
        return ProgressFacts(
            "none_found",
            "Progress: no wins logged and no active day streak in the last "
            f"{WINDOW_DAYS} days. Do not invent achievements.",
        )
    lines = [f"Progress (last {WINDOW_DAYS} days; recorded activity only):"]
    if streak_current > 0:
        lines.append(
            f"- Day streak: {streak_current} active day(s) in a row "
            f"(longest: {streak_longest})."
        )
    if wins_total:
        lines.append(f"- {wins_total} win(s) logged.")
        for win in wins:
            lines.append(f"  - {sanitize_for_prompt(win.description or '', 120)!r}")
    return ProgressFacts(
        "found",
        "\n".join(lines),
        streak_current=streak_current,
        streak_longest=streak_longest,
        wins_count=wins_total,
    )
