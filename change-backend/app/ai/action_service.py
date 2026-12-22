import uuid
import json
import logging
import hashlib
import hmac
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.models import AIInteraction, PendingAction, PendingActionStatus
from app.ai.safe_text import redact_internal_identifiers
from app.ai.tool_executor import (
    AUTO_EXECUTE_TOOLS,
    CONFIRMATION_REQUIRED_TOOLS,
    ERROR_COPY,
    _REMIND_CLAUSE,
    execute_tool,
    find_tasks_by_name,
    merge_correction_arguments,
    needs_detail_question,
    revalidation_arguments,
    validate_confirmation_tool,
)
from app.users.models import User


PENDING_ACTION_TTL = timedelta(minutes=10)
ACTION_REFERENCE_PREFIX = "pa_"
_ACTION_REFERENCE_PATTERN = re.compile(r"^pa_[0-9a-f]{64}$")
SELECT_TASK_TOOL = "select_task"
SELECTION_CANDIDATE_LIMIT = 5
logger = logging.getLogger(__name__)


def _action_fingerprint(tool_name: str, safe_arguments: dict) -> str | None:
    """Stable identity of one staged logical action, or None when it has none.

    Selection prompts carry no single action, so they never fingerprint.
    Snapshots (`_expected_state`) are excluded: two proposals for the same
    change stay identical even if the task moved between them (the stale
    check still guards execution). Titles compare case- and
    whitespace-insensitively so "Call Mum" and "call mum" dedupe.
    """
    if tool_name == SELECT_TASK_TOOL or not isinstance(safe_arguments, dict):
        return None
    if tool_name == "create_task":
        title = safe_arguments.get("title")
        if not isinstance(title, str):
            return None
        identity = {
            "tool": tool_name,
            "title": " ".join(title.split()).casefold(),
            "due_date": safe_arguments.get("due_date"),
            "due_date_is_all_day": safe_arguments.get("due_date_is_all_day"),
            "reminder_time": safe_arguments.get("reminder_time"),
            "priority": safe_arguments.get("priority"),
        }
    elif tool_name in CONFIRMATION_REQUIRED_TOOLS:
        task_id = safe_arguments.get("task_id")
        if not isinstance(task_id, str):
            return None
        identity = {"tool": tool_name, "task_id": task_id}
        for key in sorted(safe_arguments):
            if key in ("task_id", "_expected_state"):
                continue
            identity[key] = safe_arguments[key]
    else:
        return None
    canonical = json.dumps(identity, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


async def _find_open_fingerprint(
    db: AsyncSession,
    user_id: uuid.UUID,
    conversation_id: uuid.UUID,
    fingerprint: str,
) -> PendingAction | None:
    """The still-open proposal with this fingerprint in this conversation.

    Resolved and expired rows never match, so two genuinely separate tasks
    with identical details — proposed at different times or in different
    conversations — always stage normally.
    """
    result = await db.execute(
        select(PendingAction).where(
            PendingAction.user_id == user_id,
            PendingAction.conversation_id == conversation_id,
            PendingAction.action_fingerprint == fingerprint,
            PendingAction.status == PendingActionStatus.PENDING.value,
            PendingAction.expires_at > datetime.now(timezone.utc),
        )
    )
    return result.scalar_one_or_none()


def opaque_action_reference(user_id: uuid.UUID, pending_id: uuid.UUID) -> str:
    digest = hashlib.sha256(f"{user_id}:{pending_id}".encode()).hexdigest()
    return f"{ACTION_REFERENCE_PREFIX}{digest}"


async def resolve_action_reference(
    db: AsyncSession, user: User, reference: str
) -> uuid.UUID | None:
    if not _ACTION_REFERENCE_PATTERN.fullmatch(reference):
        return None
    result = await db.execute(
        select(PendingAction.id)
        .where(
            PendingAction.user_id == user.id,
            PendingAction.created_at >= datetime.now(timezone.utc) - timedelta(days=30),
        )
        .order_by(PendingAction.created_at.desc())
        .limit(500)
    )
    for pending_id in result.scalars().all():
        if hmac.compare_digest(reference, opaque_action_reference(user.id, pending_id)):
            return pending_id
    return None


def _draft_request(
    user: User,
    tool_name: str,
    arguments: dict,
    request_message: str | None,
    error: ValueError,
) -> tuple[list[str], dict, str] | None:
    """Draft terms when a failure is really a missing detail, else None.

    A missing date or reminder time is missing information, not a
    failure: the extracted values persist in a draft so the follow-up
    completes the same proposal instead of forcing a repeat.
    """
    if getattr(error, "code", None) == "ambiguous_datetime":
        question = needs_detail_question(
            tool_name,
            arguments if isinstance(arguments, dict) else {},
            request_message,
            user,
        )
        if question is None:
            return None
        partial = {
            key: value
            for key, value in (arguments or {}).items()
            if key in ("title", "task_id", "task_name", "priority", "reminder_time")
        }
        if isinstance((arguments or {}).get("due_date"), str):
            partial["_proposed_due"] = arguments["due_date"]
        return ["due_date"], partial, question
    if getattr(error, "code", None) in ("invalid_reminder", "reminder_after_deadline"):
        if not request_message or not _REMIND_CLAUSE.search(request_message):
            return None
        partial = {
            key: value
            for key, value in (arguments or {}).items()
            if key
            in ("title", "task_id", "task_name", "priority", "due_date", "due_date_is_all_day")
        }
        if tool_name == "create_task" and not partial.get("title"):
            return None
        return (
            ["reminder_time"],
            partial,
            "Please say when I should remind you.",
        )
    return None


def _error_outcome(
    user: User,
    tool_name: str,
    arguments: dict,
    request_message: str | None,
    error: ValueError,
) -> dict:
    return {
        "status": "error",
        "error_code": getattr(error, "code", "invalid_request"),
        "reason": str(error),
    }


async def _error_or_draft_outcome(
    db: AsyncSession,
    user: User,
    conversation_id: uuid.UUID,
    tool_name: str,
    arguments: dict,
    request_message: str | None,
    error: ValueError,
) -> dict:
    terms = _draft_request(user, tool_name, arguments, request_message, error)
    if terms is None:
        return _error_outcome(user, tool_name, arguments, request_message, error)
    missing, partial, question = terms
    draft = await stage_draft_action(
        db,
        user,
        conversation_id,
        tool_name=tool_name,
        partial_args=partial,
        missing=missing,
        question=question,
        request_message=request_message,
    )
    return {
        "status": "needs_detail",
        "question": question,
        "kind": tool_name,
        "_draft_action_id": str(draft.id),
    }


async def handle_tool_call(
    db: AsyncSession,
    user: User,
    conversation_id: uuid.UUID,
    tool_name: str,
    arguments: dict,
    *,
    eligible: bool = False,
    force_confirmation: bool = False,
    request_message: str | None = None,
) -> dict:
    """Run one model-proposed tool call.

    `force_confirmation` stages even auto-execute tools (create_task) as pending actions.
    It is set whenever untrusted context was supplied to the model.
    """
    if not eligible or tool_name not in AUTO_EXECUTE_TOOLS | CONFIRMATION_REQUIRED_TOOLS:
        return {"status": "error", "error_code": "not_permitted", "reason": "Action is not available for this request"}

    if tool_name in CONFIRMATION_REQUIRED_TOOLS or (
        force_confirmation and tool_name in AUTO_EXECUTE_TOOLS
    ):
        try:
            validated = await validate_confirmation_tool(
                db,
                user,
                tool_name,
                arguments,
                request_message=request_message,
                conversation_id=conversation_id,
            )
        except ValueError as error:
            return await _error_or_draft_outcome(
                db, user, conversation_id, tool_name, arguments,
                request_message, error,
            )
        if isinstance(validated, dict):
            if validated.get("status") == "ambiguous":
                return await _stage_selection(
                    db,
                    user,
                    conversation_id,
                    original_tool=tool_name,
                    original_args=arguments if isinstance(arguments, dict) else {},
                    request_message=request_message,
                    pre_resolved=validated.get("_candidate_tasks"),
                )
            return validated
        safe_arguments, summary = validated
        fingerprint = _action_fingerprint(tool_name, safe_arguments)
        if fingerprint is not None:
            # A repeated submission of the same open proposal (retry, double
            # tap, different request key) reuses it instead of staging a
            # twin the user could confirm twice.
            existing = await _find_open_fingerprint(
                db, user.id, conversation_id, fingerprint
            )
            if existing is not None:
                return {
                    "status": "awaiting_confirmation",
                    "pending_action_id": str(existing.id),
                    "summary": existing.summary,
                    "kind": tool_name,
                }
        try:
            pending = await stage_pending_action(
                db, user, conversation_id, tool_name, safe_arguments, summary
            )
        except IntegrityError:
            # Lost a concurrent identical staging: the winner holds the open
            # row, so roll back only this flush and return it. The rollback
            # is safe here because the caller has nothing else pending yet —
            # the interaction row is added after this returns.
            await db.rollback()
            existing = await _find_open_fingerprint(
                db, user.id, conversation_id, fingerprint or ""
            )
            if existing is None:
                raise
            return {
                "status": "awaiting_confirmation",
                "pending_action_id": str(existing.id),
                "summary": existing.summary,
                "kind": tool_name,
            }
        return {
            "status": "awaiting_confirmation",
            "pending_action_id": str(pending.id),
            "summary": pending.summary,
            "kind": tool_name,
        }

    try:
        outcome = await execute_tool(
            db, user, tool_name, arguments, request_message=request_message,
            conversation_id=conversation_id,
        )
    except ValueError as error:
        return await _error_or_draft_outcome(
            db, user, conversation_id, tool_name, arguments,
            request_message, error,
        )
    return outcome


async def stage_pending_action(
    db: AsyncSession,
    user: User,
    conversation_id: uuid.UUID,
    tool_name: str,
    safe_arguments: dict,
    summary: str,
) -> PendingAction:
    """Persist a pending proposal; the caller commits with its interaction."""
    pending = PendingAction(
        user_id=user.id,
        conversation_id=conversation_id,
        tool_name=tool_name,
        summary=summary,
        arguments=safe_arguments,
        action_fingerprint=_action_fingerprint(tool_name, safe_arguments),
        status=PendingActionStatus.PENDING.value,
        expires_at=datetime.now(timezone.utc) + PENDING_ACTION_TTL,
    )
    db.add(pending)
    await db.flush()
    return pending


async def expire_pending_action(db: AsyncSession, pending: PendingAction) -> None:
    """Mark a proposal expired; the caller commits with its interaction."""
    pending.status = PendingActionStatus.EXPIRED.value
    pending.outcome = {"status": "expired"}
    await db.flush()


async def stage_draft_action(
    db: AsyncSession,
    user: User,
    conversation_id: uuid.UUID,
    *,
    tool_name: str,
    partial_args: dict,
    missing: list[str],
    question: str,
    request_message: str | None,
) -> PendingAction:
    """Persist a clarification draft; the caller commits with its interaction.

    Drafts hold everything extracted so far plus the exact missing field,
    so a short answer ("2 pm tomorrow") can complete them. Drafts carry
    no fingerprint and status CLARIFYING, which no execution path
    accepts: only completion promotes to PENDING, only cancellation ends
    them early.
    """
    draft = PendingAction(
        user_id=user.id,
        conversation_id=conversation_id,
        tool_name=tool_name,
        summary=question[:300],
        arguments={
            **partial_args,
            "_missing": list(missing),
            "_request_message": request_message,
            "_question": question,
        },
        action_fingerprint=None,
        status=PendingActionStatus.CLARIFYING.value,
        expires_at=datetime.now(timezone.utc) + PENDING_ACTION_TTL,
    )
    db.add(draft)
    await db.flush()
    return draft


async def cancel_draft_action(
    db: AsyncSession, user: User, draft_id: uuid.UUID, *, commit: bool = True
) -> dict:
    """Drop a draft; never executes. Cancellation is terminal and distinct."""
    pending = (
        await db.execute(
            select(PendingAction)
            .where(
                PendingAction.id == draft_id,
                PendingAction.user_id == user.id,
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if pending is None:
        return {"status": "error", "error_code": "not_permitted", "retryable": False}
    if pending.status != PendingActionStatus.CLARIFYING.value:
        return {"status": pending.status, "already_resolved": True}
    pending.status = PendingActionStatus.CANCELLED.value
    pending.outcome = {"status": "cancelled", "scope": "draft"}
    await db.flush()
    if commit:
        await db.commit()
    # "rejected" reuses the honest nothing-changed wording: a draft was
    # never confirmable, so dropping it changed nothing. The row keeps
    # the distinct CANCELLED status; resolved_action_status="cancelled"
    # is recorded by the caller.
    return {
        "status": "rejected",
        "pending_action_id": str(pending.id),
        "title": (pending.arguments or {}).get("title"),
    }


async def complete_draft_action(
    db: AsyncSession,
    user: User,
    draft_id: uuid.UUID,
    detail_message: str,
    *,
    now: datetime | None = None,
    commit: bool = True,
) -> dict:
    """Apply a short answer to a draft and promote it to a ready proposal.

    The missing field resolves deterministically (never by model
    recall); the merged call re-validates fully, so completion cannot
    smuggle in an unchecked value. Returns an awaiting_confirmation
    outcome, a needs_detail re-prompt when the answer still lacks the
    field, or an expired outcome for stale drafts.
    """
    from app.ai.datetime_parse import parse_natural_datetime

    now = now or datetime.now(timezone.utc)
    tz_name = getattr(user, "last_active_timezone", None) or "Africa/Lagos"
    pending = (
        await db.execute(
            select(PendingAction)
            .where(
                PendingAction.id == draft_id,
                PendingAction.user_id == user.id,
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if pending is None:
        return {"status": "error", "error_code": "not_permitted", "retryable": False}
    if pending.status != PendingActionStatus.CLARIFYING.value:
        return {"status": pending.status, "already_resolved": True}
    if pending.expires_at is not None and pending.expires_at <= now:
        await expire_pending_action(db, pending)
        if commit:
            await db.commit()
        return {"status": "expired"}
    stored = pending.arguments or {}
    missing = list(stored.get("_missing") or [])
    if not missing:
        return {"status": "error", "error_code": "invalid_request", "retryable": False}
    merged = {
        key: value for key, value in stored.items() if not key.startswith("_")
    }
    combined_message = " ".join(
        part
        for part in (stored.get("_request_message"), detail_message)
        if part
    )
    field = missing[0]
    if field == "due_date":
        parsed = parse_natural_datetime(detail_message, tz_name, now)
        if not parsed.has_date:
            return {
                "status": "needs_detail",
                "question": stored.get("_question")
                or "What date should I use for that?",
                "kind": pending.tool_name,
                "_draft_action_id": str(pending.id),
            }
        clock_source = stored.get("_proposed_due") or merged.get("due_date")
        if parsed.has_time:
            merged["due_date"] = parsed.value.isoformat()
        elif isinstance(clock_source, str) and len(clock_source.strip()) > 10:
            try:
                clock = datetime.fromisoformat(clock_source.strip()[:19])
            except ValueError:
                return {
                    "status": "needs_detail",
                    "question": stored.get("_question")
                    or "What date should I use for that?",
                    "kind": pending.tool_name,
                    "_draft_action_id": str(pending.id),
                }
            merged["due_date"] = parsed.value.replace(
                hour=clock.hour, minute=clock.minute
            ).isoformat()
        else:
            combined_parsed = parse_natural_datetime(
                combined_message, tz_name, now
            )
            if combined_parsed.has_time and (
                combined_parsed.value.date() == parsed.value.date()
            ):
                # The answer named the date; the clock comes from the
                # original request ("I have the time as 2:00 PM").
                merged["due_date"] = combined_parsed.value.isoformat()
            else:
                merged["due_date"] = parsed.value.date().isoformat()
                merged["due_date_is_all_day"] = True
    elif field == "reminder_time":
        due_raw = merged.get("due_date")
        due_date = None
        if isinstance(due_raw, str):
            try:
                due_date = datetime.fromisoformat(due_raw.replace("Z", "+00:00"))
            except ValueError:
                due_date = None
        base = due_date.date() if due_date is not None else None
        parsed = parse_natural_datetime(
            detail_message, tz_name, now, base_date=base
        )
        if not parsed.has_time:
            return {
                "status": "needs_detail",
                "question": stored.get("_question")
                or "Please say when I should remind you.",
                "kind": pending.tool_name,
                "_draft_action_id": str(pending.id),
            }
        merged["reminder_time"] = parsed.value.isoformat()
    else:
        return {"status": "error", "error_code": "invalid_request", "retryable": False}
    merged = revalidation_arguments(pending.tool_name, merged, user)
    try:
        validated = await validate_confirmation_tool(
            db,
            user,
            pending.tool_name,
            merged,
            request_message=combined_message,
            now=now,
            conversation_id=pending.conversation_id,
        )
    except ValueError as error:
        return {
            "status": "error",
            "error_code": getattr(error, "code", "invalid_request"),
            "reason": str(error),
        }
    if isinstance(validated, dict):
        if validated.get("status") == "ambiguous":
            return await _stage_selection(
                db,
                user,
                pending.conversation_id,
                original_tool=pending.tool_name,
                original_args=merged,
                request_message=combined_message,
                pre_resolved=validated.get("_candidate_tasks"),
            )
        return validated
    safe_arguments, summary = validated
    fingerprint = _action_fingerprint(pending.tool_name, safe_arguments)
    twin = await _find_open_fingerprint(
        db, user.id, pending.conversation_id, fingerprint
    )
    if twin is not None and twin.id != pending.id:
        pending.status = PendingActionStatus.SUPERSEDED.value
        pending.outcome = {
            "status": PendingActionStatus.SUPERSEDED.value,
            "reason": "superseded: identical proposal already open",
        }
        await db.flush()
        if commit:
            await db.commit()
        return {
            "status": "awaiting_confirmation",
            "pending_action_id": str(twin.id),
            "summary": twin.summary,
            "kind": pending.tool_name,
        }
    pending.status = PendingActionStatus.PENDING.value
    pending.arguments = safe_arguments
    pending.summary = summary
    pending.action_fingerprint = fingerprint
    pending.expires_at = now + PENDING_ACTION_TTL
    pending.outcome = None
    await db.flush()
    if commit:
        await db.commit()
    return {
        "status": "awaiting_confirmation",
        "pending_action_id": str(pending.id),
        "summary": summary,
        "kind": pending.tool_name,
    }


async def apply_correction(
    db: AsyncSession,
    user: User,
    pending_id: uuid.UUID,
    tool_name: str,
    arguments: dict,
    correction_message: str | None,
    *,
    now: datetime | None = None,
) -> dict | None:
    """Merge one correction into the open proposal, or None to stage fresh.

    None means there is nothing to merge into — a missing, resolved,
    expired, or foreign row, a tool switch, or a selection prompt — and
    the caller then stages the correction as a new proposal through the
    normal path. Otherwise the merged arguments re-validate fully and
    stage a replacement; the caller supersedes the old row, unless the
    merge was a no-op returning the same row. A correction that fails
    validation never corrupts the visible proposal: it returns
    needs_detail or error, and the old proposal stays live.
    """
    now = now or datetime.now(timezone.utc)
    if tool_name == SELECT_TASK_TOOL:
        return None
    pending = (
        await db.execute(
            select(PendingAction)
            .where(
                PendingAction.id == pending_id,
                PendingAction.user_id == user.id,
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if (
        pending is None
        or pending.tool_name != tool_name
        or pending.status != PendingActionStatus.PENDING.value
        or (pending.expires_at is not None and pending.expires_at <= now)
    ):
        return None
    staging_question = (
        await db.execute(
            select(AIInteraction.question)
            .where(
                AIInteraction.user_id == user.id,
                AIInteraction.conversation_id == pending.conversation_id,
                AIInteraction.pending_action_id == pending.id,
            )
            .order_by(AIInteraction.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    # The original request keeps carried fields honest: cue validation
    # and the explicit-reminder rule read the combined text, so a stored
    # value the correction never mentions still validates.
    combined_message = " ".join(
        part for part in (staging_question, correction_message) if part
    )
    merged = merge_correction_arguments(
        pending.arguments,
        arguments if isinstance(arguments, dict) else {},
        correction_message or "",
        user,
        tool_name,
        now=now,
        original_message=staging_question,
    )
    revalid = revalidation_arguments(tool_name, merged, user)
    try:
        validated = await validate_confirmation_tool(
            db,
            user,
            tool_name,
            revalid,
            request_message=combined_message or None,
            now=now,
            conversation_id=pending.conversation_id,
        )
    except ValueError as error:
        terms = _draft_request(
            user, tool_name, revalid, combined_message or None, error
        )
        if terms is None:
            return _error_outcome(
                user, tool_name, revalid, combined_message or None, error
            )
        _, _, question = terms
        # No draft: the live proposal stays the anchor, and the service
        # threads this question into its keep-the-old-proposal reply.
        return {"status": "needs_detail", "question": question, "kind": tool_name}
    if isinstance(validated, dict):
        if validated.get("status") == "ambiguous":
            return await _stage_selection(
                db,
                user,
                pending.conversation_id,
                original_tool=tool_name,
                original_args=revalid,
                request_message=combined_message or None,
                pre_resolved=validated.get("_candidate_tasks"),
            )
        return validated
    safe_arguments, summary = validated
    fingerprint = _action_fingerprint(tool_name, safe_arguments)
    if fingerprint is not None and fingerprint == pending.action_fingerprint:
        return {
            "status": "awaiting_confirmation",
            "pending_action_id": str(pending.id),
            "summary": pending.summary,
            "kind": tool_name,
        }
    if fingerprint is not None:
        twin = await _find_open_fingerprint(
            db, user.id, pending.conversation_id, fingerprint
        )
        if twin is not None and twin.id != pending.id:
            return {
                "status": "awaiting_confirmation",
                "pending_action_id": str(twin.id),
                "summary": twin.summary,
                "kind": tool_name,
            }
    try:
        replacement = await stage_pending_action(
            db, user, pending.conversation_id, tool_name, safe_arguments, summary
        )
    except IntegrityError:
        # Lost a concurrent identical staging: the winner holds the open
        # row, so roll back only this flush and return it.
        await db.rollback()
        twin = await _find_open_fingerprint(
            db, user.id, pending.conversation_id, fingerprint or ""
        )
        if twin is None or twin.id == pending.id:
            raise
        return {
            "status": "awaiting_confirmation",
            "pending_action_id": str(twin.id),
            "summary": twin.summary,
            "kind": tool_name,
        }
    return {
        "status": "awaiting_confirmation",
        "pending_action_id": str(replacement.id),
        "summary": replacement.summary,
        "kind": tool_name,
    }


async def _stage_selection(
    db: AsyncSession,
    user: User,
    conversation_id: uuid.UUID,
    *,
    original_tool: str,
    original_args: dict,
    request_message: str | None,
    pre_resolved: list | None = None,
) -> dict:
    """Persist a task-number choice instead of silently picking a task.

    Task IDs are re-resolved server-side here so the validator's public
    candidate shape stays ID-free; the numbered message is built from the
    same rows that are persisted, so prose and stored order always agree.
    Reference-based ambiguity (pronouns, out-of-range ordinals) arrives
    with pre-resolved rows, since no title exists to search for.
    """
    if pre_resolved is not None:
        matches = list(pre_resolved)
    else:
        task_name = original_args.get("task_name")
        matches = (
            await find_tasks_by_name(db, user.id, task_name, open_only=True)
            if isinstance(task_name, str) and task_name.strip()
            else []
        )
    if len(matches) == 1:
        try:
            validated = await validate_confirmation_tool(
                db,
                user,
                original_tool,
                {**original_args, "task_id": str(matches[0].id)},
                request_message=request_message,
            )
        except ValueError as error:
            return {
                "status": "error",
                "error_code": getattr(error, "code", "invalid_request"),
                "reason": str(error),
            }
        if isinstance(validated, dict):
            return validated
        safe_arguments, summary = validated
        pending = await stage_pending_action(
            db, user, conversation_id, original_tool, safe_arguments, summary
        )
        return {
            "status": "awaiting_confirmation",
            "pending_action_id": str(pending.id),
            "summary": pending.summary,
            "kind": original_tool,
        }
    if len(matches) < 2:
        return {"status": "not_found"}
    top = matches[:SELECTION_CANDIDATE_LIMIT]
    display = [
        {
            "title": task.title,
            "status": task.status.name.lower(),
            "deadline": task.due_date.isoformat() if task.due_date else None,
        }
        for task in top
    ]
    pending = await stage_pending_action(
        db,
        user,
        conversation_id,
        SELECT_TASK_TOOL,
        {
            "candidates": [
                {"task_id": str(task.id), "title": task.title} for task in top
            ],
            "original_tool": original_tool,
            "original_args": {
                key: value
                for key, value in original_args.items()
                if key not in ("task_name", "task_id")
            },
            "request_message": request_message,
        },
        summary="Which task did you mean? Reply with its number.",
    )
    return {
        "status": "awaiting_selection",
        "pending_action_id": str(pending.id),
        "summary": pending.summary,
        "candidates": display,
        "kind": SELECT_TASK_TOOL,
    }


async def list_pending_actions(
    db: AsyncSession, user: User, conversation_id: uuid.UUID
) -> list[dict]:
    now = datetime.now(timezone.utc)
    result = await db.execute(
        select(PendingAction)
        .where(
            PendingAction.user_id == user.id,
            PendingAction.conversation_id == conversation_id,
        )
        .order_by(PendingAction.created_at.desc())
        .limit(50)
    )
    actions = list(result.scalars().all())
    expired = False
    for action in actions:
        if (
            action.status == PendingActionStatus.PENDING.value
            and now >= action.expires_at
        ):
            action.status = PendingActionStatus.EXPIRED.value
            action.outcome = {"status": PendingActionStatus.EXPIRED.value}
            expired = True
    if expired:
        await db.commit()
    return [
        {
            "id": opaque_action_reference(user.id, action.id),
            "summary": redact_internal_identifiers(action.summary),
            "expires_at": action.expires_at,
            "status": (
                action.outcome.get("status")
                if action.status == PendingActionStatus.CONFIRMED.value and action.outcome
                else action.status
            ),
            "tool_name": action.tool_name,
            "result_title": (
                action.outcome.get("title")
                if action.outcome and isinstance(action.outcome.get("title"), str)
                else None
            ),
        }
        for action in reversed(actions)
    ]


async def confirm_pending_action(
    db: AsyncSession, user: User, pending_id: uuid.UUID, *, commit: bool = True
) -> dict:
    result = await db.execute(
        select(PendingAction)
        .where(
            PendingAction.id == pending_id,
            PendingAction.user_id == user.id,
        )
        .with_for_update()
    )
    pending = result.scalar_one_or_none()
    if pending is None:
        return {"status": "error", "error_code": "not_permitted", "reason": "No matching pending action"}

    if pending.status != PendingActionStatus.PENDING.value:
        if pending.outcome:
            return {"status": pending.outcome.get("status", "error"), "already_resolved": True}
        return {"status": "error", "error_code": "not_permitted", "reason": "This action is no longer available"}

    if datetime.now(timezone.utc) >= pending.expires_at:
        await expire_pending_action(db, pending)
        if commit:
            await db.commit()
        return {"status": "expired", "reason": "This action expired; ask again."}

    if pending.tool_name == SELECT_TASK_TOOL:
        # A task choice has no single operation to execute; the user picks by
        # replying with a number. Keep it pending so the choice stays open.
        return {
            "status": "error",
            "error_code": "select_task",
            "reason": "Reply with the number of the task you mean.",
            "retryable": True,
        }

    try:
        outcome = await execute_tool(
            db, user, pending.tool_name, pending.arguments, from_pending=True,
            # NOT NULL on real rows; getattr keeps partial test doubles working.
            conversation_id=getattr(pending, "conversation_id", None),
        )
        if outcome.get("status") == "error":
            await db.rollback()
            code = outcome.get("error_code", "backend_unavailable")
            return {
                "status": "error",
                "error_code": code,
                "reason": outcome.get("reason", ""),
                "retryable": outcome.get(
                    "retryable", ERROR_COPY.get(code, ("", True))[1]
                ),
            }
        if outcome.get("status") == "stale":
            pending.status = PendingActionStatus.STALE.value
            pending.outcome = {"status": PendingActionStatus.STALE.value}
            if commit:
                await db.commit()
            return {"status": PendingActionStatus.STALE.value}
        pending.status = PendingActionStatus.CONFIRMED.value
        kept_outcome: dict = {"status": outcome.get("status", "error")}
        if isinstance(outcome.get("title"), str):
            kept_outcome["title"] = redact_internal_identifiers(outcome["title"])
        # Scheduling fields for the client's local notifications. Task IDs
        # are routine API payload (the tasks API returns them); they never
        # reach chat text, which only carries the redacted title.
        if isinstance(outcome.get("task_id"), str):
            kept_outcome["task_id"] = outcome["task_id"]
        if isinstance(outcome.get("reminder_time"), str):
            kept_outcome["reminder_time"] = outcome["reminder_time"]
        if isinstance(outcome.get("priority_reminder"), bool):
            kept_outcome["priority_reminder"] = outcome["priority_reminder"]
        pending.outcome = kept_outcome
        if commit:
            await db.commit()
        return dict(pending.outcome)
    except Exception as error:
        # Roll back both the task mutation and the pending status if anything fails.
        await db.rollback()
        logger.error(
            "Pending action execution failed category=%s",
            type(error).__name__,
        )
        raise


async def reject_pending_action(
    db: AsyncSession,
    user: User,
    pending_id: uuid.UUID,
    *,
    commit: bool = True,
    outcome_extra: dict | None = None,
    superseded: bool = False,
) -> dict:
    result = await db.execute(
        select(PendingAction)
        .where(
            PendingAction.id == pending_id,
            PendingAction.user_id == user.id,
            PendingAction.status == PendingActionStatus.PENDING.value,
        )
        .with_for_update()
    )
    pending = result.scalar_one_or_none()
    if pending is None:
        return {"status": "error", "error_code": "not_permitted", "reason": "No matching pending action"}

    if datetime.now(timezone.utc) >= pending.expires_at:
        pending.status = PendingActionStatus.EXPIRED.value
        pending.outcome = {"status": PendingActionStatus.EXPIRED.value}
        if commit:
            await db.commit()
        return {"status": "expired", "reason": "This action expired; ask again."}

    terminal = (
        PendingActionStatus.SUPERSEDED.value
        if superseded
        else PendingActionStatus.REJECTED.value
    )
    pending.status = terminal
    pending.outcome = {"status": terminal, **(outcome_extra or {})}
    if commit:
        await db.commit()
    return {"status": "rejected"}
