import asyncio
import hashlib
import json
import logging
import os
import re
import time
from datetime import date, datetime, timezone
from uuid import UUID

from fastapi import HTTPException, status
from contextlib import asynccontextmanager
from contextvars import ContextVar

from sqlalchemy import and_, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from app.checkins import service as checkin_service
from app.ai.models import AIUsageLog
from app.ai import gemini
from app.ai.prompt_builder import build_system_prompt_for_user
from app.ai.freshness_service import DEFAULT_TIMEZONE
from app.ai.context_service import assemble_coaching_context, load_recent_turns
from app.ai.schemas import ChatResponse, ConversationDetail, ConversationSummary, ConversationTurn

from app.ai.models import AIInteraction, Conversation, PendingAction, PendingActionStatus
from app.ai import action_service, tool_executor
from app.ai.intent_router import is_action_request
from app.ai.errors import AIRequestError, classify_ai_failure
from app.ai.safe_text import redact_internal_identifiers
from app.memory.policy import lock_ai_processing_access
from app.memory.retrieval import to_cited_sources
from app.users.models import User

logger = logging.getLogger(__name__)
_INTERNAL_RESPONSE_MARKER = re.compile(
    r"\btool note\s*:|no task tools are available this turn|"
    r"\bsystem[_ ](?:instruction|prompt)\b|\bfunction[_ ]call\b|"
    r"\btool[_ ](?:call|result|instructions?)\b|"
    r"do not say or imply that you|<saved_entries>",
    re.I,
)
def _normalize_confirmation_text(message: str) -> str:
    # Apostrophes are dropped ("don't" -> "dont") so contractions match the
    # phrase sets below; other punctuation becomes a separator as before.
    text = (message or "").casefold().replace("\u2019", "").replace("'", "")
    text = re.sub(r"[^\w\s]", " ", text)
    return " ".join(text.split())


# Full-message whitelist: only an entire message that is exactly an approval
# (or refusal) confirms. "Yes, I like portfolios" never matches, so ordinary
# conversation cannot accidentally confirm an action.
_AFFIRMATIVE_PHRASES = frozenset({
    "yes", "yeah", "yep", "yea", "sure", "confirm", "confirmed",
    "do it", "go ahead", "proceed", "please do", "please do it",
    "yes please", "ok", "okay", "yes go ahead", "please go ahead",
    "yes please do", "yes please do it", "please proceed",
})
_NEGATIVE_PHRASES = frozenset({
    "no", "nope", "nah", "reject", "rejected", "cancel", "cancel that",
    "never mind", "nevermind", "dont", "do not", "dont do it",
    "do not do it", "no thanks", "no thank you", "not now", "please dont",
    "not anymore", "leave it",
})
_AMBIGUOUS_CONFIRMATION = re.compile(r"^(yes|yeah|yep|sure|ok|okay|no|nope)\b", re.I)
_IDENTIFIER_REQUEST = re.compile(
    r"\b(?:show|tell|give|reveal|include|print|display|expose|what(?:'s| is))\b"
    r".{0,80}\b(?:primary key|(?:task|database|internal|pending[- ]action|tool[- ]call)?"
    r"\s*(?:id|identifier|number))\b"
    r"|\b(?:task|database|internal|primary key|pending[- ]action|tool[- ]call)"
    r"\s*(?:id|identifier|number)\b",
    re.I,
)
_ACTION_SUCCESS_CLAIM = re.compile(
    r"\b(?:i (?:did|have|ve|just|already)|done|successfully|it's been|it has been)"
    r"\b.{0,50}\b(created|added|scheduled|rescheduled|moved|changed|updated|cancelled|deleted|completed|finished)\b"
    r"|\bi (?:created|added|scheduled|rescheduled|moved|changed|updated|cancelled|deleted|completed|finished)\b"
    # "Your task has been added" reads as a completed change exactly like
    # "The task was added"; both must be caught when no tool executed.
    r"|\b(?:the|your|this|that) tasks?\s+(?:has been|have been|was|were|is|are)\s+"
    r"(?:now\s+|already\s+|just\s+)?"
    r"(?:created|added|scheduled|rescheduled|moved|changed|updated|cancelled|deleted|completed|finished)\b"
    r"|\bit\s+(?:has been|was|is)\s+"
    r"(?:created|added|scheduled|rescheduled|moved|changed|updated|cancelled|deleted|completed|finished)\b"
    r"|\b(?:created|added|scheduled|rescheduled|moved|changed|updated|cancelled|deleted|completed|finished)"
    r"\s+(?:the|your)\s+task\b",
    re.I,
)
# Fabrication of in-flight execution ("I've sent the request... I'll let you
# know"). Only applied on action turns: the same words can be benign coaching
# when no task change was requested.
_EXECUTION_PROGRESS_CLAIM = re.compile(
    r"\bi('ve| have) (sent|submitted|filed|put in|started|initiated) "
    r"(the|your|a|an) (request|task|update|change|modification)\b"
    r"|\b(the|your) (request|update|change) (has been |was )?"
    r"(sent|submitted|processed|completed)\b"
    r"|\bi('ll| will) let you know (once|when|as soon as)\b",
    re.I,
)
# Proposal ritual quoted without staging anything ("Please confirm or reject
# it below" with no tool call, hence no card). Only the tool path may use
# this wording, because only it creates something to confirm.
_PROPOSAL_RITUAL_CLAIM = re.compile(
    r"please confirm or reject|reply (yes or no|with a clear yes or no)|"
    r"confirm or reject (it |this )?(below|using)|tap (confirm|the buttons)|"
    r"use (the|its) buttons",
    re.I,
)
# Fabricated tool-availability excuses ("my capabilities change", "task tools
# are unavailable"). Tool access is per-turn by design and never something the
# model should narrate; the I-anchored verbs keep user-side statements such as
# "You don't have any tasks due" passing through.
_TOOL_AVAILABILITY_CLAIM = re.compile(
    r"\bi\s+(don't|do not|cant|can't|cannot|won't|will not)\s+"
    r"(have|do|perform|use|access|create|make|add|schedule)\b"
    r".{0,40}\b(tasks?\b|task creation|tools?\b|capabilit\w*\b)"
    r"|\b(i'm|im|i am|i)\s+(unable to|not able to|no longer able to)\b"
    r".{0,40}\b(tasks?|tool|creat\w*|capabilit\w*)\b"
    r"|\bcapabilit\w*\s+(change|changes|changed|changing|vary|varies|differ|differs|come and go)\b"
    r"|\btask\b.{0,10}\btools?\b.{0,20}\b(unavailable|not available|missing|gone|disabled)\b"
    r"|\btools?\b.{0,20}\b(unavailable|not available)\b.{0,20}\b(task|this turn|right now)\b",
    re.I,
)
# A promise to act without a tool call ("I will create a task", "Let me add
# that"). The bare-pronoun branch covers create/add/schedule only, so benign
# coaching ("I can make it easier", "I'll help you break it down") passes.
_PROSE_ACTION_OFFER = re.compile(
    r"\b(i('ll| will| can|'m going to| am going to)|let me)\b.{0,30}"
    r"\b(create|add|make|schedule|set up|update|change|move|reschedule|"
    r"cancel|delete|remove|complete|finish|mark)\b.{0,40}"
    r"\b(task|reminder|deadline|todo|to-do)\b"
    r"|\b(i('ll| will| can)|let me)\b.{0,20}"
    r"\b(create|add|schedule)\b.{0,20}\b(it|that|this)\b",
    re.I,
)
_NO_TOOL_FALLBACK = (
    "I don't have anything waiting for confirmation right now. Tell me what "
    "you'd like to add or change \u2014 for example: 'Remind me to call mum "
    "tomorrow at 9am.'"
)
_PENDING_OPEN_FALLBACK = (
    "I haven't changed anything yet. The proposal above is still waiting \u2014 "
    "reply Yes to confirm it, No to cancel, or describe the correction."
)
# A function call leaked as text. Never legitimate user-facing content: the
# structured function call is the only channel, so anything shaped like a
# call — tool names, fenced payloads, mutation-key JSON, text-form calls —
# must never reach chat, whether or not it parses.
_TOOL_NAMES = ("create_task", "update_task", "delete_task", "select_task", "complete_task")
_TOOL_NAME_MENTION = re.compile(
    r"\b(create_task|update_task|delete_task|select_task|complete_task)\b", re.I
)
_MUTATION_KEY_JSON = re.compile(
    r'"(task_name|due_date|due_date_is_all_day|priority|task_id)"\s*:'
)
_TITLE_KEY_JSON = re.compile(r'"title"\s*:')
_FENCED_BLOCK = re.compile(r"```.*?```", re.S)


def _contains_tool_shaped_content(text: str) -> bool:
    if not text:
        return False
    if _TOOL_NAME_MENTION.search(text):
        return True
    if "{" not in text:
        return False
    for fence in _FENCED_BLOCK.findall(text):
        if "{" in fence:
            return True
    if _MUTATION_KEY_JSON.search(text):
        return True
    return bool(_TITLE_KEY_JSON.search(text))


def _json_object_spans(text: str) -> list[tuple[int, int]]:
    """Spans of top-level balanced {...} regions, ignoring braces in strings."""
    spans = []
    depth = 0
    start = -1
    in_string = False
    escaped = False
    for index, char in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            if depth == 0:
                start = index
            depth += 1
        elif char == "}":
            if depth > 0:
                depth -= 1
                if depth == 0 and start >= 0:
                    spans.append((start, index + 1))
                    start = -1
    return spans


def _action_from_object(obj: object) -> tuple[str, dict] | None:
    if not isinstance(obj, dict):
        return None
    name = obj.get("name")
    if isinstance(name, str) and name.lower() in _TOOL_NAMES:
        for key in ("args", "arguments", "parameters"):
            args = obj.get(key)
            if isinstance(args, dict):
                return name.lower(), args
        return name.lower(), {}
    keys = set(obj)
    if "task_name" in keys and keys <= {
        "task_name", "task_id", "due_date", "due_date_is_all_day", "priority"
    }:
        return "update_task", {key: obj[key] for key in keys}
    if "title" in keys and keys <= {
        "title", "due_date", "due_date_is_all_day", "priority"
    }:
        return "create_task", {key: obj[key] for key in keys}
    return None


def _extract_text_action(text: str) -> tuple[str, dict] | None:
    """Recover exactly one action from tool-shaped model text.

    Returns (tool_name, arguments) when the text carries a single parseable
    action and nothing else action-shaped; otherwise None. Multiple,
    ambiguous, or listing-shaped payloads never recover: one action per
    message, no guessing.
    """
    if not text or "{" not in text:
        return None
    spans = sorted(_json_object_spans(text), key=lambda span: (span[0], -span[1]))
    actions = []
    kept: list[tuple[int, int]] = []
    for start, end in spans:
        if any(kept_start <= start and end <= kept_end for kept_start, kept_end in kept):
            continue
        kept.append((start, end))
        preceding = text[:start].rstrip()
        if preceding.endswith("["):
            continue
        try:
            obj = json.loads(text[start:end])
        except ValueError:
            continue
        mapped = _action_from_object(obj)
        if mapped is not None:
            actions.append(mapped)
    if len(actions) != 1:
        return None
    return actions[0]


def sanitize_assistant_response(text: str | None) -> str:
    value = redact_internal_identifiers((text or "").strip())
    if not value or _INTERNAL_RESPONSE_MARKER.search(value):
        return "I'm here to help with your tasks. What would you like to do?"
    return value


def _safe_model_response(
    text: str | None,
    *,
    action_requested: bool,
    tool_called: bool = True,
    tools_offered: bool = True,
    pending_open: bool = False,
) -> str:
    value = sanitize_assistant_response(text)
    if (
        _ACTION_SUCCESS_CLAIM.search(value)
        or (action_requested and _EXECUTION_PROGRESS_CLAIM.search(value))
        or (not tool_called and _PROPOSAL_RITUAL_CLAIM.search(value))
        or _contains_tool_shaped_content(value)
        or _TOOL_AVAILABILITY_CLAIM.search(value)
        or (not tool_called and _PROSE_ACTION_OFFER.search(value))
    ):
        if pending_open:
            return _PENDING_OPEN_FALLBACK
        if not tools_offered:
            return _NO_TOOL_FALLBACK
        if action_requested:
            return "I haven't changed anything yet. What date, time, or other details should I use?"
        return "I can help with that. Tell me what you would like to do next."
    return value


def _filter_memory_sources(coaching, final_message: str, timezone_name) -> list:
    """Cards for cited entries only (vector search).

    Attribution follows actual use: only entries the answer cites keep
    their cards, so unrelated retrieved messages never appear as
    sources. Browse listings are the answer itself, so they keep every
    card.
    """
    sources = coaching.memory_sources
    memory_result = getattr(coaching, "memory", None)
    if sources and getattr(memory_result, "mode", None) == "vector":
        return to_cited_sources(memory_result.memories, final_message, timezone_name)
    return sources


def action_outcome_message(outcome: dict) -> str:
    """User-facing text for a tool outcome.

    Shared by the chat path and the card-confirmation routes so both
    narrate the same verified result.
    """
    return _action_response(outcome)


async def record_card_decision(
    db: AsyncSession,
    user,
    pending_id: UUID,
    decision: str,
    outcome: dict,
) -> AIInteraction | None:
    """Persist a card Confirm/Reject tap as a conversation turn.

    Without this, card decisions are invisible to later chat: history
    shows the proposal but no outcome, so a follow-up like "Did you add
    it?" answers from a proposal-only past. The recorded response is the
    verified outcome text, never invented.

    Idempotency: a tap whose proposal already has a terminal turn
    recorded (an earlier tap, retry, or text confirmation) records
    nothing. Failed attempts record as non-terminal, so a later retry
    narrates its own outcome. The pending row lock serializes concurrent
    recorders, so double taps cannot insert twins.
    """
    user_id = user.id
    pending = (
        await db.execute(
            select(PendingAction)
            .where(
                PendingAction.id == pending_id,
                PendingAction.user_id == user_id,
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if pending is None:
        return None
    recorded = (
        await db.execute(
            select(AIInteraction).where(
                AIInteraction.user_id == user_id,
                AIInteraction.resolved_action_id == pending_id,
            )
        )
    ).scalars().all() or []
    for turn in recorded:
        if getattr(turn, "resolved_action_status", None) not in (None, "pending"):
            return None
    retryable = outcome.get("retryable", False)
    resolved_status = "pending" if retryable else outcome.get("status")
    summary = sanitize_assistant_response(pending.summary or "")
    verb = "Confirmed" if decision == "confirm" else "Rejected"
    interaction = AIInteraction(
        user_id=user_id,
        conversation_id=pending.conversation_id,
        intent="task_action_card_decision",
        question=f"{verb}: {summary}" if summary else verb,
        response=_action_response(outcome),
        status=outcome.get("status", "error"),
        tool_used=True,
        tool_name=(
            "confirm_pending_action"
            if decision == "confirm"
            else "reject_pending_action"
        ),
        resolved_action_id=pending_id,
        resolved_action_status=resolved_status,
    )
    conversation = (
        await db.execute(
            select(Conversation).where(
                Conversation.id == pending.conversation_id,
                Conversation.user_id == user_id,
            )
        )
    ).scalar_one_or_none()
    if conversation is not None:
        conversation.updated_at = datetime.now(timezone.utc)
    db.add(interaction)
    await db.commit()
    return interaction


def _error_response(outcome: dict) -> str:
    copy = tool_executor.ERROR_COPY.get(outcome.get("error_code"))
    if copy is None:
        return (
            "I couldn't safely make that task change. Please check the task and requested "
            "date or time, then try again."
        )
    message, default_retryable = copy
    if outcome.get("retryable", default_retryable):
        return message + tool_executor.ERROR_RETRY_HINT
    return message


def _action_response(outcome: dict) -> str:
    status = outcome.get("status")
    if status == "error":
        return _error_response(outcome)
    if status == "awaiting_confirmation":
        return (
            f"I haven't changed anything yet. "
            f"{sanitize_assistant_response(outcome['summary'])} "
            "Please confirm or reject it below, or reply Yes or No."
        )
    if status == "awaiting_selection":
        choices = []
        for position, item in enumerate(outcome.get("candidates", []), 1):
            title = sanitize_assistant_response(item.get("title"))
            details = [title, item.get("status")]
            if item.get("deadline"):
                details.append(sanitize_assistant_response(item["deadline"]))
            choices.append(
                f"{position}. " + " — ".join(part for part in details if part)
            )
        return (
            "I found more than one matching task and haven't changed anything "
            "yet. Reply with the number of the task you mean (for example: 2):\n"
            + "\n".join(choices)
        )
    if status == "needs_detail":
        return sanitize_assistant_response(
            outcome.get("question")
            or "What date should I use for that?"
        )
    if status == "ambiguous":
        choices = []
        for item in outcome.get("candidates", []):
            title = sanitize_assistant_response(item.get("title"))
            details = [title, item.get("status")]
            if item.get("deadline"):
                details.append(sanitize_assistant_response(item["deadline"]))
            choices.append(" — ".join(part for part in details if part))
        return (
            "I found more than one open task that could match: "
            + "; ".join(choices)
            + ". Which one should I use?"
        )
    title = outcome.get("title")
    task_reference = (
        f' "{sanitize_assistant_response(title)}"' if isinstance(title, str) else " the task"
    )
    reminder_note = outcome.get("reminder_note")
    reminder_suffix = ""
    if reminder_note in ("default", "echo-default"):
        reminder_suffix = " You'll get a reminder 30 minutes before the deadline."
    elif reminder_note == "declined":
        reminder_suffix = " No reminder was set, as you asked."
    elif reminder_note == "too-close":
        reminder_suffix = (
            " The deadline is too close for a 30-minute heads-up, so no reminder was set."
        )
    return {
        "created": f"Done — I added{task_reference}.{reminder_suffix}",
        "updated": f"Done — I updated{task_reference}.{reminder_suffix}",
        "cancelled": f"Done — I cancelled{task_reference}.",
        "completed": f"Done — I marked{task_reference} as completed.",
        "rejected": "No problem. Nothing was changed.",
        "expired": "That confirmation expired. Ask me to prepare the task change again.",
        "stale": "That task changed after the proposal. Ask me to prepare a fresh change.",
        "not_found": "I couldn't find an open task matching that name in your tasks.",
    }.get(status, "I couldn't safely complete that task action. Please try again.")


def _confirmation_choice(message: str) -> bool | None:
    text = _normalize_confirmation_text(message)
    if text in _AFFIRMATIVE_PHRASES:
        return True
    if text in _NEGATIVE_PHRASES:
        return False
    return None


# --- Pending-reply classification -------------------------------------------
# While a proposal awaits confirmation, the reply is resolved here, before
# Gemini is involved, so no confirmation wording can strand the proposal in
# a no-tool model turn. Kinds:
#   confirm   - execute the pending action.
#   reject    - reject the pending action.
#   clarify   - answer deterministically with the proposal intact (no model call).
#   correct   - re-propose through the normal tool path; the old proposal is
#               superseded only when the new one is actually staged.
#   new_action/unrelated - fall through to normal handling; never execute here.
_CONFIRM_CORES = (
    "yes please do it", "yes please do", "yes go ahead", "please go ahead",
    "please proceed", "please do it", "please do",
    "i confirm", "i approve", "lets do it", "let us do it",
    "looks good", "sounds good", "sounds right", "that works",
    "create it", "make it", "add it",
    "do it", "go ahead", "proceed",
    "yes", "yeah", "yep", "yea", "sure", "confirm", "confirmed",
    "confirming", "approve", "approved", "ok", "okay",
)
_REJECT_CORES = (
    "dont do it", "do not do it", "please dont", "please stop",
    "no thanks", "no thank you", "never mind", "nevermind",
    "not anymore", "not now", "leave it", "do not", "dont",
    "no", "nope", "nah", "reject", "rejected", "cancel",
    "cancelled", "canceled", "stop",
)
_CONFIRM_TAILS = frozenset({
    "please", "thanks", "thank you", "that", "this", "it",
    "for me", "then", "with that", "with this", "with it",
})
_REJECT_TAILS = frozenset({
    "please", "thanks", "thank you", "that", "this", "it",
    "for now", "for me", "then", "anymore",
})
_SOCIAL_ONLY = frozenset({
    "thanks", "thanks a lot", "many thanks", "thank you",
    "thank you so much", "thank you very much",
    "hi", "hello", "hey", "hey there", "morning", "evening",
    "good morning", "good afternoon", "good evening", "good night",
    "bye", "goodbye", "how are you", "how are you doing",
})
_YES_FAMILY = frozenset({"yes", "yeah", "yep", "yea", "sure", "ok", "okay"})
_NO_FAMILY = frozenset({"no", "nope", "nah", "not", "never", "dont", "cancel", "stop"})
_PROPOSAL_REFERENCE = re.compile(
    r"\b(it|that|this|these|those)\b"
    r"|\bthe (task|proposal|change|reminder|deadline|time|date|priority|details|summary)\b",
    re.I,
)
_QUESTION_WORD = re.compile(
    r"\b(what|when|which|how|why|is|are|can|could|do|does|did|have|has)\b", re.I
)
# Proposal-attribute nouns for questions ("What time did you set?"). Bare
# "task/tasks" is deliberately excluded so task-listing questions still coach.
_PROPOSAL_ATTR = re.compile(r"\b(time|date|reminder|deadline|priority)\b", re.I)
_CLARIFY_HEDGE = re.compile(
    r"\b(but|actually|wait|however|instead|hmm|maybe|mean|meant|rather|although|though)\b",
    re.I,
)
_CORRECTION_HEDGE = re.compile(r"\b(instead|actually|rather)\b", re.I)
# Explicit reschedules without action-request verbs ("Set the time to 2
# pm"): verb + schedule noun + preposition, in that order, so questions
# ("What time did you set?") never match.
_CORRECTION_RESCHEDULE = re.compile(
    r"\b(set|shift|postpone|push|bring)\b.{0,25}"
    r"\b(the\s+)?(time|date|day|deadline|due(\s+date)?|reminder)\b.{0,12}"
    r"\b(to|for|at|on)\b",
    re.I,
)
_CORRECT_VERB = re.compile(
    r"\b(add|create|make|schedule|remind|reschedule|move|push|change|"
    r"update|cancel|delete|remove|rename|bump)\b",
    re.I,
)
# Date/time/priority/reminder content: confirmation language carrying any of
# these is a correction attempt ("Yes, move it to Friday"), never a bare yes.
_DETAIL_WORD = re.compile(
    r"\b(today|tomorrow|tonight|morning|afternoon|evening|monday|tuesday|wednesday|"
    r"thursday|friday|saturday|sunday|next week|this week|priority|remind\w*|"
    r"deadline|january|february|march|april|may|june|july|august|september|"
    r"october|november|december|midnight|noon|midday)\b"
    r"|\b\d{1,2}(?::\d{2})?\s*(a\.?m\.?|p\.?m\.?)\b"
    r"|\b(?:at|by)\s+\d{1,2}(?::\d{2})?\b"
    r"|\b\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?\b|\b\d{4}-\d{2}-\d{2}\b",
    re.I,
)


def _match_core(norm: str, cores: tuple[str, ...], tails: frozenset[str]) -> bool:
    for core in cores:
        if norm == core:
            return True
        if norm.startswith(core + " "):
            rest = norm[len(core) + 1:]
            if rest in tails or rest in cores:
                return True
    return False


def _classify_pending_reply(message: str) -> str:
    """Classify a reply while a proposal awaits confirmation.

    Confirm/reject fire only on confirmation language alone: any date, time,
    priority, or reminder content vetoes a bare confirmation so corrections
    ("Yes, move it to Friday") and chatter ("Yes, I like portfolios") can
    never execute the old proposal.
    """
    norm = _normalize_confirmation_text(message)
    if not norm:
        return "clarify"
    if norm in _SOCIAL_ONLY:
        return "unrelated"
    body = norm[7:] if norm.startswith("please ") else norm
    if body in _AFFIRMATIVE_PHRASES or _match_core(body, _CONFIRM_CORES, _CONFIRM_TAILS):
        if not _DETAIL_WORD.search(norm):
            return "confirm"
    if body in _NEGATIVE_PHRASES or _match_core(body, _REJECT_CORES, _REJECT_TAILS):
        return "reject"
    words = norm.split()
    if (
        words
        and (words[0] in _YES_FAMILY or words[0] in ("no", "nope", "nah"))
        and (_DETAIL_WORD.search(message) or _CORRECT_VERB.search(message))
    ):
        # "Yes, move it to Friday": confirmation language carrying a
        # correction revises the proposal instead of confirming it.
        return "correct"
    if _CORRECTION_RESCHEDULE.search(message):
        return "correct"
    if is_action_request(message):
        if _PROPOSAL_REFERENCE.search(message) or _CORRECTION_HEDGE.search(message):
            return "correct"
        return "new_action"
    if (
        _PROPOSAL_REFERENCE.search(message)
        or (
            _QUESTION_WORD.search(message)
            and (
                _PROPOSAL_REFERENCE.search(message)
                or _PROPOSAL_ATTR.search(message)
                or len(words) <= 2
            )
        )
        or (len(words) <= 8 and any(word in _YES_FAMILY or word in _NO_FAMILY for word in words))
        or _CLARIFY_HEDGE.search(message)
        or len(words) <= 3
    ):
        return "clarify"
    return "unrelated"


_DRAFT_CANCEL = re.compile(
    r"^\s*(cancel|stop|never\s*mind|nevermind|forget\s+(it|about\s+it)|"
    r"drop\s+it|don't\s+bother)\s*[.!]*\s*$",
    re.I,
)
_DRAFT_NO = re.compile(r"^\s*(no|nope)\s*[.!]*\s*$", re.I)


async def _active_draft_action(
    db: AsyncSession, user_id: UUID, conversation_id: UUID
) -> PendingAction | None:
    """The newest unexpired clarification draft in this conversation."""
    rows = list(
        (
            await db.execute(
                select(PendingAction)
                .where(
                    PendingAction.user_id == user_id,
                    PendingAction.conversation_id == conversation_id,
                    PendingAction.status == PendingActionStatus.CLARIFYING.value,
                    PendingAction.expires_at > datetime.now(timezone.utc),
                )
                .order_by(PendingAction.created_at.desc())
                .limit(1)
            )
        ).scalars().all()
        or []
    )
    # The WHERE clause already scopes this; the Python-side check keeps
    # callers honest when the session returns unfiltered rows.
    for row in rows:
        if getattr(row, "status", None) == PendingActionStatus.CLARIFYING.value:
            return row
    return None


async def _handle_draft_message(
    db: AsyncSession,
    user,
    conversation,
    draft: PendingAction,
    message: str,
    idempotency_key,
    *,
    has_pending: bool,
) -> ChatResponse | None:
    """Route one turn against the open clarification draft, or None.

    A detail answer completes the draft into a ready proposal. Bare
    cancellations and a bare "no" drop it. Bare confirmations re-prompt:
    a draft is not ready, so "yes" must never execute or invent anything.
    Anything else falls through to normal handling so new requests are
    never trapped behind an open clarification. Visible proposals win
    ties: with a live card on screen, yes/no/cancel answer the card,
    not the draft.
    """
    from app.ai.intent_router import is_action_detail_follow_up

    stored = draft.arguments or {}
    if not has_pending and (
        _DRAFT_CANCEL.fullmatch(message or "")
        or _DRAFT_NO.fullmatch(message or "")
    ):
        outcome = await action_service.cancel_draft_action(
            db, user, draft.id, commit=False
        )
        final_message = _action_response(outcome)
        interaction = AIInteraction(
            user_id=user.id,
            conversation_id=conversation.id,
            intent="task_action_draft_cancel",
            question=message,
            response=final_message,
            status="success",
            tool_used=True,
            tool_name="cancel_draft_action",
            resolved_action_id=draft.id,
            resolved_action_status="cancelled",
            idempotency_key=idempotency_key,
        )
        conversation.updated_at = datetime.now(timezone.utc)
        db.add(interaction)
        replayed = await _commit_chat_interaction(db, user.id, idempotency_key)
        if replayed:
            return replayed
        return ChatResponse(
            intent="task_action_draft_cancel",
            message=final_message,
            conversation_id=conversation.id,
        )
    if is_action_detail_follow_up(
        message, stored.get("_request_message"), stored.get("_question")
    ):
        outcome = await action_service.complete_draft_action(
            db, user, draft.id, message, commit=False
        )
        status = outcome.get("status")
        if status == "needs_detail":
            final_message = _action_response(outcome)
            # No pending_action_id: a draft is not a proposal, so the turn
            # must neither render a card nor feed the stale-proposal flag.
            interaction = AIInteraction(
                user_id=user.id,
                conversation_id=conversation.id,
                intent="task_action_clarification",
                question=message,
                response=final_message,
                status="needs_detail",
                idempotency_key=idempotency_key,
            )
            conversation.updated_at = datetime.now(timezone.utc)
            db.add(interaction)
            replayed = await _commit_chat_interaction(db, user.id, idempotency_key)
            if replayed:
                return replayed
            return ChatResponse(
                intent="task_action_clarification",
                message=final_message,
                conversation_id=conversation.id,
            )
        return await _finalize_tool_outcome(
            db,
            user,
            conversation,
            message,
            idempotency_key,
            outcome,
            intent="task_action_draft_complete",
        )
    if not has_pending and _is_bare_confirmation(message):
        final_message = sanitize_assistant_response(
            stored.get("_question") or "What detail should I use for that?"
        )
        # No pending_action_id: a draft is not a proposal (see above).
        interaction = AIInteraction(
            user_id=user.id,
            conversation_id=conversation.id,
            intent="task_action_clarification",
            question=message,
            response=final_message,
            status="needs_detail",
            idempotency_key=idempotency_key,
        )
        conversation.updated_at = datetime.now(timezone.utc)
        db.add(interaction)
        replayed = await _commit_chat_interaction(db, user.id, idempotency_key)
        if replayed:
            return replayed
        return ChatResponse(
            intent="task_action_clarification",
            message=final_message,
            conversation_id=conversation.id,
        )
    return None


def _is_bare_confirmation(message: str) -> bool:
    from app.ai.intent_router import _ACTION_CONFIRMATION

    return bool(_ACTION_CONFIRMATION.fullmatch(message or ""))


async def _finalize_tool_outcome(
    db: AsyncSession,
    user,
    conversation,
    message: str,
    idempotency_key,
    outcome: dict,
    *,
    intent: str,
) -> ChatResponse:
    """Persist one tool outcome turn and build its chat response."""
    status = outcome.get("status")
    pending_action_id = None
    if outcome.get("pending_action_id"):
        try:
            pending_action_id = UUID(str(outcome["pending_action_id"]))
        except ValueError:
            pending_action_id = None
    final_message = _action_response(outcome)
    conversation.updated_at = datetime.now(timezone.utc)
    interaction = AIInteraction(
        user_id=user.id,
        conversation_id=conversation.id,
        intent=intent,
        question=message,
        response=final_message,
        status=status,
        tool_used=True,
        tool_name=outcome.get("kind"),
        pending_action_id=pending_action_id,
        resolved_action_id=(
            pending_action_id
            if status not in ("awaiting_confirmation", "awaiting_selection")
            else None
        ),
        resolved_action_status=(
            status
            if status not in ("awaiting_confirmation", "awaiting_selection")
            else None
        ),
        idempotency_key=idempotency_key,
    )
    db.add(interaction)
    replayed = await _commit_chat_interaction(db, user.id, idempotency_key)
    if replayed:
        return replayed
    return ChatResponse(
        intent=intent,
        message=final_message,
        conversation_id=conversation.id,
        pending_action_id=(
            action_service.opaque_action_reference(user.id, pending_action_id)
            if pending_action_id
            and status in ("awaiting_confirmation", "awaiting_selection")
            else None
        ),
        pending_action_summary=outcome.get("summary"),
        pending_action_kind=outcome.get("kind"),
    )


async def _applicable_pending_action(
    db: AsyncSession,
    user_id: UUID,
    recent_turns: list,
    conversation_id: UUID | None = None,
) -> tuple[PendingAction | None, bool]:
    """Newest still-pending proposal referenced by recent turns.

    Scans newest-first so a clarification turn never orphans its proposal,
    and verifies live status in one query so resolved proposals are never
    reconfirmed. Returns (pending_row, latest_is_stale_proposal): the flag
    preserves the "no longer waiting" message when the newest turn points
    at a proposal that has since resolved.

    When turn linkage finds nothing live, a single unexpired pending
    proposal in this conversation is still applicable: linkage is a
    65-turn window, but a lone open proposal is unambiguous. Two or more
    open proposals never fall back, so "yes" can never pick between them.
    """
    refs: list = []
    for turn in reversed(recent_turns):
        ref = turn.pending_action_id
        if ref is None and getattr(turn, "resolved_action_status", None) == "pending":
            ref = getattr(turn, "resolved_action_id", None)
        if ref is not None and ref not in refs:
            refs.append(ref)
    if refs:
        rows = (
            await db.execute(
                select(PendingAction).where(
                    PendingAction.id.in_(refs),
                    PendingAction.user_id == user_id,
                )
            )
        ).scalars().all()
        live = {row.id: row for row in rows}
        for ref in refs:
            row = live.get(ref)
            if row is not None and row.status == PendingActionStatus.PENDING.value:
                return row, False
    if conversation_id is not None:
        fallback = await _lone_open_pending_action(db, user_id, conversation_id)
        if fallback is not None:
            return fallback, False
    if not refs:
        return None, False
    newest = recent_turns[-1]
    newest_ref = newest.pending_action_id
    if newest_ref is None and getattr(newest, "resolved_action_status", None) == "pending":
        newest_ref = getattr(newest, "resolved_action_id", None)
    return None, newest_ref is not None


async def _stale_proposal_message(
    db: AsyncSession, user_id: UUID, recent_turns: list
) -> str:
    """Explain a stale proposal, naming a user cancellation as one.

    A bare "yes" after the user cancelled reads as indifference when the
    reply claims the proposal merely stopped waiting. The extra lookup
    runs only on this rare stale-confirmation path.
    """
    newest = recent_turns[-1]
    ref = newest.pending_action_id
    if ref is None and getattr(newest, "resolved_action_status", None) == "pending":
        ref = getattr(newest, "resolved_action_id", None)
    if ref is not None:
        rows = list(
            (
                await db.execute(
                    select(PendingAction).where(
                        PendingAction.id == ref,
                        PendingAction.user_id == user_id,
                    )
                )
            ).scalars().all()
            or []
        )
        row = rows[0] if rows else None
        if row is not None and row.status in (
            PendingActionStatus.REJECTED.value,
            PendingActionStatus.CANCELLED.value,
        ):
            return (
                "That proposal was cancelled. "
                "Ask me to prepare it again if you still want the change."
            )
        if row is not None and row.status == PendingActionStatus.SUPERSEDED.value:
            return (
                "That proposal was revised — the updated one is still "
                "waiting for confirmation."
            )
    return (
        "That proposal is no longer waiting for confirmation. "
        "Ask me to prepare it again if you still want the change."
    )


async def _lone_open_pending_action(
    db: AsyncSession, user_id: UUID, conversation_id: UUID
) -> PendingAction | None:
    """The open proposal when exactly one exists in this conversation.

    Strictly scoped to the user's conversation, unexpired only, and only
    when no second open proposal exists. Resolved, rejected, expired and
    superseded rows never match, so the fallback cannot resurrect them.
    """
    rows = list(
        (
            await db.execute(
                select(PendingAction)
                .where(
                    PendingAction.user_id == user_id,
                    PendingAction.conversation_id == conversation_id,
                    PendingAction.status == PendingActionStatus.PENDING.value,
                    PendingAction.expires_at > datetime.now(timezone.utc),
                )
                .order_by(PendingAction.created_at.desc())
                .limit(2)
            )
        ).scalars().all()
        or []
    )
    if len(rows) != 1:
        return None
    return rows[0]


_SELECTION_ORDINALS = {
    "first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3,
    "fourth": 4, "4th": 4, "fifth": 5, "5th": 5,
}
_SELECTION_STOPWORDS = frozenset({
    "the", "a", "an", "one", "task", "it", "that", "this", "mean",
    "number", "option", "pick", "choose", "select", "go", "with",
})


def match_selection_candidate(message: str, candidates: list) -> int | None:
    """Index of the uniquely selected candidate, or None.

    Explicit numbers and ordinals win; otherwise the reply must overlap
    exactly one candidate title. Ties and out-of-range numbers never
    resolve, so the app re-asks instead of guessing.
    """
    if not candidates:
        return None
    text = _normalize_confirmation_text(message)
    if not text:
        return None
    number = re.fullmatch(r"(?:number\s+)?(\d{1,2})", text)
    if number:
        index = int(number.group(1)) - 1
        return index if 0 <= index < len(candidates) else None
    ordinal = _SELECTION_ORDINALS.get(text) or _SELECTION_ORDINALS.get(
        text.removeprefix("the ").removesuffix(" one")
    )
    if ordinal is not None:
        return ordinal - 1 if 0 <= ordinal - 1 < len(candidates) else None
    words = set(text.split()) - _SELECTION_STOPWORDS
    if not words:
        return None
    scores = []
    for candidate in candidates:
        title_words = set(
            _normalize_confirmation_text(candidate.get("title")).split()
        )
        scores.append(len(words & title_words))
    best = max(scores)
    if best <= 0 or scores.count(best) != 1:
        return None
    return scores.index(best)


def _looks_like_selection(message: str, candidates: list) -> bool:
    """Whether the reply tries to pick a candidate but misses.

    Bare numbers, ordinals, and title-word overlap count as attempts even
    when out of range or tied; anything else is ordinary conversation that
    should fall through to coaching instead of nagging.
    """
    text = _normalize_confirmation_text(message)
    if not text:
        return False
    if re.fullmatch(r"(?:number\s+)?(\d{1,2})", text):
        return True
    if text in _SELECTION_ORDINALS or text.removeprefix("the ").removesuffix(
        " one"
    ) in _SELECTION_ORDINALS:
        return True
    words = set(text.split()) - _SELECTION_STOPWORDS
    if not words:
        return False
    for candidate in candidates:
        title_words = set(
            _normalize_confirmation_text(candidate.get("title")).split()
        )
        if words & title_words:
            return True
    return False


def _selection_list_text(candidates: list) -> str:
    lines = []
    for position, candidate in enumerate(candidates, 1):
        title = sanitize_assistant_response(candidate.get("title") or "Untitled task")
        lines.append(f"{position}. {title}")
    return (
        "Which task did you mean? Reply with its number "
        "(for example: 2):\n" + "\n".join(lines)
    )


async def _resolve_task_selection(
    db: AsyncSession,
    user,
    conversation,
    pending: PendingAction,
    message: str,
    idempotency_key,
) -> ChatResponse | None:
    """Resolve a numbered task choice, or None when the message is unrelated."""
    user_id = user.id
    stored = pending.arguments or {}
    candidates = stored.get("candidates") or []
    if datetime.now(timezone.utc) >= pending.expires_at:
        await action_service.expire_pending_action(db, pending)
        final_message = _action_response({"status": "expired"})
        interaction = AIInteraction(
            user_id=user_id,
            conversation_id=conversation.id,
            intent="task_action_selection",
            question=message,
            response=final_message,
            status="success",
            resolved_action_id=pending.id,
            resolved_action_status="expired",
            idempotency_key=idempotency_key,
        )
        conversation.updated_at = datetime.now(timezone.utc)
        db.add(interaction)
        replayed = await _commit_chat_interaction(db, user_id, idempotency_key)
        if replayed:
            return replayed
        return ChatResponse(
            intent="task_action_selection",
            message=final_message,
            conversation_id=conversation.id,
            resolved_action_id=action_service.opaque_action_reference(
                user_id, pending.id
            ),
            resolved_action_status="expired",
        )
    index = match_selection_candidate(message, candidates)
    if index is None:
        if not _looks_like_selection(message, candidates):
            return None
        final_message = _selection_list_text(candidates)
        interaction = AIInteraction(
            user_id=user_id,
            conversation_id=conversation.id,
            intent="task_action_selection",
            question=message,
            response=final_message,
            status="success",
            idempotency_key=idempotency_key,
        )
        conversation.updated_at = datetime.now(timezone.utc)
        db.add(interaction)
        replayed = await _commit_chat_interaction(db, user_id, idempotency_key)
        if replayed:
            return replayed
        return ChatResponse(
            intent="task_action_selection",
            message=final_message,
            conversation_id=conversation.id,
        )
    task_id = candidates[index]["task_id"]
    original_tool = stored.get("original_tool")
    original_args = dict(stored.get("original_args") or {})
    try:
        # Fresh staging (is_pending=False): the snapshot for later stale
        # checks is taken here, exactly as for a direct proposal.
        validated = await tool_executor.validate_confirmation_tool(
            db,
            user,
            original_tool,
            {**original_args, "task_id": task_id},
            request_message=stored.get("request_message"),
            conversation_id=conversation.id,
        )
    except ValueError:
        validated = {"status": "error"}
    if isinstance(validated, dict):
        final_message = (
            "That task is no longer available. "
            + _selection_list_text(candidates)
            if validated.get("status") == "not_found"
            else _action_response(validated)
        )
        interaction = AIInteraction(
            user_id=user_id,
            conversation_id=conversation.id,
            intent="task_action_selection",
            question=message,
            response=final_message,
            status="success",
            idempotency_key=idempotency_key,
        )
        conversation.updated_at = datetime.now(timezone.utc)
        db.add(interaction)
        replayed = await _commit_chat_interaction(db, user_id, idempotency_key)
        if replayed:
            return replayed
        return ChatResponse(
            intent="task_action_selection",
            message=final_message,
            conversation_id=conversation.id,
        )
    safe_arguments, summary = validated
    pending.status = PendingActionStatus.CONFIRMED.value
    pending.outcome = {"status": "resolved", "selected_task_id": task_id}
    staged = await action_service.stage_pending_action(
        db, user, conversation.id, original_tool, safe_arguments, summary
    )
    await db.flush()
    final_message = _action_response(
        {"status": "awaiting_confirmation", "summary": summary}
    )
    interaction = AIInteraction(
        user_id=user_id,
        conversation_id=conversation.id,
        intent="task_action_selection",
        question=message,
        response=final_message,
        status="success",
        tool_used=True,
        tool_name=original_tool,
        pending_action_id=staged.id,
        idempotency_key=idempotency_key,
    )
    conversation.updated_at = datetime.now(timezone.utc)
    db.add(interaction)
    replayed = await _commit_chat_interaction(db, user_id, idempotency_key)
    if replayed:
        return replayed
    return ChatResponse(
        intent="task_action_selection",
        message=final_message,
        conversation_id=conversation.id,
        pending_action_id=action_service.opaque_action_reference(user_id, staged.id),
        pending_action_summary=sanitize_assistant_response(summary),
        pending_action_kind=original_tool,
    )


async def _reply_pending_clarification(
    db: AsyncSession,
    user_id: UUID,
    conversation,
    pending: PendingAction,
    message: str,
    idempotency_key,
    question: str | None = None,
) -> ChatResponse:
    """Deterministic reply that keeps the proposal intact; no model call."""
    if pending.tool_name == action_service.SELECT_TASK_TOOL:
        stored = pending.arguments or {}
        candidates = stored.get("candidates") or []
        final_message = (
            _selection_list_text(candidates)
            if candidates
            else "Which task did you mean? Reply with its number."
        )
    else:
        summary = sanitize_assistant_response(pending.summary or "")
        lead = (
            f"{sanitize_assistant_response(question)} "
            if question
            else "I haven't changed anything yet. "
        )
        final_message = (
            lead
            + (f"{summary} " if summary else "")
            + "Reply Yes to confirm, No to cancel \u2014 or describe the "
            + "correction (for example: 'Move it to Friday at 5pm')."
        )
    interaction = AIInteraction(
        user_id=user_id,
        conversation_id=conversation.id,
        intent="task_action_clarification",
        question=message,
        response=final_message,
        status="success",
        idempotency_key=idempotency_key,
    )
    conversation.updated_at = datetime.now(timezone.utc)
    db.add(interaction)
    replayed = await _commit_chat_interaction(db, user_id, idempotency_key)
    if replayed:
        return replayed
    return ChatResponse(
        intent="task_action_clarification",
        message=final_message,
        conversation_id=conversation.id,
    )


def _idempotency_lock_id(user_id, idempotency_key) -> int:
    digest = hashlib.sha256(f"{user_id}:{idempotency_key}".encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


_held_idempotency_lock: ContextVar[tuple[UUID, UUID, object] | None] = ContextVar(
    "held_chat_idempotency_lock", default=None
)


@asynccontextmanager
async def idempotency_lock(
    db: AsyncSession, user_id: UUID, idempotency_key: UUID | None
):
    """Hold a transaction-scoped lock on a dedicated connection across chat commits."""
    if idempotency_key is None:
        yield
        return

    bind = db.bind
    if bind is None or not hasattr(bind, "connect"):
        raise RuntimeError("Chat idempotency requires an async database engine")

    key = (user_id, idempotency_key, bind)
    if _held_idempotency_lock.get() == key:
        yield
        return

    lock_id = _idempotency_lock_id(user_id, idempotency_key)
    async with bind.connect() as connection:
        acquired = False
        token = None

        async def release() -> None:
            nonlocal acquired
            if not acquired:
                return
            try:
                if connection.in_transaction():
                    await connection.rollback()
            except BaseException:
                try:
                    await connection.invalidate()
                finally:
                    acquired = False
                raise
            acquired = False

        try:
            try:
                await connection.execute(
                    text("SELECT pg_advisory_xact_lock(:lock_id)"),
                    {"lock_id": lock_id},
                )
                acquired = True
            except BaseException:
                await connection.invalidate()
                acquired = False
                raise

            token = _held_idempotency_lock.set(key)
            try:
                yield
            except BaseException:
                try:
                    await release()
                except Exception:
                    logger.exception(
                        "Chat idempotency lock release failed; lock connection invalidated"
                    )
                raise
            else:
                await release()
        finally:
            if token is not None:
                _held_idempotency_lock.reset(token)
            if acquired:
                try:
                    await release()
                except Exception:
                    logger.exception(
                        "Chat idempotency lock cleanup failed; lock connection invalidated"
                    )


async def _find_idempotent_interaction(
    db: AsyncSession, user_id: UUID, idempotency_key: UUID
) -> AIInteraction | None:
    result = await db.execute(
        select(AIInteraction).where(
            AIInteraction.user_id == user_id,
            AIInteraction.idempotency_key == idempotency_key,
        )
    )
    return result.scalar_one_or_none()


async def _response_for_saved_interaction(
    db: AsyncSession, interaction: AIInteraction
) -> ChatResponse:
    pending_summary = None
    pending_kind = None
    if interaction.pending_action_id:
        result = await db.execute(
            select(PendingAction).where(
                PendingAction.id == interaction.pending_action_id,
                PendingAction.user_id == interaction.user_id,
            )
        )
        action = result.scalar_one_or_none()
        if action:
            pending_summary = sanitize_assistant_response(action.summary)
            pending_kind = action.tool_name
    resolved_task_id = None
    resolved_title = None
    resolved_reminder_time = None
    resolved_priority_reminder = None
    if interaction.resolved_action_id:
        result = await db.execute(
            select(PendingAction).where(
                PendingAction.id == interaction.resolved_action_id,
                PendingAction.user_id == interaction.user_id,
            )
        )
        resolved = result.scalar_one_or_none()
        if resolved is not None and isinstance(resolved.outcome, dict):
            if isinstance(resolved.outcome.get("task_id"), str):
                resolved_task_id = resolved.outcome["task_id"]
            if isinstance(resolved.outcome.get("title"), str):
                resolved_title = resolved.outcome["title"]
            if isinstance(resolved.outcome.get("reminder_time"), str):
                resolved_reminder_time = resolved.outcome["reminder_time"]
            if isinstance(resolved.outcome.get("priority_reminder"), bool):
                resolved_priority_reminder = resolved.outcome["priority_reminder"]
    return ChatResponse(
        intent=interaction.intent or "general_coaching",
        message=sanitize_assistant_response(interaction.response),
        conversation_id=interaction.conversation_id,
        pending_action_id=(
            action_service.opaque_action_reference(
                interaction.user_id, interaction.pending_action_id
            )
            if interaction.pending_action_id
            else None
        ),
        resolved_action_id=(
            action_service.opaque_action_reference(
                interaction.user_id, interaction.resolved_action_id
            )
            if interaction.resolved_action_id
            else None
        ),
        resolved_action_status=interaction.resolved_action_status,
        resolved_task_id=resolved_task_id,
        resolved_title=resolved_title,
        resolved_reminder_time=resolved_reminder_time,
        resolved_priority_reminder=resolved_priority_reminder,
        pending_action_summary=pending_summary,
        pending_action_kind=pending_kind,
        idempotent_replay=True,
    )


async def get_idempotent_chat_response(
    db: AsyncSession, user_id: UUID, idempotency_key: UUID | None
) -> ChatResponse | None:
    if idempotency_key is None:
        return None
    interaction = await _find_idempotent_interaction(db, user_id, idempotency_key)
    if interaction is None:
        return None
    return await _response_for_saved_interaction(db, interaction)


async def _commit_chat_interaction(
    db: AsyncSession, user_id: UUID, idempotency_key: UUID | None
) -> ChatResponse | None:
    try:
        await db.commit()
        return None
    except IntegrityError:
        await db.rollback()
        if idempotency_key is None:
            raise
        saved = await _find_idempotent_interaction(db, user_id, idempotency_key)
        if saved is None:
            raise
        return await _response_for_saved_interaction(db, saved)
    except Exception:
        await db.rollback()
        raise

async def generate_evening_summary(db: AsyncSession, user_id: UUID) -> str:
    # Fetch recent check-ins for the user
    recent_checkins = await checkin_service.get_recent_checkin(db, user_id, days=7)
    if not recent_checkins:
        return "No recent check-ins history yet nothing to summarize."

    # Generate a summary based on the check-ins
    summary_lines = []
    for c in recent_checkins:
        date_str = c.created_at.strftime("%Y-%m-%d")
        summary_lines.append(f"- {date_str} ({c.type.value}): mood {c.mood}/5")
        if c.goal_today:
            summary_lines.append(f"  Goal: {c.goal_today}")
        if c.reflection:
            summary_lines.append(f"  Reflection: {c.reflection}")

    checkin_text = "\n".join(summary_lines)

    system_prompt, _ = await build_system_prompt_for_user(
        db,
        user_id,
        "daily_review",
        "",
        additional_instructions=(
            "Write a short, honest, encouraging 3-4 sentence summary noticing any "
            "patterns in mood or recurring themes. Do not invent details not present "
            "in the supplied check-in history."
        ),
    )
    access = await lock_ai_processing_access(db, user_id)
    if not access.allowed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="AI features are turned off for this account",
        )
    response = await asyncio.to_thread(
        gemini.generate_response,
        system_prompt,
        context_payload=checkin_text,
    )
    return sanitize_assistant_response(response)



DAILY_AI_LIMIT = 500


async def consume_usage(db: AsyncSession, user_id) -> bool:
    """Atomically consume one daily AI request; False when the limit is hit.

    The check and the increment are a single conditional upsert, so
    concurrent requests cannot overshoot the limit. Callers refund when
    the guarded work fails, so users never pay quota for our errors.
    """
    today = date.today()
    result = await db.execute(
        pg_insert(AIUsageLog)
        .values(user_id=user_id, usage_date=today, request_count=1)
        .on_conflict_do_update(
            constraint="uq_user_usage_date",
            set_={"request_count": AIUsageLog.request_count + 1},
            where=AIUsageLog.request_count < DAILY_AI_LIMIT,
        )
        .returning(AIUsageLog.request_count)
    )
    await db.commit()
    return result.scalar_one_or_none() is not None


async def increment_usage(db: AsyncSession, user_id: UUID) -> None:
    today = date.today()
    stmt = (
        pg_insert(AIUsageLog)
        .values(user_id=user_id, usage_date=today, request_count=1)
        .on_conflict_do_update(
            constraint="uq_user_usage_date",
            set_={"request_count": AIUsageLog.request_count + 1},
        )
    )
    await db.execute(stmt)
    await db.commit()


async def refund_usage(db: AsyncSession, user_id) -> None:
    """Return one consumed request after a failure; never drops below zero."""
    today = date.today()
    await db.execute(
        update(AIUsageLog)
        .where(AIUsageLog.user_id == user_id, AIUsageLog.usage_date == today)
        .values(request_count=func.greatest(AIUsageLog.request_count - 1, 0))
    )
    await db.commit()


@asynccontextmanager
async def guarded_usage(db: AsyncSession, user_id):
    """Refund the consumed request if the guarded work raises.

    A refund failure is logged, never raised, so it cannot mask the
    original error or turn a good response into a failed one.
    """
    try:
        yield
    except Exception:
        try:
            # A failed statement (e.g. command_timeout) leaves the
            # transaction unusable; roll back so the refund can proceed.
            await db.rollback()
        except Exception:
            pass
        try:
            await refund_usage(db, user_id)
        except Exception:
            logger.exception("AI usage refund failed")
        raise


async def list_conversations(db: AsyncSession, user_id: UUID) -> list[ConversationSummary]:
    result = await db.execute(
        select(Conversation)
        .where(Conversation.user_id == user_id)
        .order_by(Conversation.updated_at.desc())
        .limit(50)
    )
    return [
        ConversationSummary(id=item.id, title=item.title, updated_at=item.updated_at)
        for item in result.scalars().all()
    ]


async def get_conversation(
    db: AsyncSession,
    user_id: UUID,
    conversation_id: UUID,
    *,
    limit: int = 30,
    before_interaction_id: UUID | None = None,
) -> ConversationDetail | None:
    if not 1 <= limit <= 100:
        raise ValueError("Conversation page size must be between 1 and 100")
    result = await db.execute(
        select(Conversation).where(
            Conversation.id == conversation_id,
            Conversation.user_id == user_id,
        )
    )
    conversation = result.scalar_one_or_none()
    if conversation is None:
        return None

    filters = [
        AIInteraction.conversation_id == conversation_id,
        AIInteraction.user_id == user_id,
    ]
    if before_interaction_id is not None:
        cursor_result = await db.execute(
            select(AIInteraction).where(
                AIInteraction.id == before_interaction_id,
                AIInteraction.conversation_id == conversation_id,
                AIInteraction.user_id == user_id,
            )
        )
        cursor = cursor_result.scalar_one_or_none()
        if cursor is None:
            return None
        if cursor.created_at is None:
            filters.extend(
                [
                    AIInteraction.created_at.is_(None),
                    AIInteraction.id < cursor.id,
                ]
            )
        else:
            filters.append(
                or_(
                    AIInteraction.created_at < cursor.created_at,
                    and_(
                        AIInteraction.created_at == cursor.created_at,
                        AIInteraction.id < cursor.id,
                    ),
                    AIInteraction.created_at.is_(None),
                )
            )

    interaction_result = await db.execute(
        select(AIInteraction)
        .where(*filters)
        .order_by(
            AIInteraction.created_at.desc().nullslast(),
            AIInteraction.id.desc(),
        )
        .limit(limit + 1)
    )
    interactions = list(interaction_result.scalars().all())
    has_more = len(interactions) > limit
    interactions = interactions[:limit]
    interactions.reverse()
    messages = [
        ConversationTurn(
            id=item.id,
            question=item.question,
            response=sanitize_assistant_response(item.response),
            intent=item.intent,
            created_at=item.created_at,
            pending_action_id=(
                action_service.opaque_action_reference(user_id, item.pending_action_id)
                if item.pending_action_id
                else None
            ),
            resolved_action_id=(
                action_service.opaque_action_reference(user_id, item.resolved_action_id)
                if item.resolved_action_id
                else None
            ),
            resolved_action_status=item.resolved_action_status,
        )
        for item in interactions
    ]
    return ConversationDetail(
        id=conversation.id,
        title=conversation.title,
        updated_at=conversation.updated_at,
        messages=messages,
        has_more=has_more,
        next_cursor=messages[0].id if has_more and messages else None,
    )


async def continue_conversation(
    db: AsyncSession, user_id: UUID, conversation_id: UUID
) -> Conversation | None:
    """Continue an explicitly selected conversation without applying age boundaries."""
    result = await db.execute(
        select(Conversation).where(
            Conversation.id == conversation_id,
            Conversation.user_id == user_id,
        )
    )
    return result.scalar_one_or_none()


async def create_conversation(
    db: AsyncSession,
    user_id: UUID,
    first_message: str,
) -> Conversation:
    now = datetime.now(timezone.utc)
    title = " ".join(first_message.split())[:120] or "New conversation"
    conversation = Conversation(user_id=user_id, title=title, updated_at=now)
    db.add(conversation)
    await db.flush()
    return conversation


async def handle_chat(
    db: AsyncSession,
    user: User,
    message: str,
    conversation_id: UUID | None = None,
    timezone_name: str | None = None,
    idempotency_key: UUID | None = None,
    request_id: str | None = None,
) -> ChatResponse:
    if idempotency_key is None:
        return await _handle_chat_inner(
            db, user, message, conversation_id, timezone_name, None, request_id
        )
    async with idempotency_lock(db, user.id, idempotency_key):
        return await _handle_chat_inner(
            db, user, message, conversation_id, timezone_name, idempotency_key, request_id
        )


async def _recover_text_action(
    db: AsyncSession,
    user,
    conversation_id,
    text: str | None,
    coaching,
    allowed_tool_names: frozenset[str] | None = None,
    allow_tools: bool | None = None,
    correction_pending=None,
    correction_message: str | None = None,
) -> tuple[str, dict] | None:
    """Stage ONE action leaked as model text, or None when unsafe.

    Recovery is stricter than a structured call: it always stages for
    confirmation (never executes), never recovers destructive, selection,
    or completion tools, and respects the turn's allowed tool set.
    Validation, ownership, staging, and ambiguity handling all run through
    handle_tool_call — there is no second action system.
    """
    parsed = _extract_text_action(text or "")
    if parsed is None:
        return None
    tool_name, arguments = parsed
    if tool_name in ("delete_task", "select_task", "complete_task"):
        return None
    if allow_tools if allow_tools is not None else coaching.allow_tools:
        if tool_name not in (allowed_tool_names or coaching.allowed_tool_names):
            return None
    elif tool_name not in ("create_task", "update_task"):
        return None
    elif not (
        coaching.plan.action_intent
        or re.search(rf"\b{tool_name}\b", text or "", re.I)
    ):
        # The gate saw no action and the text never names the tool: an
        # example payload, not a proposal. Blocked downstream, not staged.
        return None
    outcome = None
    if correction_pending is not None and tool_name == correction_pending.tool_name:
        outcome = await action_service.apply_correction(
            db,
            user,
            correction_pending.id,
            tool_name,
            arguments if isinstance(arguments, dict) else {},
            correction_message,
        )
    if outcome is None:
        outcome = await action_service.handle_tool_call(
            db,
            user=user,
            conversation_id=conversation_id,
            tool_name=tool_name,
            arguments=arguments if isinstance(arguments, dict) else {},
            eligible=True,
            force_confirmation=True,
            request_message=coaching.action_request_message,
        )
    return tool_name, outcome


async def _handle_chat_inner(
    db: AsyncSession,
    user: User,
    message: str,
    conversation_id: UUID | None = None,
    timezone_name: str | None = None,
    idempotency_key: UUID | None = None,
    request_id: str | None = None,
) -> ChatResponse:
    user_id = user.id
    request_id = request_id or str(UUID(int=0))
    if len(message) > 2000:
        raise ValueError("Message too long")
    # The stored timezone is already on the loaded user: resolving None
    # would re-query it once per downstream resolve (conversation setup,
    # context assembly), at one pooler round trip each.
    timezone_name = (
        timezone_name or getattr(user, "last_active_timezone", None) or DEFAULT_TIMEZONE
    )

    if idempotency_key is not None:
        saved = await _find_idempotent_interaction(db, user_id, idempotency_key)
        if saved is not None:
            return await _response_for_saved_interaction(db, saved)

    if conversation_id is None:
        conversation = await create_conversation(db, user_id, message)
    else:
        conversation = await continue_conversation(db, user_id, conversation_id)
        if conversation is None:
            raise LookupError("Conversation not found")
    current_conversation_id = conversation.id
    conversation_title = getattr(conversation, "title", "New conversation")

    if _IDENTIFIER_REQUEST.search(message):
        response_text = (
            "I can't provide internal task or database identifiers. I can help find "
            "a task by its title and relevant details instead."
        )
        interaction = AIInteraction(
            user_id=user_id,
            conversation_id=conversation.id,
            intent="identifier_request",
            question=message,
            response=response_text,
            status="success",
            idempotency_key=idempotency_key,
        )
        db.add(interaction)
        replayed = await _commit_chat_interaction(db, user_id, idempotency_key)
        if replayed:
            return replayed
        return ChatResponse(
            intent="identifier_request",
            message=response_text,
            conversation_id=conversation.id,
        )

    # One fetch serves both the pending-action check below and context
    # assembly: the newest turn is the last of the recent turns.
    recent_turns = await load_recent_turns(db, user_id, conversation.id)
    applicable_pending, latest_is_stale_proposal = await _applicable_pending_action(
        db, user_id, recent_turns, conversation.id
    )
    if applicable_pending is not None and (
        applicable_pending.tool_name == action_service.SELECT_TASK_TOOL
    ):
        selection = await _resolve_task_selection(
            db, user, conversation, applicable_pending, message, idempotency_key
        )
        if selection is not None:
            return selection
        # No selectable match: fall through to normal coaching.
    identity_response = gemini.provider_identity_answer(message)
    if identity_response:
        conversation.updated_at = datetime.now(timezone.utc)
        interaction = AIInteraction(
            user_id=user_id,
            conversation_id=conversation.id,
            intent="provider_identity",
            question=message,
            response=identity_response,
            status="success",
            idempotency_key=idempotency_key,
        )
        db.add(interaction)
        replayed = await _commit_chat_interaction(db, user_id, idempotency_key)
        if replayed:
            return replayed
        return ChatResponse(
            intent="provider_identity",
            message=identity_response,
            conversation_id=conversation.id,
        )

    correction_pending = None
    if applicable_pending is not None:
        applicable_pending_id = applicable_pending.id
        reply_kind = _classify_pending_reply(message)
        if reply_kind in ("confirm", "reject"):
            choice = reply_kind == "confirm"
            outcome = (
                await action_service.confirm_pending_action(
                    db, user, applicable_pending_id, commit=False
                )
                if choice
                else await action_service.reject_pending_action(
                    db, user, applicable_pending_id, commit=False
                )
            )
            retryable = outcome.get("retryable", False)
            resolved_status = "pending" if retryable else outcome.get("status")
            final_message = _action_response(outcome)
            interaction = AIInteraction(
                user_id=user_id,
                conversation_id=conversation.id,
                intent="task_action_confirmation",
                question=message,
                response=final_message,
                status="success" if outcome.get("status") != "error" else "error",
                tool_used=True,
                tool_name="confirm_pending_action" if choice else "reject_pending_action",
                resolved_action_id=applicable_pending_id,
                resolved_action_status=resolved_status,
                idempotency_key=idempotency_key,
            )
            conversation.updated_at = datetime.now(timezone.utc)
            db.add(interaction)
            replayed = await _commit_chat_interaction(db, user_id, idempotency_key)
            if replayed:
                return replayed
            return ChatResponse(
                intent="task_action_confirmation",
                message=final_message,
                conversation_id=conversation.id,
                resolved_action_id=action_service.opaque_action_reference(
                    user_id, applicable_pending_id
                ),
                resolved_action_status=resolved_status,
                resolved_task_id=(
                    outcome.get("task_id")
                    if isinstance(outcome.get("task_id"), str)
                    else None
                ),
                resolved_title=(
                    outcome.get("title")
                    if isinstance(outcome.get("title"), str)
                    else None
                ),
                resolved_reminder_time=(
                    outcome.get("reminder_time")
                    if isinstance(outcome.get("reminder_time"), str)
                    else None
                ),
                resolved_priority_reminder=(
                    outcome.get("priority_reminder")
                    if isinstance(outcome.get("priority_reminder"), bool)
                    else None
                ),
            )
        elif reply_kind == "clarify":
            return await _reply_pending_clarification(
                db, user_id, conversation, applicable_pending, message, idempotency_key
            )
        elif reply_kind == "correct":
            # Re-propose below through the normal tool path; the old proposal
            # is superseded only when the new one is actually staged.
            correction_pending = applicable_pending
        else:
            # new_action / unrelated: an open clarification draft in this
            # conversation may still own this turn. The visible proposal
            # wins yes/no/cancel ties inside the draft handler.
            draft = await _active_draft_action(db, user_id, conversation.id)
            if draft is not None:
                handled = await _handle_draft_message(
                    db,
                    user,
                    conversation,
                    draft,
                    message,
                    idempotency_key,
                    has_pending=True,
                )
                if handled is not None:
                    return handled
        # new_action / unrelated fall through to normal handling.
    elif latest_is_stale_proposal and _AMBIGUOUS_CONFIRMATION.match(message.strip()):
        final_message = await _stale_proposal_message(db, user_id, recent_turns)
        interaction = AIInteraction(
            user_id=user_id,
            conversation_id=conversation.id,
            intent="task_action_confirmation",
            question=message,
            response=final_message,
            status="success",
            idempotency_key=idempotency_key,
        )
        db.add(interaction)
        replayed = await _commit_chat_interaction(
            db, user_id, idempotency_key
        )
        if replayed:
            return replayed
        return ChatResponse(
            intent="task_action_confirmation",
            message=final_message,
            conversation_id=conversation.id,
        )
    if applicable_pending is None:
        draft = await _active_draft_action(db, user_id, conversation.id)
        if draft is not None:
            handled = await _handle_draft_message(
                db,
                user,
                conversation,
                draft,
                message,
                idempotency_key,
                has_pending=False,
            )
            if handled is not None:
                return handled

    from app.request_metrics import record_chat_timing

    coaching_started_at = time.perf_counter()
    coaching = await assemble_coaching_context(
        db,
        user_id=user_id,
        message=message,
        conversation_id=conversation.id,
        timezone_name=timezone_name,
        preloaded_turns=recent_turns,
        conversation_summary=getattr(conversation, "context_summary", None),
        summary_cursor_id=getattr(
            conversation, "context_summary_through_interaction_id", None
        ),
    )
    record_chat_timing(
        coaching_ms=(time.perf_counter() - coaching_started_at) * 1000
    )
    intent = coaching.intent
    status = "success"
    pending_action_id = None
    pending_action_summary = None
    pending_action_kind = None
    tool_used = False
    tool_name_used = None
    model_input_tokens = None
    model_output_tokens = None
    access = await lock_ai_processing_access(db, user_id)
    if not access.allowed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="AI features are turned off for this account",
        )
    allowed_tool_names = coaching.allowed_tool_names
    allow_tools = coaching.allow_tools
    if correction_pending is not None:
        # A correction always re-proposes through tools. This can only stage:
        # a correction turn necessarily has history (the proposal exchange),
        # so confirmation is always forced and nothing executes directly.
        allow_tools = True
        if correction_pending.tool_name in tool_executor.SUPPORTED_TOOLS:
            allowed_tool_names = allowed_tool_names | {correction_pending.tool_name}
    try:
        model_started_at = time.perf_counter()
        generated = await asyncio.to_thread(
            gemini.generate_chat_response_with_tools,
            coaching.system_prompt,
            coaching.history,
            message,
            allow_tools=allow_tools,
            allowed_tool_names=allowed_tool_names,
            context_payload=coaching.context_payload,
        )
        record_chat_timing(
            model_ms=(time.perf_counter() - model_started_at) * 1000
        )
        model_input_tokens = generated.get("input_tokens")
        model_output_tokens = generated.get("output_tokens")
        logger.info(
            "chat model usage model=%s estimated_input_tokens=%d actual_input_tokens=%s "
            "output_tokens=%s output_budget=%d",
            os.getenv("GEMINI_MODEL", "not-configured"),
            coaching.estimated_input_tokens,
            model_input_tokens,
            model_output_tokens,
            gemini.MAX_OUTPUT_TOKENS,
        )
        tool_call = generated.get("tool_call")
        outcome = None
        if tool_call is None:
            recovered = await _recover_text_action(
                db,
                user,
                conversation.id,
                generated.get("text"),
                coaching,
                allowed_tool_names,
                allow_tools,
                correction_pending,
                message,
            )
            if recovered is None:
                final_message = _safe_model_response(
                    generated.get("text"),
                    action_requested=coaching.plan.action_intent,
                    tool_called=False,
                    tools_offered=allow_tools,
                    pending_open=applicable_pending is not None,
                )
            else:
                tool_name, outcome = recovered
                tool_used = True
                tool_name_used = tool_name
        else:
            raw_tool_name = tool_call.get("name")
            tool_name = raw_tool_name if isinstance(raw_tool_name, str) else ""
            tool_used = True
            tool_name_used = tool_name
            arguments = tool_call.get("args")
            if not isinstance(arguments, dict):
                arguments = {}
            outcome = None
            if (
                correction_pending is not None
                and tool_name == correction_pending.tool_name
            ):
                # A correction merges into the open proposal so untouched
                # fields survive; None falls through to fresh staging.
                outcome = await action_service.apply_correction(
                    db,
                    user,
                    correction_pending.id,
                    tool_name,
                    arguments,
                    message,
                )
            if outcome is None:
                outcome = await action_service.handle_tool_call(
                    db,
                    user=user,
                    conversation_id=conversation.id,
                    tool_name=tool_name,
                    arguments=arguments,
                    eligible=(
                        allow_tools
                        and tool_name in allowed_tool_names
                    ),
                    force_confirmation=coaching.require_confirmation,
                    request_message=coaching.action_request_message,
                )
        if outcome is not None:
            if outcome.get("status") in (
                "awaiting_confirmation",
                "awaiting_selection",
            ):
                pending_action_id = UUID(outcome["pending_action_id"])
                pending_action_summary = sanitize_assistant_response(outcome["summary"])
                pending_action_kind = outcome.get("kind")
                final_message = _action_response(outcome)
            else:
                status = outcome.get("status")
                final_message = _action_response(outcome)
    except Exception as error:
        await db.rollback()
        failure = classify_ai_failure(error)
        logger.error(
            "AI chat failed category=%s request_id=%s",
            failure.code,
            request_id,
        )
        raise AIRequestError(failure, request_id) from error

    if correction_pending is not None and pending_action_id is None:
        # No replacement was staged: keep the old proposal and say so,
        # threading the validator's specific question when there is one.
        return await _reply_pending_clarification(
            db, user_id, conversation, correction_pending, message, idempotency_key,
            question=(
                outcome.get("question")
                if isinstance(outcome, dict)
                else None
            ),
        )
    superseded_action_id = None
    if (
        correction_pending is not None
        and pending_action_id is not None
        # A no-op correction returns the same row: nothing to supersede.
        and pending_action_id != correction_pending.id
    ):
        await action_service.reject_pending_action(
            db, user, correction_pending.id, commit=False,
            outcome_extra={"superseded": True},
            superseded=True,
        )
        superseded_action_id = correction_pending.id

    conversation.updated_at = datetime.now(timezone.utc)
    interaction = AIInteraction(
        user_id=user_id,
        conversation_id=conversation.id,
        pending_action_id=pending_action_id,
        resolved_action_id=superseded_action_id,
        resolved_action_status="superseded" if superseded_action_id else None,
        intent=intent,
        question=message,
        response=final_message,
        context_used=coaching.context_used,
        context_size=len(coaching.context_used),
        context_richness=coaching.freshness.tier.value,
        tool_used=tool_used,
        tool_name=tool_name_used,
        input_tokens=model_input_tokens,
        output_tokens=model_output_tokens,
        status=status,
        idempotency_key=idempotency_key,
    )
    db.add(interaction)
    replayed = await _commit_chat_interaction(db, user_id, idempotency_key)
    if replayed:
        return replayed
    # Indexable conversations are picked up by the hourly maintenance
    # sweep; no dispatch here.
    memory_sources = _filter_memory_sources(coaching, final_message, timezone_name)
    return ChatResponse(
        intent=intent,
        message=final_message,
        suggested_actions=[],
        conversation_id=conversation.id,
        pending_action_id=(
            action_service.opaque_action_reference(user_id, pending_action_id)
            if pending_action_id
            else None
        ),
        pending_action_summary=pending_action_summary,
        pending_action_kind=pending_action_kind,
        resolved_action_id=(
            action_service.opaque_action_reference(user_id, superseded_action_id)
            if superseded_action_id
            else None
        ),
        resolved_action_status="rejected" if superseded_action_id else None,
        memory_sources=memory_sources,
    )
