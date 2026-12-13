"""Per-request operational metrics: durations and statement counts only.

No content is ever recorded here: no messages, titles, prompts, audio,
tokens, or personal data. Callers log route templates
("/api/tasks/{task_id}") instead of raw paths so identifiers never reach
the logs either. The counter lives in a ContextVar, so concurrent
requests and jobs never share it.
"""

from contextvars import ContextVar

SLOW_REQUEST_MS = 1000.0

_query_count: ContextVar[int] = ContextVar("elvyn_request_query_count", default=0)


def reset_query_count() -> None:
    _query_count.set(0)


def note_query() -> None:
    _query_count.set(_query_count.get() + 1)


def query_count() -> int:
    return _query_count.get()
