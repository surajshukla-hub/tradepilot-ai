from __future__ import annotations

import logging
import time
import uuid
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import IntegrityError, OperationalError
from starlette.exceptions import HTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from ..core.config import get_settings
from ..core.errors import AppError
from ..core.logging import correlation_id, log, setup_logging
from ..services import registry  # noqa: F401  (registers job types)
from . import auth, crm, knowledge, operations, organizations, outreach, products, research, sourcing

CSP = ("default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; font-src 'self'; object-src 'none'; "
       "base-uri 'none'; frame-ancestors 'none'; form-action 'self'")


def error(status: int, code: str, message: str, *, fields=None, details=None, retryable=False) -> JSONResponse:
    from ..services.common import jsonable
    return JSONResponse({"error": {"code": code, "message": message, "fields": fields, "details": jsonable(details), "retryable": retryable, "correlation_id": correlation_id.get()}}, status)


@asynccontextmanager
async def lifespan(_: FastAPI):
    from ..db.guard import check_database
    check_database()
    yield


def create_app() -> FastAPI:
    s = get_settings()
    setup_logging(s.log_level)
    app = FastAPI(title="TradePilot AI", version="1.0.0", docs_url="/api/docs" if s.app_mode == "demo" else None, redoc_url=None, openapi_url="/api/openapi.json", lifespan=lifespan,
                  description="Send the X-Organization-ID header with every scoped request, and X-CSRF-Token (from /auth/me) with every change.")

    @app.middleware("http")
    async def envelope(request: Request, call_next):
        correlation_id.set(uuid.uuid4().hex[:12])
        started = time.monotonic()
        length = request.headers.get("content-length")
        limit = s.max_upload_bytes + 1_000_000 if "multipart/" in request.headers.get("content-type", "") else 2_000_000
        origin = request.headers.get("origin")
        if (length and (not length.isdigit() or int(length) > limit)) or (request.method in ("POST", "PUT", "PATCH") and length is None and "chunked" in request.headers.get("transfer-encoding", "")):
            response = error(413, "too_large", "The request is too large")
        elif request.method not in ("GET", "HEAD", "OPTIONS") and origin and urlsplit(origin).netloc != request.headers.get("host") and origin.rstrip("/") != s.public_base_url.rstrip("/"):
            response = error(403, "bad_origin", "Requests from other sites are not accepted")
        else:
            response = await call_next(request)
        response.headers.update({"X-Correlation-ID": correlation_id.get(), "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "same-origin", "Permissions-Policy": "camera=(), microphone=(), geolocation=()"})
        if not request.url.path.startswith("/api/docs"):
            response.headers["Content-Security-Policy"] = CSP
        if request.url.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
            log("api", logging.INFO, f"{request.method} {request.url.path}", status=response.status_code, ms=int((time.monotonic() - started) * 1000))
        if s.cookie_secure:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        return response

    app.add_middleware(TrustedHostMiddleware, allowed_hosts=s.host_list)

    @app.exception_handler(AppError)
    async def on_app_error(_, exc: AppError):
        return error(exc.status, exc.code, exc.message, fields=exc.fields, details=exc.details, retryable=exc.retryable)

    @app.exception_handler(RequestValidationError)
    async def on_invalid(_, exc: RequestValidationError):
        fields = {".".join(str(p) for p in e["loc"] if p not in ("body", "query", "path")) or "request": e["msg"].removeprefix("Value error, ") for e in exc.errors()}
        return error(422, "validation_failed", "Check the marked fields: " + "; ".join(f"{k}: {v}" for k, v in list(fields.items())[:4]), fields=fields)

    @app.exception_handler(HTTPException)
    async def on_http(_, exc: HTTPException):
        return error(exc.status_code, {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "http_error"), str(exc.detail))

    @app.exception_handler(IntegrityError)
    async def on_integrity(_, exc: IntegrityError):
        log("api", logging.WARNING, "Integrity conflict", constraint=getattr(getattr(exc.orig, "diag", None), "constraint_name", None))
        return error(409, "conflict", "This record already exists or is still in use")

    @app.exception_handler(OperationalError)
    async def on_database(_, exc: OperationalError):
        log("api", logging.ERROR, "Database unavailable", error=type(exc.orig).__name__)
        return error(503, "database_unavailable", "The database is not available. Try again in a moment.", retryable=True)

    @app.exception_handler(Exception)
    async def on_crash(_, exc: Exception):
        logging.getLogger("api").error("Unhandled error", exc_info=exc)
        return error(500, "internal_error", "Something went wrong on the server. Quote the correlation ID when you report it.")

    for module in (auth, organizations, research, products, crm, outreach, sourcing, knowledge, operations):
        app.include_router(module.router, prefix="/api/v1")

    @app.get("/health/live", include_in_schema=False)
    def live():
        return {"status": "ok"}

    @app.get("/health/ready", include_in_schema=False)
    def ready():
        from ..db.guard import readiness
        state = readiness()
        return JSONResponse(state, 200 if state["status"] == "ok" else 503)

    if s.static_dir and (s.static_dir / "index.html").exists():
        app.mount("/assets", StaticFiles(directory=s.static_dir / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str):
            if path.startswith(("api/", "health/")):
                return error(404, "not_found", "Not found")
            return FileResponse(s.static_dir / "index.html", headers={"Cache-Control": "no-cache"})
    return app
