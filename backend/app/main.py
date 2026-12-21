import asyncio
import logging
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.background import BackgroundTask, BackgroundTasks

from app.api.v1.auth import admin_users, protected, public
from app.api.v1.notices import admin_notices, public_notices
from app.api.v1.notifications import admin_notifications
from app.api.v1.question_reviews import admin_question_reviews
from app.api.v1.router import router
from app.api.v1.web_push import router as web_push_router
from app.core.config import Settings, get_settings
from app.core.http_security import (
    FixedWindowRateLimiter,
    is_authentication_request,
    is_problem_data_request,
    rate_limit_keys,
)
from app.services.auth import revoke_active_sessions
from app.services.maintenance import enforce_scheduled_maintenance
from app.services.notifications import record_server_failure

logger = logging.getLogger(__name__)
LOCAL_ORIGIN_REGEX = r"https?://(?:localhost|127\.0\.0\.1|10(?:\.\d{1,3}){3}|192\.168(?:\.\d{1,3}){2}|172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2})(?::\d+)?"


def secure_api_response(request: Request, response: Response) -> Response:
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    return response


async def request_context(request: Request, call_next):
    request_id = str(uuid4()); started = time.perf_counter()
    try: response = await call_next(request)
    except Exception:
        logger.exception("Unhandled request error", extra={"request_id": request_id})
        response = JSONResponse(status_code=500, content={"detail": "Internal server error", "request_id": request_id})
    response.headers["x-request-id"] = request_id; response.headers["x-response-time-ms"] = f"{(time.perf_counter()-started)*1000:.2f}"
    if response.status_code >= 500 and request.url.path.startswith('/api/'):
        route = getattr(request.scope.get('route'), 'path', '/api/unknown')
        task = BackgroundTask(record_server_failure, request.method, route, response.status_code, request_id)
        if response.background is None:
            response.background = task
        else:
            response.background = BackgroundTasks([response.background, task])
    return secure_api_response(request, response)


def create_app(
    settings: Settings | None = None,
    session_revoker: Callable[[], int] | None = None,
    maintenance_runner: Callable[[], int | None] | None = None,
    push_runner: Callable[[], int] | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    production = settings.app_env.strip().lower() == "production"

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        if (
            settings.auth_required
            and session_revoker is not None
            and not getattr(application.state, "disable_startup_session_revocation", False)
        ):
            revoked_count = session_revoker()
            logger.info("Revoked active authentication sessions on startup", extra={"revoked_count": revoked_count})
        scheduler: asyncio.Task[None] | None = None
        push_scheduler: asyncio.Task[None] | None = None
        if (
            maintenance_runner is not None
            and not getattr(application.state, "disable_maintenance_scheduler", False)
        ):
            async def run_scheduler() -> None:
                while True:
                    try:
                        await asyncio.to_thread(maintenance_runner)
                    except Exception:
                        logger.exception("Scheduled maintenance transition failed")
                        await asyncio.to_thread(record_server_failure, 'JOB', '/maintenance/scheduler', 500, str(uuid4()))
                    await asyncio.sleep(settings.maintenance_poll_seconds)

            scheduler = asyncio.create_task(run_scheduler())
        if push_runner is not None and settings.web_push_vapid_private_key_file and settings.web_push_vapid_public_key and settings.web_push_vapid_subject:
            async def run_push_scheduler() -> None:
                while True:
                    try:
                        await asyncio.to_thread(push_runner)
                    except Exception:  # noqa: BLE001 - retryable background delivery must not stop the app.
                        logger.warning('Administrator push delivery job failed')
                    await asyncio.sleep(settings.web_push_poll_seconds)
            push_scheduler = asyncio.create_task(run_push_scheduler())
        try:
            yield
        finally:
            if push_scheduler is not None:
                push_scheduler.cancel()
                with suppress(asyncio.CancelledError):
                    await push_scheduler
            if scheduler is not None:
                scheduler.cancel()
                with suppress(asyncio.CancelledError):
                    await scheduler

    application = FastAPI(
        title=settings.app_name,
        debug=settings.app_debug and not production,
        docs_url=None if production else "/docs",
        redoc_url=None if production else "/redoc",
        openapi_url=None if production else "/openapi.json",
        lifespan=lifespan,
    )
    limiter = FixedWindowRateLimiter(
        settings.question_rate_limit_requests,
        settings.question_rate_limit_window_seconds,
    )
    auth_limiter = FixedWindowRateLimiter(
        settings.auth_rate_limit_requests,
        settings.auth_rate_limit_window_seconds,
    )

    @application.middleware("http")
    async def protect_problem_data(request: Request, call_next):
        if production and request.url.path.startswith("/api/") and request.method in {
            "POST", "PUT", "PATCH", "DELETE",
        }:
            origin = request.headers.get("origin", "").rstrip("/")
            fetch_site = request.headers.get("sec-fetch-site", "").lower()
            expected_origin = settings.frontend_origin.rstrip("/")
            if (origin and origin != expected_origin) or fetch_site == "cross-site":
                return secure_api_response(
                    request,
                    JSONResponse(status_code=403, content={"detail": "허용되지 않은 요청 출처입니다"}),
                )
        active_limiter = auth_limiter if is_authentication_request(request) else limiter
        rate_prefix = "auth:" if is_authentication_request(request) else "data:"
        if is_problem_data_request(request) or is_authentication_request(request):
            for key in rate_limit_keys(request, settings.proxy_trusted_ips):
                allowed, retry_after = active_limiter.consume(f"{rate_prefix}{key}")
                if not allowed:
                    return secure_api_response(request, JSONResponse(
                        status_code=429,
                        content={"detail": "Too many problem-data requests"},
                        headers={"Retry-After": str(retry_after)},
                    ))
        response = await call_next(request)
        return secure_api_response(request, response)
    application.add_middleware(
        CORSMiddleware,
        allow_origins=[settings.frontend_origin],
        allow_origin_regex=LOCAL_ORIGIN_REGEX if settings.cors_allow_local_network else None,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    application.middleware("http")(request_context)
    application.include_router(public, prefix="/api/v1")
    application.include_router(public_notices, prefix="/api/v1")
    application.include_router(protected, prefix="/api/v1")
    application.include_router(admin_users, prefix="/api/v1")
    application.include_router(admin_notices, prefix="/api/v1")
    application.include_router(admin_notifications, prefix="/api/v1")
    application.include_router(admin_question_reviews, prefix="/api/v1")
    application.include_router(web_push_router, prefix="/api/v1")
    application.include_router(router, prefix="/api/v1")
    return application


def deliver_configured_push() -> int:
    from app.db.session import SessionLocal
    from app.services.web_push import deliver_push_batch
    return deliver_push_batch(SessionLocal)


app = create_app(
    session_revoker=revoke_active_sessions,
    maintenance_runner=enforce_scheduled_maintenance,
    push_runner=deliver_configured_push,
)
