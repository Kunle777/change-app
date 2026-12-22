"""Separates four concerns that used to be tangled in `allow_tools = not memory.memories`:

1. Retrieval     - supplies labelled, untrusted data. Never decides tool access.
2. Eligibility   - tools are offered only when the user's CURRENT message asks for a
                   task change (deterministic check). Memory has no say.
3. Authorization - enforced server-side in tool_executor/action_service: task IDs must
                   belong to the user; update/cancel always need confirmation.
4. Confirmation  - the PendingAction flow. On a turn where saved entries or earlier-chat
                   excerpts were injected, create_task also goes through it, so injected
                   text can never silently create a task.
"""
from dataclasses import dataclass
import re

from app.ai.intent_router import SourcePlan
from app.memory.retrieval import RetrievalResult


@dataclass(frozen=True)
class ToolDecision:
    offer_tools: bool
    require_confirmation: bool
    reason: str
    allowed_tool_names: frozenset[str]


_DELETE_ACTION = re.compile(r"\b(cancel|delete|remove)\b", re.I)
_COMPLETE_ACTION = re.compile(
    r"\bmark(?:ed|ing)?\b.{0,30}\b(done|complete[d]?|finished)\b"
    r"|\bcheck(?:ed|ing)?\s+off\b"
    r"|\b(?:i(?:'ve| have)?\s+)?(?:finished|completed)\b"
    r"|\bi(?:'m| am)\s+done with\b",
    re.I,
)
_UPDATE_ACTION = re.compile(
    r"\b(reschedule|move|push back|change|update|postpone|"
    r"set .*priority|change .*priority|mark .*priority|"
    # "Make it high priority" / "Bump this to low priority" name a level,
    # so they cannot be "make my priority list"-style creations. The level
    # qualifier keeps those creations routed to create_task below.
    r"make .{0,30}\b(high|medium|low)\b.{0,10}\bpriority\b|"
    r"bump .{0,30}\b(high|medium|low)\b.{0,10}\bpriority\b)\b",
    re.I,
)
_CREATE_ACTION = re.compile(
    r"\b(add|create|make|schedule|remind me|don't let me forget|note (this|that))\b",
    re.I,
)


def _tools_for_action(message: str) -> frozenset[str]:
    if _DELETE_ACTION.search(message):
        return frozenset({"delete_task"})
    if _COMPLETE_ACTION.search(message):
        return frozenset({"complete_task"})
    if _UPDATE_ACTION.search(message):
        return frozenset({"update_task"})
    if _CREATE_ACTION.search(message):
        return frozenset({"create_task"})
    return frozenset({"create_task", "update_task"})


def decide_tools(
    plan: SourcePlan,
    memory: RetrievalResult,
    *,
    untrusted_context: bool = False,
    action_message: str = "",
) -> ToolDecision:
    if not plan.action_intent:
        return ToolDecision(False, False, "no_action_intent", frozenset())
    allowed_tool_names = _tools_for_action(action_message)
    if memory.memories or untrusted_context:
        return ToolDecision(True, True, "action_with_untrusted_context", allowed_tool_names)
    return ToolDecision(True, False, "action", allowed_tool_names)
