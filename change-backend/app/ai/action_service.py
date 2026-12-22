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

from app.ai.models import PendingAction, PendingActionStatus
from app.ai.safe_text import redact_internal_identifiers
from app.ai.tool_executor import (
    AUTO_EXECUTE_TOOLS,
    CONFIRMATION_REQUIRED_TOOLS,
    ERROR_COPY,
    execute_tool,
    find_tasks_by_name,
    needs_detail_question,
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


def _error_outcome(
    user: User,
    tool_name: str,
    arguments: dict,
    request_message: str | None,
    error: ValueError,
) -> dict:
    """Error outcome, or a date-clarification question when one applies.

    A time-without-date request is missing information, not a failure:
    asking one specific question (with the extracted title and clock
    echoed back) lets the follow-up complete the same proposal instead
    of forcing the user to repeat everything.
    """
    if getattr(error, "code", None) == "ambiguous_datetime":
        question = needs_detail_question(
            tool_name,
            arguments if isinstance(arguments, dict) else {},
            request_message,
            user,
        )
        if question is not None:
            return {
                "status": "needs_detail",
                "question": question,
                "kind": tool_name,
            }
    return {
        "status": "error",
        "error_code": getattr(error, "code", "invalid_request"),
        "reason": str(error),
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
            return _error_outcome(
                user, tool_name, arguments, request_message, error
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
        return _error_outcome(
            user, tool_name, arguments, request_message, error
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

    pending.status = PendingActionStatus.REJECTED.value
    pending.outcome = {
        "status": PendingActionStatus.REJECTED.value,
        **(outcome_extra or {}),
    }
    if commit:
        await db.commit()
    return {"status": "rejected"}
