import logging
import os
import re
import time
import uuid

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.request_metrics import SLOW_REQUEST_MS, query_count, reset_query_count
from app.users.dependencies import get_current_user
from app.users.models import User
from app.braindump.routers import router as braindump_router
from app.checkins.routers import router as checkins_router
from app.tasks.routers import router as tasks_router
from app.users.routers import router as users_router
from app.users.security import limiter
from app.ai.routers import router as ai_router
from app.wins.routers import router as wins_router
from app.memory.routers import router as memory_router
from app.ai.errors import AIRequestError


logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("change_backend")


def _docs_kwargs() -> dict:
    """Disable Swagger/ReDoc/OpenAPI routes in hosted environments.

    Local development keeps documentation. Hosting must set
    APP_ENV=production (staging and hosted behave the same).
    """
    if os.getenv("APP_ENV", "development").strip().lower() in {
        "production",
        "staging",
        "hosted",
    }:
        return {"docs_url": None, "redoc_url": None, "openapi_url": None}
    return {}


app = FastAPI(**_docs_kwargs())

# Native mobile clients are unaffected by CORS. Browser callers are limited to
# local Expo web development plus any production web origins supplied via
# CORS_EXTRA_ORIGINS (comma-separated). Never use "*" here: it silently drops
# credentials and over-permits browser access.
CORS_EXTRA_ORIGINS = [
    origin.strip()
    for origin in os.getenv("CORS_EXTRA_ORIGINS", "").split(",")
    if origin.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:8081",
        "http://127.0.0.1:8081",
        "http://localhost:19006",
        "http://127.0.0.1:19006",
        *CORS_EXTRA_ORIGINS,
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(users_router)
app.include_router(tasks_router)
app.include_router(braindump_router)
app.include_router(checkins_router)
app.include_router(ai_router)
app.include_router(wins_router)
app.include_router(memory_router)

@app.middleware("http")
async def log_requests(request: Request, call_next):
    provided_id = request.headers.get("x-request-id", "")
    request_id = (
        provided_id
        if re.fullmatch(r"[A-Za-z0-9._-]{1,64}", provided_id)
        else str(uuid.uuid4())
    )
    request.state.request_id = request_id
    reset_query_count()
    start_time = time.perf_counter()
    response = await call_next(request)
    response.headers["X-Request-ID"] = request_id
    duration_ms = round((time.perf_counter() - start_time) * 1000, 2)
    response.headers["X-Response-Time-MS"] = str(duration_ms)
    # Route template, not the raw path: identifiers stay out of the logs.
    route = request.scope.get("route")
    logged_path = getattr(route, "path", None) or request.url.path
    queries = query_count()
    logger.info(
        "%s %s -> %s in %.2fms queries=%d",
        request.method,
        logged_path,
        response.status_code,
        duration_ms,
        queries,
    )
    if duration_ms > SLOW_REQUEST_MS:
        logger.warning(
            "SLOW %s %s -> %s in %.2fms queries=%d request_id=%s",
            request.method,
            logged_path,
            response.status_code,
            duration_ms,
            queries,
            request_id,
        )
    return response


app.state.limiter = limiter


@app.exception_handler(RateLimitExceeded)
async def rate_limit_exceeded_handler(request: Request, exc: RateLimitExceeded):
    request_id = getattr(request.state, "request_id", "unknown")
    return JSONResponse(
        status_code=429,
        headers={"X-Request-ID": request_id},
        content={
            "code": "rate_limited",
            "message": "Too many requests. Please wait a moment and try again.",
            "request_id": request_id,
        },
    )


@app.exception_handler(AIRequestError)
async def ai_request_error_handler(request: Request, exc: AIRequestError):
    logger.error(
        "AI request failed category=%s request_id=%s",
        exc.info.code,
        exc.request_id,
    )
    return JSONResponse(
        status_code=exc.info.status_code,
        headers={"X-Request-ID": exc.request_id},
        content={
            "code": exc.info.code,
            "message": exc.info.message,
            "request_id": exc.request_id,
        },
    )

@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    request_id = getattr(request.state, "request_id", "unknown")
    logger.error(
        "Unhandled request failure request_id=%s error_type=%s",
        request_id,
        type(exc).__name__,
    )
    return JSONResponse(
        status_code=500,
        headers={"X-Request-ID": request_id},
        content={
            "code": "backend_error",
            "message": "Elvyn couldn't complete that request. Please try again.",
            "request_id": request_id,
        },
    )



@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/health/ready")
@limiter.limit("30/minute")
async def health_ready(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        await db.execute(select(1))
    except SQLAlchemyError:
        logger.error("Database readiness probe failed")
        return JSONResponse(
            status_code=503,
            content={"status": "not_ready"},
        )
    return {"status": "ready"}


@app.get("/health/db")
@limiter.limit("30/minute")
async def health_db(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await db.execute(select(1))
    return {"database": "ok"}
