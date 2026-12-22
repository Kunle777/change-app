"""Privacy-safe request, SQL, and connection-pool measurements."""

import logging
import re
import time
import uuid
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from sqlalchemy import event
from sqlalchemy.engine import Connection
from sqlalchemy.pool import AsyncAdaptedQueuePool, QueuePool
from starlette.routing import Match
from starlette.types import ASGIApp, Message, Receive, Scope, Send

SLOW_REQUEST_MS = 1000.0
logger = logging.getLogger("change_backend")


@dataclass
class RequestMetrics:
    """Mutable so task-local context copies share the same request counters."""

    started_at: float
    sql_queries: int = 0
    sql_failed: int = 0
    sql_total_ms: float = 0.0
    sql_max_ms: float = 0.0
    pool_checkouts: int = 0
    pool_checkout_total_ms: float = 0.0
    pool_checkout_max_ms: float = 0.0
    pool_checkins: int = 0
    pool_connection_held_total_ms: float = 0.0
    pool_connection_held_max_ms: float = 0.0
    auth_total_ms: float = 0.0
    auth_verify_ms: float = 0.0
    jwks_lookup_ms: float = 0.0
    chat_coaching_ms: float = 0.0
    chat_model_ms: float = 0.0
    response_start_ms: float | None = None
    response_body_ms: float | None = None


_request_metrics: ContextVar[RequestMetrics | None] = ContextVar(
    "elvyn_request_metrics", default=None
)
_SQL_START_TIMES_KEY = "_elvyn_sql_start_times"
_POOL_CHECKED_OUT_AT_KEY = "_elvyn_checked_out_at"


def current_request_metrics() -> RequestMetrics | None:
    return _request_metrics.get()


def query_count() -> int:
    metrics = current_request_metrics()
    return metrics.sql_queries if metrics is not None else 0


def record_sql_execution(duration_ms: float, *, failed: bool = False) -> None:
    metrics = current_request_metrics()
    if metrics is None:
        return
    metrics.sql_queries += 1
    metrics.sql_total_ms += duration_ms
    metrics.sql_max_ms = max(metrics.sql_max_ms, duration_ms)
    if failed:
        metrics.sql_failed += 1


def record_pool_checkout(duration_ms: float) -> None:
    metrics = current_request_metrics()
    if metrics is None:
        return
    metrics.pool_checkouts += 1
    metrics.pool_checkout_total_ms += duration_ms
    metrics.pool_checkout_max_ms = max(metrics.pool_checkout_max_ms, duration_ms)


def record_pool_checkin(duration_ms: float) -> None:
    metrics = current_request_metrics()
    if metrics is None:
        return
    metrics.pool_checkins += 1
    metrics.pool_connection_held_total_ms += duration_ms
    metrics.pool_connection_held_max_ms = max(
        metrics.pool_connection_held_max_ms, duration_ms
    )


def record_auth_timing(
    *,
    auth_total_ms: float = 0.0,
    auth_verify_ms: float = 0.0,
    jwks_lookup_ms: float = 0.0,
) -> None:
    metrics = current_request_metrics()
    if metrics is None:
        return
    metrics.auth_total_ms += auth_total_ms
    metrics.auth_verify_ms += auth_verify_ms
    metrics.jwks_lookup_ms += jwks_lookup_ms


def record_chat_timing(
    *,
    coaching_ms: float = 0.0,
    model_ms: float = 0.0,
) -> None:
    """Split one chat turn into context assembly vs model generation.

    On the unary chat endpoint, time-to-first-visible-text equals the
    total: these fields show where that total goes instead.
    """
    metrics = current_request_metrics()
    if metrics is None:
        return
    metrics.chat_coaching_ms += coaching_ms
    metrics.chat_model_ms += model_ms


class _CheckoutTimingMixin:
    """Measure elapsed time spent acquiring a connection from a SQLAlchemy pool."""

    def connect(self):
        started_at = time.perf_counter()
        try:
            return super().connect()
        finally:
            record_pool_checkout((time.perf_counter() - started_at) * 1000)


class InstrumentedQueuePool(_CheckoutTimingMixin, QueuePool):
    """Synchronous counterpart used by local instrumentation tests."""


class InstrumentedAsyncAdaptedQueuePool(_CheckoutTimingMixin, AsyncAdaptedQueuePool):
    """The normal async queue pool with checkout acquisition timing."""


def _before_cursor_execute(
    connection: Connection,
    cursor: Any,
    statement: str,
    parameters: Any,
    context: Any,
    executemany: bool,
) -> None:
    connection.info.setdefault(_SQL_START_TIMES_KEY, []).append(time.perf_counter())


def _finish_sql(connection: Connection, *, failed: bool = False) -> None:
    starts = connection.info.get(_SQL_START_TIMES_KEY)
    if not starts:
        return
    started_at = starts.pop()
    if not starts:
        connection.info.pop(_SQL_START_TIMES_KEY, None)
    record_sql_execution((time.perf_counter() - started_at) * 1000, failed=failed)


def _after_cursor_execute(
    connection: Connection,
    cursor: Any,
    statement: str,
    parameters: Any,
    context: Any,
    executemany: bool,
) -> None:
    _finish_sql(connection)


def _handle_sql_error(exception_context: Any) -> None:
    connection = exception_context.connection
    if connection is not None:
        _finish_sql(connection, failed=True)


def _on_pool_checkout(dbapi_connection: Any, connection_record: Any, proxy: Any) -> None:
    connection_record.info[_POOL_CHECKED_OUT_AT_KEY] = time.perf_counter()


def _on_pool_checkin(dbapi_connection: Any, connection_record: Any) -> None:
    started_at = connection_record.info.pop(_POOL_CHECKED_OUT_AT_KEY, None)
    if started_at is not None:
        record_pool_checkin((time.perf_counter() - started_at) * 1000)


def instrument_engine(engine: Any) -> None:
    """Instrument an Engine or AsyncEngine without observing SQL contents."""
    sync_engine = getattr(engine, "sync_engine", engine)
    listeners = (
        (sync_engine, "before_cursor_execute", _before_cursor_execute),
        (sync_engine, "after_cursor_execute", _after_cursor_execute),
        (sync_engine, "handle_error", _handle_sql_error),
        (sync_engine.pool, "checkout", _on_pool_checkout),
        (sync_engine.pool, "checkin", _on_pool_checkin),
    )
    for target, name, listener in listeners:
        if not event.contains(target, name, listener):
            event.listen(target, name, listener)


def _request_id(scope: Scope) -> str:
    provided_id = next(
        (
            value.decode("ascii", "ignore")
            for name, value in scope.get("headers", [])
            if name.lower() == b"x-request-id"
        ),
        "",
    )
    if re.fullmatch(r"[A-Za-z0-9._-]{1,64}", provided_id):
        return provided_id
    return str(uuid.uuid4())


def _route_template(scope: Scope, router: Any = None) -> str:
    route = scope.get("route")
    path = getattr(route, "path", None)
    if isinstance(path, str):
        return path

    router = router or getattr(scope.get("app"), "router", None)
    for candidate in getattr(router, "routes", ()):
        if hasattr(candidate, "matches"):
            match, _ = candidate.matches(scope)
            if match is Match.FULL:
                route_path = getattr(candidate, "path", None)
                if isinstance(route_path, str):
                    return route_path
    return "unmatched"


class RequestMetricsMiddleware:
    """Pure ASGI middleware measuring response start and final body send."""

    def __init__(self, app: ASGIApp, router: Any = None):
        self.app = app
        self.router = router

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        metrics = RequestMetrics(started_at=time.perf_counter())
        request_id = _request_id(scope)
        state = scope.setdefault("state", {})
        state["request_id"] = request_id
        token = _request_metrics.set(metrics)
        status_code: int | str = "incomplete"
        first_body_at: float | None = None
        body_completed_at: float | None = None

        async def send_with_metrics(message: Message) -> None:
            nonlocal status_code, first_body_at, body_completed_at
            outgoing = message
            message_type = message["type"]
            if message_type == "http.response.start":
                status_code = message["status"]
                metrics.response_start_ms = (
                    time.perf_counter() - metrics.started_at
                ) * 1000
                headers = [
                    (name, value)
                    for name, value in message.get("headers", [])
                    if name.lower()
                    not in {b"x-request-id", b"x-response-start-time-ms"}
                ]
                headers.extend(
                    [
                        (b"x-request-id", request_id.encode("ascii")),
                        (
                            b"x-response-start-time-ms",
                            f"{metrics.response_start_ms:.2f}".encode("ascii"),
                        ),
                    ]
                )
                outgoing = {**message, "headers": headers}
            elif message_type in {"http.response.body", "http.response.pathsend"}:
                if first_body_at is None:
                    first_body_at = time.perf_counter()

            await send(outgoing)

            if message_type == "http.response.body" and not message.get(
                "more_body", False
            ):
                body_completed_at = time.perf_counter()
            elif message_type == "http.response.pathsend":
                body_completed_at = time.perf_counter()

            if first_body_at is not None and body_completed_at is not None:
                metrics.response_body_ms = (body_completed_at - first_body_at) * 1000

        try:
            await self.app(scope, receive, send_with_metrics)
        finally:
            finished_at = body_completed_at or time.perf_counter()
            total_ms = (finished_at - metrics.started_at) * 1000
            response_start_ms = (
                "n/a"
                if metrics.response_start_ms is None
                else f"{metrics.response_start_ms:.2f}"
            )
            response_body_ms = (
                "n/a"
                if metrics.response_body_ms is None
                else f"{metrics.response_body_ms:.2f}"
            )
            route = _route_template(scope, self.router)
            message = (
                "%s %s -> %s request_id=%s total_ms=%.2f "
                "response_start_ms=%s response_body_ms=%s body_complete=%s "
                "sql_queries=%d sql_failed=%d sql_ms=%.2f sql_max_ms=%.2f "
                "pool_checkouts=%d pool_checkout_ms=%.2f pool_checkout_max_ms=%.2f "
                "pool_checkins=%d pool_connection_held_ms=%.2f "
                "pool_connection_held_max_ms=%.2f auth_ms=%.2f "
                "auth_verify_ms=%.2f jwks_lookup_ms=%.2f "
                "chat_coaching_ms=%.2f chat_model_ms=%.2f"
            )
            args = (
                scope.get("method", "UNKNOWN"),
                route,
                status_code,
                request_id,
                total_ms,
                response_start_ms,
                response_body_ms,
                body_completed_at is not None,
                metrics.sql_queries,
                metrics.sql_failed,
                metrics.sql_total_ms,
                metrics.sql_max_ms,
                metrics.pool_checkouts,
                metrics.pool_checkout_total_ms,
                metrics.pool_checkout_max_ms,
                metrics.pool_checkins,
                metrics.pool_connection_held_total_ms,
                metrics.pool_connection_held_max_ms,
                metrics.auth_total_ms,
                metrics.auth_verify_ms,
                metrics.jwks_lookup_ms,
                metrics.chat_coaching_ms,
                metrics.chat_model_ms,
            )
            logger.info(message, *args)
            if total_ms > SLOW_REQUEST_MS:
                logger.warning("SLOW " + message, *args)
            _request_metrics.reset(token)
