"""Conservative complete-request token budgeting for Gemini chat prompts."""

import math
from dataclasses import dataclass, field

# Gemini 3.5 Flash-Lite supports a much larger context window. This app-level
# ceiling is intentionally lower: it accommodates 24 substantial exchanges,
# structured coaching context, and a safety margin without paying for the
# model's full million-token window on every turn.
MAX_TOTAL_REQUEST_TOKENS = 24_576
MAX_OUTPUT_TOKENS = 512
MAX_INPUT_TOKENS = MAX_TOTAL_REQUEST_TOKENS - MAX_OUTPUT_TOKENS
MAX_SUMMARY_OUTPUT_TOKENS = 2_048
MAX_SUMMARY_INPUT_TOKENS = MAX_TOTAL_REQUEST_TOKENS - MAX_SUMMARY_OUTPUT_TOKENS
_BYTES_PER_ESTIMATED_TOKEN = 3
_ESTIMATE_SAFETY_FACTOR = 1.15


def estimate_text_tokens(value: str) -> int:
    if not value:
        return 0
    estimated = len(value.encode("utf-8")) / _BYTES_PER_ESTIMATED_TOKEN
    return math.ceil(estimated * _ESTIMATE_SAFETY_FACTOR)


def estimate_request_tokens(*segments: str, message_count: int = 0) -> int:
    return sum(estimate_text_tokens(segment) for segment in segments) + message_count * 12


@dataclass
class Block:
    name: str
    priority: float  # lower = kept longest
    items: list[str]
    min_items: int = 0  # never trimmed below this many items
    header: str = ""


@dataclass
class BudgetResult:
    kept: dict[str, int]
    omitted: dict[str, int] = field(default_factory=dict)
    total_tokens: int = 0
    over_budget: bool = False


def block_size(block: Block, count: int) -> int:
    if count <= 0:
        return estimate_request_tokens(block.header) if block.header else 0
    return estimate_request_tokens(
        block.header,
        *block.items[:count],
        message_count=count + (1 if block.header else 0),
    )


def fit_blocks(
    blocks: list[Block],
    budget: int = MAX_INPUT_TOKENS,
    *,
    fixed_tokens: int = 0,
) -> BudgetResult:
    kept = {block.name: len(block.items) for block in blocks}
    by_name = {block.name: block for block in blocks}

    def total() -> int:
        return fixed_tokens + sum(
            block_size(by_name[name], count) for name, count in kept.items()
        )

    for name, block in by_name.items():
        if not block.items and block.header:
            kept[name] = 0

    order = sorted(blocks, key=lambda block: block.priority, reverse=True)
    while total() > budget:
        for block in order:
            if kept[block.name] > block.min_items:
                kept[block.name] -= 1
                break
        else:
            break

    omitted = {
        block.name: len(block.items) - kept[block.name]
        for block in blocks
        if len(block.items) - kept[block.name] > 0
    }
    current = total()
    return BudgetResult(
        kept=kept,
        omitted=omitted,
        total_tokens=current,
        over_budget=current > budget,
    )


OMISSION_NOTE = (
    "Note: some lower-priority context was left out to keep this short "
    "({parts}). Do not claim to have shown a complete list; say so if completeness matters."
)


def omission_note(omitted: dict[str, int]) -> str:
    if not omitted:
        return ""
    parts = ", ".join(f"{count} {name.replace('_', ' ')}" for name, count in omitted.items())
    return OMISSION_NOTE.format(parts=parts)
