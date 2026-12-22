import uuid
import re
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from app.ai.models import AIInteraction, PendingAction
from app.ai.task_context import find_tasks_by_name
from app.tasks import service as task_service
from app.tasks.models import PriorityEnum, StatusEnum, Task
from app.tasks.schemas import TaskCreate, TaskUpdate
from app.users.models import User
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


AUTO_EXECUTE_TOOLS = {"create_task"}
CONFIRMATION_REQUIRED_TOOLS = {"update_task", "delete_task", "complete_task"}
SUPPORTED_TOOLS = AUTO_EXECUTE_TOOLS | CONFIRMATION_REQUIRED_TOOLS


class ActionValidationError(ValueError):
    """Validation failure with a stable user-facing error code.

    The message is written for the model and the logs; chat text comes from
    the code table in service._ERROR_COPY, so internal details (model
    behavior, argument names, identifiers) never reach the user.
    """

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


# Safe error taxonomy (§6): stable codes from the action layer render in
# service._action_response as (message, retryable). Unknown or missing codes
# keep the generic fallback, so a new producer can never leak its internal
# reason into chat.
ERROR_COPY = {
    "invalid_deadline": (
        "I couldn't pin down that deadline. Please say the date and time plainly, "
        "like December 15 at 9 PM.",
        False,
    ),
    "invalid_reminder": (
        "I couldn't pin down that reminder time. Please say when I should remind you.",
        False,
    ),
    "reminder_after_deadline": (
        "That reminder would fire after the deadline. Please pick a reminder time before it.",
        False,
    ),
    "ambiguous_datetime": (
        "I'm not sure which date and time you mean. Please say the calendar date as well.",
        False,
    ),
    "missing_detail": (
        "What date and time, priority, or reminder should I use for that task?",
        False,
    ),
    "not_permitted": (
        "I couldn't find that task in your tasks.",
        False,
    ),
    "invalid_request": (
        "I couldn't make sense of that task change. Please rephrase it.",
        False,
    ),
    "select_task": (
        "Reply with the number of the task you mean.",
        True,
    ),
    "backend_unavailable": (
        "Something went wrong on my side saving that change.",
        True,
    ),
}
ERROR_RETRY_HINT = " Please try again."


def _parse_task_id(raw: object) -> uuid.UUID:
    try:
        if not isinstance(raw, str):
            raise ValueError
        return uuid.UUID(raw)
    except (TypeError, ValueError, AttributeError) as error:
        raise ActionValidationError(
            "invalid_request", "Model supplied a task_id that isn't a valid UUID"
        ) from error


def _user_timezone(user: User) -> ZoneInfo:
    try:
        return ZoneInfo(user.last_active_timezone or "Africa/Lagos")
    except Exception:
        return ZoneInfo("Africa/Lagos")


def _format_user_datetime(value, user, *, date_only=False):
    """Render a UTC instant for user-facing text in the user's timezone.

    Timed values become e.g. "Sat 13 Dec, 4:00 PM WAT"; date-only values
    render the day alone so no time is invented. Structured ISO values in
    API payloads are untouched. Missing or invalid timezones fall back to
    Lagos rather than failing the confirmation.
    """
    if value is None:
        return ""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    try:
        local = value.astimezone(_user_timezone(user))
    except Exception:
        local = value.astimezone(ZoneInfo("Africa/Lagos"))
    day = local.strftime("%a %d %b")
    if date_only:
        return day
    suffix = "AM" if local.hour < 12 else "PM"
    clock = f"{local.hour % 12 or 12}:{local.minute:02d} {suffix}"
    try:
        abbrev = local.tzname() or ""
    except Exception:
        abbrev = ""
    return f"{day}, {clock} {abbrev}".rstrip()


def _parse_due_date(raw: object, user: User) -> datetime | None:
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip():
        raise ActionValidationError(
            "invalid_deadline", "due_date must be an ISO 8601 date or date-time"
        )

    value = raw.strip()
    zone = _user_timezone(user)
    try:
        if len(value) == 10:
            parsed_date = date.fromisoformat(value)
            parsed = datetime.combine(parsed_date, time(23, 59), tzinfo=zone)
        else:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=zone)
    except ValueError as error:
        raise ActionValidationError(
            "invalid_deadline", "due_date must be a valid ISO 8601 date or date-time"
        ) from error
    return parsed.astimezone(timezone.utc)


def _parse_reminder_time(
    raw: object, user: User, due_date: datetime | None = None
) -> datetime | None:
    """Parse a notification trigger. A reminder needs a real time (a bare
    date is meaningless for alerting) and must not fire after the deadline."""
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip():
        raise ActionValidationError(
            "invalid_reminder", "reminder_time must be an ISO 8601 date-time"
        )
    value = raw.strip()
    if len(value) == 10:
        raise ActionValidationError(
            "invalid_reminder", "reminder_time needs a specific time, not just a date"
        )
    zone = _user_timezone(user)
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=zone)
    except ValueError as error:
        raise ActionValidationError(
            "invalid_reminder", "reminder_time must be a valid ISO 8601 date-time"
        ) from error
    result = parsed.astimezone(timezone.utc)
    if due_date is not None and result > due_date:
        raise ActionValidationError(
            "reminder_after_deadline", "reminder_time cannot be after the deadline"
        )
    return result


REMINDER_DEFAULT_ADVANCE = timedelta(minutes=30)

# Reminder-default matrix (audited; keep this comment true):
# - Chat create, timed deadline, no explicit reminder ............ 30-min default
# - Chat, timed deadline, remind-clause time, model silent ...... that time (inferred)
# - Chat create, timed deadline, reminder declined ............... none (declined)
# - Chat create, date-only or unscheduled ........................ none, never timed
# - Chat update, deadline change on a reminder-less task ......... 30-min default
# - Chat update, deadline unchanged or reminder already set ...... untouched
# - Manual create (app saves all-day + optional explicit time) .... none invented
# - PATCH / reschedule ........................................... untouched
# - Snooze with no time .......................................... now + 10 minutes
# - Recurrence series ............................................ reminder = start time
# The chat-only 30-minute default is deliberate: chat turns a spoken time
# into a notification, while manual editing shows the reminder field and
# must never surprise the user with one they did not pick.

_REMINDER_DECLINE_CUE = re.compile(
    r"\b(no reminders?|don't remind|do not remind|without (a )?reminders?|"
    r"no notifications?|don't notify|do not notify|"
    r"(don't|do not|dont) (want|need) (a )?reminders?|"
    r"turn off reminders?|disable reminders?|no need for (a )?reminders?)\b",
    re.I,
)
def _is_explicit_reminder_time(
    text: str, reminder_utc: datetime, user: User
) -> bool:
    """True when the message states this reminder time in a remind clause.

    "Remind me to call mum tomorrow at 2pm" names 2 PM explicitly even
    though words sit between "remind" and "at", so adjacency matching
    is not enough: the reminder's wall clock must equal a clock the
    user put in reminder wording.
    """
    try:
        mentions = _clock_mentions(text)
    except ActionValidationError:
        return False
    targets = [(h, mi) for h, mi, in_remind in mentions if in_remind]
    if not targets:
        return False
    local = reminder_utc.astimezone(_user_timezone(user))
    return (local.hour, local.minute) in targets


def _infer_explicit_reminder(
    due_utc: datetime,
    text: str,
    user: User,
) -> datetime | None:
    """Explicit reminder from remind-clause clocks when the model sent none.

    "Remind me to call mum tomorrow at 2pm" names 2 PM explicitly: when
    the model omits reminder_time, the single distinct remind-clause
    clock on the deadline's date is the reminder — never the 30-minute
    default. None when absent, ambiguous, after the deadline, or past,
    in which case the default machinery below decides.
    """
    try:
        mentions = _clock_mentions(text)
    except ActionValidationError:
        return None
    clocks = {(hour, minute) for hour, minute, in_remind in mentions if in_remind}
    if len(clocks) != 1:
        return None
    hour, minute = next(iter(clocks))
    zone = _user_timezone(user)
    candidate = datetime.combine(
        due_utc.astimezone(zone).date(), time(hour, minute), tzinfo=zone
    ).astimezone(timezone.utc)
    if candidate > due_utc:
        return None
    if candidate <= datetime.now(timezone.utc):
        return None
    return candidate


def _apply_reminder_default(
    due_utc: datetime | None,
    due_all_day: bool,
    model_reminder_utc: datetime | None,
    message: str | None,
    now: datetime,
    user: User,
) -> tuple[datetime | None, str | None]:
    """Deterministic 30-minute reminder default. Returns (reminder, note).

    Notes: "default" (computed), "echo-default" (model echoed the deadline),
    "declined" (user declined), "too-close" (deadline too near), None.
    Date-only tasks and explicit user times are never invented or shifted.
    """
    if due_utc is None or due_all_day:
        return model_reminder_utc, None
    text = (message or "").replace("\u2019", "'")
    if _REMINDER_DECLINE_CUE.search(text):
        return None, "declined"
    if model_reminder_utc is not None:
        if model_reminder_utc == due_utc and not _is_explicit_reminder_time(
            text, model_reminder_utc, user
        ):
            candidate = due_utc - REMINDER_DEFAULT_ADVANCE
            if candidate <= now:
                return None, "too-close"
            return candidate, "echo-default"
        return model_reminder_utc, None
    inferred = _infer_explicit_reminder(due_utc, text, user)
    if inferred is not None:
        return inferred, None
    candidate = due_utc - REMINDER_DEFAULT_ADVANCE
    if candidate <= now:
        return None, "too-close"
    return candidate, "default"


def _reminder_note_suffix(note: str | None) -> str:
    if note == "declined":
        return " (no reminder, as requested)"
    if note == "too-close":
        return " (no reminder: the deadline is too close for a 30-minute heads-up)"
    if note in ("default", "echo-default"):
        return " (30 minutes before the deadline)"
    return ""


_CORRECTION_UNSCHEDULE = re.compile(
    r"\b(no deadline|no due date|remove the (deadline|due date|date)|"
    r"unscheduled|without a (deadline|due date|date)|"
    r"clear the (deadline|due date|date))\b",
    re.I,
)
_CORRECTION_ALL_DAY = re.compile(r"\ball[\s-]?day\b", re.I)


def _split_stored_datetime(
    raw: object, zone: ZoneInfo
) -> tuple[date | None, time | None]:
    """(date, clock) halves of a stored due value in the user's timezone.

    Clock is None when date-only. Stored instants are UTC; splitting
    them unconverted would shift dates and clocks near midnight.
    """
    if not isinstance(raw, str) or not raw.strip():
        return None, None
    text = raw.strip()
    if len(text) == 10:
        try:
            return date.fromisoformat(text), None
        except ValueError:
            return None, None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None, None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=zone)
    local = parsed.astimezone(zone)
    return local.date(), local.time().replace(tzinfo=None)


def _stored_reminder_is_stale_default(
    stored: dict,
    merged_due_raw: object,
    original_message: str | None,
    user: User,
) -> bool:
    """True when the stored reminder is a system default the due outgrew.

    Only values the system derived (exactly due − 30 minutes, never
    named in the original request) recompute against the new deadline;
    anything the user chose stays verbatim. Without the original
    message, explicitness is unprovable, so the reminder stands.
    """
    if not original_message:
        return False
    try:
        stored_reminder = datetime.fromisoformat(
            str(stored.get("reminder_time") or "").strip().replace("Z", "+00:00")
        )
        stored_due = datetime.fromisoformat(
            str(stored.get("due_date") or "").strip().replace("Z", "+00:00")
        )
    except ValueError:
        return False
    if stored_reminder.tzinfo is None or stored_due.tzinfo is None:
        return False
    if stored_reminder != stored_due - REMINDER_DEFAULT_ADVANCE:
        return False
    if isinstance(merged_due_raw, str) and merged_due_raw.strip():
        try:
            merged_due = datetime.fromisoformat(
                merged_due_raw.strip().replace("Z", "+00:00")
            )
        except ValueError:
            return False
        if merged_due.tzinfo is None:
            merged_due = merged_due.replace(tzinfo=_user_timezone(user))
        if merged_due.astimezone(timezone.utc) == stored_due.astimezone(timezone.utc):
            return False
    if _is_explicit_reminder_time(original_message, stored_reminder, user):
        return False
    return True


def merge_correction_arguments(
    stored_args: dict | None,
    new_args: dict | None,
    message: str,
    user: User,
    tool_name: str,
    *,
    now: datetime | None = None,
    original_message: str | None = None,
) -> dict:
    """Merge one correction turn into the open proposal's arguments.

    The stored proposal wins every field the correction does not touch:
    the title, selectors, priority, and reminder survive untouched, so a
    correction can never silently reset them. The one exception is a
    system-derived 30-minute default whose deadline moved: it recomputes
    against the new deadline instead of lingering stale. Temporal halves
    splice independently — a date-only change keeps the stored clock, a
    time-only change keeps the stored date — with the model's values
    first, deterministic text extraction as backstop, and the stored
    halves last, except that one absolute clock in the correction text
    beats a contradicting model or stored clock. Selection prompts
    never merge; delete/complete corrections only swap the task
    reference.
    """
    from app.ai.datetime_parse import parse_natural_datetime

    stored = {
        key: value
        for key, value in (stored_args or {}).items()
        if not key.startswith("_")
    }
    new = {
        key: value
        for key, value in (new_args or {}).items()
        if value is not None and (not isinstance(value, str) or value.strip())
    }
    if tool_name in ("delete_task", "complete_task"):
        merged = (
            {"task_id": stored["task_id"]} if stored.get("task_id") else {}
        )
        if "task_id" in new:
            return {"task_id": new["task_id"]}
        if "task_name" in new:
            return {"task_name": new["task_name"]}
        if stored.get("task_name"):
            merged["task_name"] = stored["task_name"]
        return merged
    merged = dict(stored)
    for key in ("title", "task_name", "priority"):
        if key in new:
            merged[key] = new[key]
    if "task_id" in new:
        merged["task_id"] = new["task_id"]
        merged.pop("task_name", None)
    elif "task_name" in new:
        merged.pop("task_id", None)
    text = message or ""
    zone = _user_timezone(user)
    stored_date, stored_clock = _split_stored_datetime(stored.get("due_date"), zone)
    if stored.get("due_date_is_all_day"):
        # All-day dues store a 23:59 placeholder; it is not a real clock.
        stored_clock = None
    model_due_raw = new.get("due_date")
    model_date, model_clock = (
        _split_stored_datetime(model_due_raw, zone)
        if isinstance(model_due_raw, str)
        else (None, None)
    )
    tz_name = getattr(user, "last_active_timezone", None) or "Africa/Lagos"
    try:
        parsed = parse_natural_datetime(
            text, tz_name, now, base_date=stored_date
        )
    except (ValueError, TypeError):
        parsed = None
    if _CORRECTION_UNSCHEDULE.search(text):
        merged.pop("due_date", None)
        merged.pop("due_date_is_all_day", None)
    else:
        all_day = bool(_CORRECTION_ALL_DAY.search(text))
        target_date = model_date
        if target_date is None and parsed is not None and parsed.has_date:
            target_date = parsed.value.date()
        if target_date is None:
            target_date = stored_date
        try:
            due_clocks = {
                (hour, minute)
                for hour, minute, in_remind in _clock_mentions(text)
                if not in_remind
            }
        except ActionValidationError:
            due_clocks = set()
        if all_day:
            target_clock = None
        elif len(due_clocks) == 1:
            # One absolute clock in the correction text is truth: it beats
            # a contradicting model value and a stale stored clock alike.
            # (Dates keep model-first: the parser cannot read modifiers
            # like "next Friday", but clocks have no modifiers.)
            hour, minute = next(iter(due_clocks))
            target_clock = time(hour, minute)
        elif model_clock is not None:
            target_clock = model_clock
        else:
            # A date-only change keeps the stored clock; without one,
            # date-only stands.
            target_clock = stored_clock
        if target_date is None:
            # Time cues without any date stay unresolved: omitting due_date
            # lets validation ask for the date instead of guessing one.
            merged.pop("due_date", None)
            merged.pop("due_date_is_all_day", None)
        elif target_clock is None:
            merged["due_date"] = target_date.isoformat()
            merged["due_date_is_all_day"] = True
        else:
            merged["due_date"] = datetime.combine(
                target_date, target_clock
            ).isoformat()
            merged.pop("due_date_is_all_day", None)
    if _REMINDER_DECLINE_CUE.search(text.replace("\u2019", "'")):
        merged.pop("reminder_time", None)
    else:
        try:
            mentions = _clock_mentions(text)
        except ActionValidationError:
            mentions = []
        reminder_targeted = any(in_remind for _, _, in_remind in mentions)
        if "reminder_time" in new:
            merged["reminder_time"] = new["reminder_time"]
        elif reminder_targeted:
            # One remind-clause clock anchors to the (possibly just
            # moved) deadline's date; anything ambiguous keeps stored.
            remind_clocks = {
                (hour, minute)
                for hour, minute, in_remind in mentions
                if in_remind
            }
            merged_due_date, _ = _split_stored_datetime(
                merged.get("due_date"), zone
            )
            anchor = merged_due_date or stored_date
            if len(remind_clocks) == 1 and anchor is not None:
                hour, minute = next(iter(remind_clocks))
                merged["reminder_time"] = datetime.combine(
                    anchor, time(hour, minute)
                ).isoformat()
        elif _stored_reminder_is_stale_default(
            stored, merged.get("due_date"), original_message, user
        ):
            # A system-derived default recomputes against the new
            # deadline during validation; anything user-chosen stands.
            merged.pop("reminder_time", None)
        # Otherwise the stored reminder (or its absence) stands: a
        # correction that never mentions reminders keeps them verbatim.
    return merged


# Reference-only task mentions ("it", "that task", "the first one").
# These carry no title words, so fuzzy matching cannot resolve them;
# the server resolves them against conversation context and the open
# list instead of depending on the model recalling a title.
_PRONOUN_PHRASES = frozenset({
    "it",
    "that",
    "this",
    "that task",
    "this task",
    "the task",
    "previous task",
    "the previous task",
})
_ORDINAL_WORDS = {
    "first": 1,
    "second": 2,
    "third": 3,
    "fourth": 4,
    "fifth": 5,
}
_ORDINAL_PHRASES = frozenset(
    [word for word in _ORDINAL_WORDS]
    + [f"{word} one" for word in _ORDINAL_WORDS]
    + [f"the {word} one" for word in _ORDINAL_WORDS]
    + ["last one", "the last one"]
)
_REFERENCE_NUMBER = re.compile(r"^(?:number\s+)?(\d{1,2})$")
_REFERENCE_SCAN_TURNS = 10
_REFERENCE_OPEN_LIMIT = 50


def _normalized_reference(task_name: object) -> str | None:
    """The reference phrase when task_name is ONLY a reference, else None."""
    if not isinstance(task_name, str):
        return None
    phrase = " ".join(re.findall(r"[a-z0-9]+", task_name.casefold()))
    if not phrase:
        return None
    if phrase in _PRONOUN_PHRASES or phrase in _ORDINAL_PHRASES:
        return phrase
    if _REFERENCE_NUMBER.fullmatch(phrase):
        return phrase
    return None


def _candidate_display(tasks: list, user: User) -> list[dict]:
    return [
        {
            "title": task.title,
            "status": task.status.name.lower(),
            "deadline": (
                _format_user_datetime(
                    task.due_date,
                    user,
                    date_only=bool(
                        getattr(task, "due_date_is_all_day", False)
                    ),
                )
                if task.due_date
                else None
            ),
        }
        for task in tasks[:5]
    ]


async def _recent_conversation_task_ids(
    db: AsyncSession, user_id: uuid.UUID, conversation_id: uuid.UUID
) -> list[str]:
    """Task IDs linked from this conversation's turns, newest first.

    Resolved outcomes (created/updated/completed/cancelled) and staged
    arguments both count: a proposal, a selection answer, and an execution
    all make their task the current referent. Selection prompts carry no
    single task and contribute nothing.
    """
    turns = (
        await db.execute(
            select(AIInteraction)
            .where(
                AIInteraction.user_id == user_id,
                AIInteraction.conversation_id == conversation_id,
            )
            .order_by(AIInteraction.created_at.desc(), AIInteraction.id.desc())
            .limit(_REFERENCE_SCAN_TURNS)
        )
    ).scalars().all()
    action_ids: list = []
    for turn in turns:
        for ref in (
            getattr(turn, "resolved_action_id", None),
            getattr(turn, "pending_action_id", None),
        ):
            if ref is not None and ref not in action_ids:
                action_ids.append(ref)
    if not action_ids:
        return []
    rows = (
        await db.execute(
            select(PendingAction).where(
                PendingAction.id.in_(action_ids),
                PendingAction.user_id == user_id,
            )
        )
    ).scalars().all()
    by_id = {row.id: row for row in rows}
    ordered: list[str] = []
    for ref in action_ids:
        row = by_id.get(ref)
        if row is None:
            continue
        outcome = row.outcome or {}
        arguments = row.arguments or {}
        for candidate in (
            outcome.get("task_id"),
            arguments.get("task_id"),
        ):
            if (
                isinstance(candidate, str)
                and candidate
                and candidate not in ordered
            ):
                ordered.append(candidate)
    return ordered


async def _open_tasks_in_list_order(
    db: AsyncSession, user_id: uuid.UUID
) -> list:
    """Open tasks in the app's list order (due date, then newest)."""
    return list(
        (
            await db.execute(
                select(Task)
                .where(
                    Task.user_id == user_id,
                    Task.is_deleted.is_(False),
                    Task.status.in_(
                        [StatusEnum.pending, StatusEnum.in_progress]
                    ),
                )
                .order_by(Task.due_date.asc().nulls_last(), Task.created_at.desc())
                .limit(_REFERENCE_OPEN_LIMIT)
            )
        ).scalars().all()
    )


async def _resolve_reference(
    db: AsyncSession,
    user: User,
    phrase: str,
    conversation_id: uuid.UUID | None,
    *,
    for_update: bool = False,
) -> tuple[object | None, dict | None]:
    """Resolve "it" / "the first one" without fuzzy title matching.

    Pronouns use the conversation tracker: the newest linked task that is
    still owned and not deleted. Completed or cancelled referents are
    returned as-is so the modifiable gate explains them instead of silently
    switching to an older, unrelated task. Ordinals index the open list in
    app order; anything out of range, or a pronoun with no tracked task and
    several open tasks, becomes an explicit numbered choice.
    """
    ordinal: int | None = None
    if phrase in _ORDINAL_WORDS:
        ordinal = _ORDINAL_WORDS[phrase]
    elif phrase in ("last one", "the last one"):
        ordinal = -1
    else:
        for word, number in _ORDINAL_WORDS.items():
            if phrase in (f"{word} one", f"the {word} one"):
                ordinal = number
                break
        if ordinal is None:
            numbered = _REFERENCE_NUMBER.fullmatch(phrase)
            if numbered:
                ordinal = int(numbered.group(1))
    if ordinal is not None:
        open_tasks = await _open_tasks_in_list_order(db, user.id)
        if not open_tasks:
            return None, {"status": "not_found"}
        index = len(open_tasks) - 1 if ordinal == -1 else ordinal - 1
        if 0 <= index < len(open_tasks):
            return open_tasks[index], None
        return None, {
            "status": "ambiguous",
            "candidates": _candidate_display(open_tasks, user),
            "_candidate_tasks": list(open_tasks[:5]),
        }
    if conversation_id is not None:
        for candidate in await _recent_conversation_task_ids(
            db, user.id, conversation_id
        ):
            try:
                task_uuid = uuid.UUID(candidate)
            except (TypeError, ValueError, AttributeError):
                continue
            task = await task_service.get_task_by_id(
                db, task_uuid, user.id, for_update=for_update
            )
            if task is None or getattr(task, "is_deleted", False):
                return None, {"status": "not_found"}
            return task, None
    open_tasks = await _open_tasks_in_list_order(db, user.id)
    if len(open_tasks) == 1:
        return open_tasks[0], None
    if len(open_tasks) > 1:
        return None, {
            "status": "ambiguous",
            "candidates": _candidate_display(open_tasks, user),
            "_candidate_tasks": list(open_tasks[:5]),
        }
    return None, {"status": "not_found"}


async def _resolve_task(
    db: AsyncSession,
    user: User,
    arguments: dict,
    *,
    open_only: bool,
    for_update: bool = False,
    conversation_id: uuid.UUID | None = None,
) -> tuple[object | None, dict | None]:
    task_id = arguments.get("task_id")
    task_name = arguments.get("task_name")
    if task_id is not None:
        return (
            await task_service.get_task_by_id(
                db, _parse_task_id(task_id), user.id, for_update=for_update
            ),
            None,
        )
    if not isinstance(task_name, str) or not task_name.strip():
        raise ActionValidationError(
            "missing_detail", "Please identify the task by its name"
        )
    reference = _normalized_reference(task_name)
    if reference is not None:
        return await _resolve_reference(
            db, user, reference, conversation_id, for_update=for_update
        )
    matches = await find_tasks_by_name(
        db, user.id, task_name, open_only=open_only, for_update=for_update
    )
    if not matches:
        return None, {"status": "not_found"}
    if len(matches) > 1:
        return None, {
            "status": "ambiguous",
            "candidates": _candidate_display(matches, user),
            "_candidate_tasks": list(matches[:5]),
        }
    return matches[0], None


_AMPM_MENTION = re.compile(
    r"\b(?:at|by)?\s*(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)\b", re.I
)
_H24_MENTION = re.compile(
    r"\b(?:at|by)\s+([01]?\d|2[0-3]):([0-5]\d)\b(?!\s*[ap]\.?m\.?\b)", re.I
)
# Midnight/midday only count in a time context ("at midnight", "midnight on
# Dec 15") so task names like "midnight oil" never become phantom times.
_MIDNIGHT_MENTION = re.compile(
    r"\b(?:at|by|around|before|after|until|till|for)\s+midnight\b"
    r"|\bmidnight\s+on\b",
    re.I,
)
_MIDDAY_MENTION = re.compile(
    r"\b(?:at|by|around|before|after|until|till|for)\s+(midday|noon)\b"
    r"|\b(midday|noon)\s+on\b",
    re.I,
)
_REMIND_CLAUSE = re.compile(
    r"\bremind\w*|notif\w*|alert\w*|heads?-?up\b", re.I
)


def _clock_mentions(message: str) -> list[tuple[int, int, bool]]:
    """Every clock mention as (hour, minute, in_reminder_clause).

    A mention belongs to the reminder when its clause (split on sentence
    breaks) talks about reminding, so "bed at midnight. Remind me at 11:30
    PM" attributes midnight to the deadline and 11:30 PM to the reminder.
    """
    mentions: list[tuple[int, int, bool]] = []
    for clause in re.split(r"[.!?;\n]+|\bbut\b", message or ""):
        in_remind = bool(_REMIND_CLAUSE.search(clause))
        for found in _AMPM_MENTION.finditer(clause):
            hour = int(found.group(1))
            minute = int(found.group(2) or 0)
            meridiem = found.group(3).lower().replace(".", "")
            if not 1 <= hour <= 12 or minute > 59:
                raise ActionValidationError(
                    "invalid_deadline", "The requested time is invalid"
                )
            mentions.append(
                ((hour % 12) + (12 if meridiem == "pm" else 0), minute, in_remind)
            )
        for found in _H24_MENTION.finditer(clause):
            mentions.append(
                (int(found.group(1)), int(found.group(2)), in_remind)
            )
        for _ in _MIDNIGHT_MENTION.finditer(clause):
            mentions.append((0, 0, in_remind))
        for _ in _MIDDAY_MENTION.finditer(clause):
            mentions.append((12, 0, in_remind))
    return mentions


def _validate_requested_clock(raw: object, user: User, message: str | None) -> None:
    if not message:
        return
    mentions = _clock_mentions(message)
    if not mentions:
        if isinstance(raw, str) and len(raw.strip()) > 10:
            raise ActionValidationError(
                "invalid_deadline",
                "No specific time was requested; use a date-only deadline instead",
            )
        return
    # The deadline matches a non-reminder mention when one exists; a message
    # whose only time sits in a reminder clause ("remind me at 2pm") still
    # anchors the deadline to it, as before.
    pool = [(h, mi) for h, mi, in_remind in mentions if not in_remind]
    if not pool:
        pool = [(h, mi) for h, mi, _ in mentions]
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        # A named time with no date asks for the date (as dates without
        # a due already do) instead of failing outright.
        raise ActionValidationError(
            "ambiguous_datetime",
            "Please specify the calendar date as well as the time",
        )
    parsed = _parse_due_date(raw, user)
    local = parsed.astimezone(_user_timezone(user)) if parsed is not None else None
    if local is None or (local.hour, local.minute) not in pool:
        raise ActionValidationError(
            "invalid_deadline",
            "The proposed date-time does not preserve the time you requested",
        )


def _validate_reminder_matches_request(
    reminder: datetime | None, user: User, message: str | None
) -> None:
    """A model-supplied reminder must match a reminder-clause time, if any.

    Messages without a reminder time ("remind me 30 minutes before", or no
    reminder wording at all) skip this check; the default machinery handles
    those. Staged contracts replay with no message and are honored verbatim.
    """
    if reminder is None or not message:
        return
    targets = [(h, mi) for h, mi, in_remind in _clock_mentions(message) if in_remind]
    if not targets:
        return
    local = reminder.astimezone(_user_timezone(user))
    if (local.hour, local.minute) not in targets:
        raise ActionValidationError(
            "invalid_reminder",
            "The proposed reminder does not match the time you requested",
        )


_DATE_CUE = re.compile(
    r"\b(today|tomorrow|tonight|monday|tuesday|wednesday|thursday|friday|"
    r"saturday|sunday|next week|this week|"
    r"in \d+ (day|week|month)s?|"
    r"january|february|march|april|may|june|july|august|september|october|"
    r"november|december)\b|\b\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?\b|"
    r"\b\d{4}-\d{2}-\d{2}\b",
    re.I,
)
_CLOCK_CUE = re.compile(
    r"\b(?:at|by)\s+\d{1,2}(?::\d{2})?\s*(?:a\.?m\.?|p\.?m\.?)?\b|"
    r"\b\d{1,2}(?::\d{2})\s*(?:a\.?m\.?|p\.?m\.?)\b|"
    r"\b(?:at|by|around|before|after|until|till|for)\s+midnight\b|\bmidnight\s+on\b|"
    r"\b(?:at|by|around|before|after|until|till|for)\s+(?:midday|noon)\b|"
    r"\b(?:midday|noon)\s+on\b",
    re.I,
)


def _validate_requested_date(raw: object, message: str | None) -> None:
    if not message:
        return
    has_date = bool(_DATE_CUE.search(message))
    has_clock = bool(_CLOCK_CUE.search(message))
    has_due_date = raw is not None
    if has_due_date and not has_date:
        raise ActionValidationError(
            "ambiguous_datetime",
            "A calendar date was not specified for this task change",
        )
    if has_clock and not has_date:
        raise ActionValidationError(
            "ambiguous_datetime",
            "Please specify the calendar date as well as the time",
        )
    if has_date and not has_due_date:
        raise ActionValidationError(
            "ambiguous_datetime",
            "The requested calendar date is missing from the proposed task change",
        )


def _echo_clock(message: str, user: User, raw_due: object) -> str | None:
    """The user-facing clock to echo in a date-clarification question.

    Prefers the time actually written in the message; falls back to the
    model's proposed clock (whose date is being questioned, not its time).
    """
    try:
        mentions = _clock_mentions(message)
    except ActionValidationError:
        mentions = []
    pool = [(hour, minute) for hour, minute, in_remind in mentions if not in_remind]
    if not pool:
        pool = [(hour, minute) for hour, minute, _ in mentions]
    if pool:
        hour, minute = pool[0]
        suffix = "AM" if hour < 12 else "PM"
        return f"{hour % 12 or 12}:{minute:02d} {suffix}"
    if isinstance(raw_due, str) and len(raw_due.strip()) > 10:
        try:
            parsed = _parse_due_date(raw_due, user)
        except ActionValidationError:
            return None
        if parsed is not None:
            local = parsed.astimezone(_user_timezone(user))
            suffix = "AM" if local.hour < 12 else "PM"
            return f"{local.hour % 12 or 12}:{local.minute:02d} {suffix}"
    return None


def needs_detail_question(
    tool_name: str, arguments: dict, message: str | None, user: User
) -> str | None:
    """One specific date question when a time was given without a date.

    Returns None unless no date cue is present and a clock can be echoed
    from the message or the model's proposal: anything else is either
    complete or a model fault that must stay an error. The question echoes
    the extracted title/task and clock so the follow-up turn preserves
    them through history, and it matches the detail-follow-up pattern so
    answering re-offers tools.
    """
    if tool_name not in ("create_task", "update_task") or not message:
        return None
    if _DATE_CUE.search(message):
        return None
    # A clock must be echoable from the message or the model's proposal;
    # otherwise there is no partial detail worth preserving.
    clock = _echo_clock(message, user, arguments.get("due_date"))
    if clock is None:
        return None
    if tool_name == "create_task":
        title = arguments.get("title")
        if not isinstance(title, str) or not title.strip():
            return None
        return (
            f'What date should I use for "{title.strip()}"? '
            f"I have the time as {clock}."
        )
    task = arguments.get("task_name")
    label = task.strip() if isinstance(task, str) and task.strip() else "that task"
    return (
        f"What date should I use for that change to {label}? "
        f"I have the time as {clock}."
    )


def _task_is_modifiable(task) -> bool:
    return not getattr(task, "is_deleted", False) and task.status in (
        StatusEnum.pending,
        StatusEnum.in_progress,
    )


def _parse_priority(raw: object, *, default: str | None = None) -> PriorityEnum | None:
    if raw is None and default is not None:
        raw = default
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ActionValidationError(
            "invalid_request", "priority must be low, medium, or high"
        )
    try:
        return PriorityEnum[raw.lower()]
    except KeyError as error:
        raise ActionValidationError(
            "invalid_request", "priority must be low, medium, or high"
        ) from error


def revalidation_arguments(
    tool_name: str, merged: dict | None, user: User
) -> dict:
    """Merged arguments in the shape validate_confirmation_tool accepts.

    Stored safe-arguments carry normalized-only keys (due_date_is_all_day,
    _expected_state) that fresh validation rejects; strip them, preserving
    all-day intent as a date-only due_date first so the validator
    re-derives the same flag.
    """
    cleaned = {
        key: value for key, value in (merged or {}).items()
        if not key.startswith("_")
    }
    if tool_name == "create_task":
        return cleaned
    all_day = cleaned.pop("due_date_is_all_day", None)
    if all_day and isinstance(cleaned.get("due_date"), str):
        local_date, _ = _split_stored_datetime(
            cleaned["due_date"], _user_timezone(user)
        )
        if local_date is not None:
            cleaned["due_date"] = local_date.isoformat()
    return cleaned


def _check_argument_keys(arguments: dict, allowed: set[str]) -> None:
    if not isinstance(arguments, dict):
        raise ActionValidationError(
            "invalid_request", "Tool arguments must be an object"
        )
    unexpected = set(arguments) - allowed
    if unexpected:
        raise ActionValidationError(
            "invalid_request", f"Unexpected tool argument: {sorted(unexpected)[0]}"
        )


def _due_date_snapshot(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


async def validate_confirmation_tool(
    db: AsyncSession,
    user: User,
    tool_name: str,
    arguments: dict,
    *,
    is_pending: bool = False,
    request_message: str | None = None,
    now: datetime | None = None,
    conversation_id: uuid.UUID | None = None,
) -> tuple[dict, str] | dict:
    """Validate a proposed action and recheck task ownership before staging confirmation."""
    now = now or datetime.now(timezone.utc)
    if tool_name == "update_task":
        allowed = {"task_id", "task_name", "due_date", "priority", "reminder_time"}
        if is_pending:
            allowed.update({"_expected_state", "due_date_is_all_day"})
        _check_argument_keys(arguments, allowed)
        if (
            "due_date" not in arguments
            and "priority" not in arguments
            and "reminder_time" not in arguments
        ):
            raise ActionValidationError(
                "missing_detail",
                "update_task requires a due_date, priority, or reminder_time",
            )
        _validate_requested_date(arguments.get("due_date"), request_message)
        task, resolution = await _resolve_task(
            db, user, arguments, open_only=True, for_update=is_pending, conversation_id=conversation_id
        )
        if resolution is not None:
            return resolution
        if task is None or not _task_is_modifiable(task):
            return {"status": "not_found"}
        if is_pending:
            expected = arguments.get("_expected_state")
            actual = {
                "due_date": _due_date_snapshot(task.due_date),
                "due_date_is_all_day": getattr(task, "due_date_is_all_day", None),
                "priority": task.priority.name.lower(),
                "reminder_time": _due_date_snapshot(
                    getattr(task, "reminder_time", None)
                ),
                "status": task.status.name.lower(),
                "title": task.title,
            }
            if expected != actual:
                return {
                    "status": "stale",
                    "reason": "This task changed after the proposal. Ask me to prepare a fresh update.",
                }

        normalized = {"task_id": str(task.id)}
        summary_parts = []
        parsed_due_date: datetime | None = None
        if "due_date" in arguments:
            _validate_requested_clock(
                arguments["due_date"], user, request_message
            )
            due_date = _parse_due_date(arguments["due_date"], user)
            if due_date is None:
                raise ActionValidationError(
                    "invalid_deadline", "due_date cannot be empty"
                )
            parsed_due_date = due_date
            normalized["due_date"] = due_date.isoformat()
            if is_pending:
                all_day = arguments.get("due_date_is_all_day")
                if not isinstance(all_day, bool):
                    raise ActionValidationError(
                        "invalid_deadline", "The pending deadline format is invalid"
                    )
                normalized["due_date_is_all_day"] = all_day
            else:
                normalized["due_date_is_all_day"] = (
                    len(arguments["due_date"].strip()) == 10
                )
            summary_parts.append(
                "set its deadline to "
                + _format_user_datetime(
                    due_date, user, date_only=normalized["due_date_is_all_day"]
                )
            )
        if "priority" in arguments:
            priority = _parse_priority(arguments["priority"])
            if priority is None:
                raise ActionValidationError(
                    "missing_detail", "priority cannot be empty"
                )
            normalized["priority"] = priority.name
            summary_parts.append(f"set its priority to {priority.name}")
        if "reminder_time" in arguments:
            bound = parsed_due_date
            if bound is None and task.due_date is not None:
                bound = task.due_date
                if bound.tzinfo is None:
                    bound = bound.replace(tzinfo=timezone.utc)
            model_reminder = _parse_reminder_time(
                arguments["reminder_time"], user, bound
            )
            if model_reminder is None:
                raise ActionValidationError(
                    "invalid_reminder", "reminder_time cannot be empty"
                )
            if is_pending:
                reminder, reminder_note = model_reminder, None
            else:
                _validate_reminder_matches_request(
                    model_reminder, user, request_message
                )
                due_for_default = parsed_due_date if parsed_due_date is not None else bound
                reminder, reminder_note = _apply_reminder_default(
                    due_for_default, False, model_reminder, request_message, now, user
                )
            if reminder is not None:
                normalized["reminder_time"] = reminder.isoformat()
                summary_parts.append(
                    "set a reminder for "
                    + _format_user_datetime(reminder, user)
                    + _reminder_note_suffix(reminder_note)
                )
            elif reminder_note in ("declined", "too-close"):
                # Dropped deliberately: the key stays out of normalized args
                # so execution verification never compares a missing value.
                summary_parts.append(
                    "left the reminder unset"
                    + _reminder_note_suffix(reminder_note)
                )
        elif (
            not is_pending
            and "due_date" in arguments
            and getattr(task, "reminder_time", None) is None
        ):
            # A deadline change on a reminder-less task earns the default.
            # Updates that leave the deadline alone never invent one.
            reminder, reminder_note = _apply_reminder_default(
                parsed_due_date,
                normalized["due_date_is_all_day"],
                None,
                request_message,
                now,
                user,
            )
            if reminder is not None:
                normalized["reminder_time"] = reminder.isoformat()
                summary_parts.append(
                    "set a reminder for "
                    + _format_user_datetime(reminder, user)
                    + _reminder_note_suffix(reminder_note)
                )
            elif reminder_note in ("declined", "too-close"):
                summary_parts.append(
                    "left the reminder unset"
                    + _reminder_note_suffix(reminder_note)
                )
        if not is_pending:
            normalized["_expected_state"] = {
                "due_date": _due_date_snapshot(task.due_date),
                "due_date_is_all_day": getattr(task, "due_date_is_all_day", None),
                "priority": task.priority.name.lower(),
                "reminder_time": _due_date_snapshot(
                    getattr(task, "reminder_time", None)
                ),
                "status": task.status.name.lower(),
                "title": task.title,
            }
        return normalized, f'Update "{task.title}": {", ".join(summary_parts)}.'

    if tool_name == "delete_task":
        allowed = {"task_id", "task_name"}
        if is_pending:
            allowed.add("_expected_state")
        _check_argument_keys(arguments, allowed)
        task, resolution = await _resolve_task(
            db, user, arguments, open_only=True, for_update=is_pending, conversation_id=conversation_id
        )
        if resolution is not None:
            return resolution
        if task is None or not _task_is_modifiable(task):
            return {"status": "not_found"}
        if is_pending:
            expected = arguments.get("_expected_state")
            actual = {
                "title": task.title,
                "status": task.status.name.lower(),
            }
            if expected != actual:
                return {
                    "status": "stale",
                    "reason": "This task changed after the proposal. Ask me to prepare a fresh cancellation.",
                }
        normalized = {"task_id": str(task.id)}
        if not is_pending:
            normalized["_expected_state"] = {
                "title": task.title,
                "status": task.status.name.lower(),
            }
        return normalized, f'Cancel "{task.title}"?'

    if tool_name == "complete_task":
        allowed = {"task_id", "task_name"}
        if is_pending:
            allowed.add("_expected_state")
        _check_argument_keys(arguments, allowed)
        task, resolution = await _resolve_task(
            db, user, arguments, open_only=True, for_update=is_pending, conversation_id=conversation_id
        )
        if resolution is not None:
            return resolution
        if task is None or not _task_is_modifiable(task):
            return {"status": "not_found"}
        if is_pending:
            expected = arguments.get("_expected_state")
            actual = {
                "title": task.title,
                "status": task.status.name.lower(),
            }
            if expected != actual:
                return {
                    "status": "stale",
                    "reason": "This task changed after the proposal. Ask me to prepare a fresh completion.",
                }
        normalized = {"task_id": str(task.id)}
        if not is_pending:
            normalized["_expected_state"] = {
                "title": task.title,
                "status": task.status.name.lower(),
            }
        return normalized, f'Mark "{task.title}" as completed?'

    if tool_name == "create_task":
        # Only reached when creation is forced through confirmation (untrusted context turn).
        _check_argument_keys(
            arguments,
            {"title", "due_date", "due_date_is_all_day", "priority", "reminder_time"},
        )
        title = arguments.get("title")
        if not isinstance(title, str) or not title.strip() or len(title.strip()) > 300:
            raise ActionValidationError(
                "missing_detail", "title must contain between 1 and 300 characters"
            )
        normalized: dict = {"title": title.strip()}
        summary = f'Add task "{title.strip()}"'
        _validate_requested_clock(
            arguments.get("due_date"), user, request_message
        )
        _validate_requested_date(arguments.get("due_date"), request_message)
        due_date = _parse_due_date(arguments.get("due_date"), user)
        if due_date is not None:
            normalized["due_date"] = due_date.isoformat()
            normalized["due_date_is_all_day"] = (
                len(str(arguments.get("due_date", "")).strip()) == 10
            )
            summary += (
                " due "
                + _format_user_datetime(
                    due_date,
                    user,
                    date_only=normalized["due_date_is_all_day"],
                )
            )
        model_reminder = _parse_reminder_time(
            arguments.get("reminder_time"), user, due_date
        )
        if is_pending:
            # Replaying a staged contract: honor it verbatim, never invent.
            reminder, reminder_note = model_reminder, None
        else:
            _validate_reminder_matches_request(
                model_reminder, user, request_message
            )
            reminder, reminder_note = _apply_reminder_default(
                due_date,
                normalized.get("due_date_is_all_day", False),
                model_reminder,
                request_message,
                now,
                user,
            )
        if reminder is not None:
            normalized["reminder_time"] = reminder.isoformat()
            summary += (
                " with a reminder at "
                + _format_user_datetime(reminder, user)
                + _reminder_note_suffix(reminder_note)
            )
        elif reminder_note in ("declined", "too-close"):
            summary += _reminder_note_suffix(reminder_note)
        priority = _parse_priority(arguments.get("priority"), default="medium")
        normalized["priority"] = priority.name
        return normalized, summary + "?"

    return {"status": "error", "error_code": "invalid_request", "reason": f"Unknown tool: {tool_name}"}


async def execute_tool(
    db: AsyncSession,
    user: User,
    tool_name: str,
    arguments: dict,
    *,
    request_message: str | None = None,
    now: datetime | None = None,
    from_pending: bool = False,
    conversation_id: uuid.UUID | None = None,
) -> dict:
    """Apply a tool mutation without committing; the caller owns the transaction."""
    now = now or datetime.now(timezone.utc)
    if tool_name == "create_task":
        _check_argument_keys(
            arguments,
            {"title", "due_date", "due_date_is_all_day", "priority", "reminder_time"},
        )
        title = arguments.get("title")
        if not isinstance(title, str) or not title.strip() or len(title.strip()) > 300:
            raise ActionValidationError(
                "missing_detail", "title must contain between 1 and 300 characters"
            )
        _validate_requested_clock(arguments.get("due_date"), user, request_message)
        _validate_requested_date(arguments.get("due_date"), request_message)
        due_date = _parse_due_date(arguments.get("due_date"), user)
        model_reminder = _parse_reminder_time(
            arguments.get("reminder_time"), user, due_date
        )
        _validate_reminder_matches_request(model_reminder, user, request_message)
        stored_all_day = arguments.get("due_date_is_all_day")
        if from_pending:
            reminder, reminder_note = model_reminder, None
        else:
            if isinstance(stored_all_day, bool):
                all_day = stored_all_day
            else:
                all_day = (
                    isinstance(arguments.get("due_date"), str)
                    and len(arguments["due_date"].strip()) == 10
                )
            reminder, reminder_note = _apply_reminder_default(
                due_date, all_day, model_reminder, request_message, now, user
            )
        priority = _parse_priority(arguments.get("priority"), default="medium")
        task = await task_service.create_task(
            db,
            TaskCreate(
                title=title.strip(),
                due_date=due_date,
                due_date_is_all_day=(
                    stored_all_day
                    if isinstance(stored_all_day, bool)
                    else (
                        isinstance(arguments.get("due_date"), str)
                        and len(arguments["due_date"].strip()) == 10
                    )
                ),
                reminder_time=reminder,
                priority=priority,
            ),
            user_id=user.id,
            commit=False,
        )
        created_reminder = getattr(task, "reminder_time", None)
        outcome = {
            "status": "created",
            "task_id": str(task.id),
            "title": task.title,
            "reminder_time": (
                created_reminder.isoformat() if created_reminder else None
            ),
            "priority_reminder": bool(
                getattr(task, "priority_reminder", False)
            ),
        }
        if reminder_note:
            outcome["reminder_note"] = reminder_note
        return outcome

    if tool_name == "update_task":
        normalized = await validate_confirmation_tool(
            db,
            user,
            tool_name,
            arguments,
            is_pending=True,
            request_message=request_message,
            now=now,
            conversation_id=conversation_id,
        )
        if isinstance(normalized, dict):
            return normalized
        safe_arguments, _ = normalized
        task_id = _parse_task_id(safe_arguments["task_id"])
        task = await task_service.get_task_by_id(db, task_id, user.id)
        if task is None or not _task_is_modifiable(task):
            return {"status": "error", "error_code": "not_permitted", "reason": "Task not found or not yours"}
        task_data = TaskUpdate(
            **{
                key: value
                for key, value in safe_arguments.items()
                if key not in {"task_id", "_expected_state"}
            }
        )
        updated = await task_service.update_task(
            db, task_id=task.id, user_id=user.id, task_data=task_data, commit=False
        )
        if updated is None:
            return {"status": "error", "error_code": "not_permitted", "reason": "Task not found or not yours"}
        await db.refresh(updated)
        if (
            "due_date" in safe_arguments
            and _due_date_snapshot(updated.due_date)
            != _due_date_snapshot(datetime.fromisoformat(safe_arguments["due_date"]))
        ):
            return {"status": "error", "error_code": "backend_unavailable", "reason": "The updated deadline could not be verified"}
        if (
            "due_date_is_all_day" in safe_arguments
            and updated.due_date_is_all_day != safe_arguments["due_date_is_all_day"]
        ):
            return {"status": "error", "error_code": "backend_unavailable", "reason": "The deadline format could not be verified"}
        if (
            "priority" in safe_arguments
            and updated.priority.name.lower() != safe_arguments["priority"].lower()
        ):
            return {"status": "error", "error_code": "backend_unavailable", "reason": "The updated priority could not be verified"}
        if (
            "reminder_time" in safe_arguments
            and _due_date_snapshot(updated.reminder_time)
            != _due_date_snapshot(
                datetime.fromisoformat(safe_arguments["reminder_time"])
            )
        ):
            return {"status": "error", "error_code": "backend_unavailable", "reason": "The updated reminder could not be verified"}
        updated_reminder = getattr(updated, "reminder_time", None)
        return {
            "status": "updated",
            "task_id": str(updated.id),
            "title": updated.title,
            "reminder_time": (
                updated_reminder.isoformat() if updated_reminder else None
            ),
            "priority_reminder": bool(
                getattr(updated, "priority_reminder", False)
            ),
        }

    if tool_name == "delete_task":
        normalized = await validate_confirmation_tool(
            db, user, tool_name, arguments, is_pending=True,
            conversation_id=conversation_id,
        )
        if isinstance(normalized, dict):
            return normalized
        safe_arguments, _ = normalized
        task_id = _parse_task_id(safe_arguments["task_id"])
        task = await task_service.get_task_by_id(db, task_id, user.id)
        if task is None:
            return {"status": "error", "error_code": "not_permitted", "reason": "Task not found or not yours"}
        cancelled = await task_service.cancel_task(
            db, task_id=task.id, user_id=user.id, commit=False
        )
        if cancelled is None:
            return {"status": "error", "error_code": "not_permitted", "reason": "Task not found or not yours"}
        await db.refresh(cancelled)
        if not cancelled.is_deleted:
            return {"status": "error", "error_code": "backend_unavailable", "reason": "The cancellation could not be verified"}
        return {"status": "cancelled", "task_id": str(cancelled.id), "title": cancelled.title}

    if tool_name == "complete_task":
        normalized = await validate_confirmation_tool(
            db, user, tool_name, arguments, is_pending=True, now=now,
            conversation_id=conversation_id,
        )
        if isinstance(normalized, dict):
            return normalized
        safe_arguments, _ = normalized
        task_id = _parse_task_id(safe_arguments["task_id"])
        task = await task_service.get_task_by_id(db, task_id, user.id)
        if task is None or not _task_is_modifiable(task):
            return {"status": "error", "error_code": "not_permitted", "reason": "Task not found or not yours"}
        completed = await task_service.mark_task_completed(
            db, task_id=task.id, user_id=user.id, commit=False
        )
        if completed is None:
            return {"status": "error", "error_code": "not_permitted", "reason": "Task not found or not yours"}
        await db.refresh(completed)
        if completed.status != StatusEnum.completed or completed.completed_at is None:
            return {"status": "error", "error_code": "backend_unavailable", "reason": "The completion could not be verified"}
        return {"status": "completed", "task_id": str(completed.id), "title": completed.title}

    return {"status": "error", "error_code": "invalid_request", "reason": f"Unknown tool: {tool_name}"}
