"""Request audit logging middleware."""
from __future__ import annotations
import logging
import time
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response
from backend.auth import decode_token
from backend.database import SessionLocal
from backend import models

logger = logging.getLogger(__name__)

# Paths to skip logging entirely
# The one-off preview writes nothing, so it must leave no audit trace either
# (it fires on every debounce while a draft is edited).
_SKIP_PATHS = {
    "/api/health", "/api/docs", "/api/redoc", "/api/openapi.json",
    "/api/planned-expenses/preview",
}

# Only log mutating methods (skip GET, HEAD, OPTIONS)
_LOG_METHODS = {"POST", "PUT", "PATCH", "DELETE"}

# Auth and bank-sync paths whose request bodies can carry a raw credential
# (password, reset token, recovery code, SimpleFIN setup_token, Plaid
# public_token). The audit entry itself (method, path, status, duration,
# user) is still recorded — only body_summary is withheld, so these secrets
# can never end up persisted to audit_logs in plaintext, even if the
# body-capture bug above gets "fixed" later.
_SKIP_BODY_PATHS = {
    "/api/auth/register",
    "/api/auth/login",
    "/api/auth/me",
    "/api/auth/me/password",
    "/api/auth/forgot-password",
    "/api/auth/reset-password",
    "/api/auth/reset-password-with-code",
    "/api/auth/me/recovery-code",
    "/api/bank-sync/connect",
    "/api/bank-sync/plaid/exchange",
}


class AuditMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:
        start = time.monotonic()
        response = await call_next(request)
        duration_ms = int((time.monotonic() - start) * 1000)

        if request.method not in _LOG_METHODS:
            return response
        if request.url.path in _SKIP_PATHS:
            return response

        # Try to identify the user from the JWT (best-effort)
        user_id = None
        username = None
        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            token = auth_header[7:]
            payload = decode_token(token)
            if payload:
                user_id = payload.get("sub")
                username = payload.get("username")
                if user_id:
                    try:
                        user_id = int(user_id)
                    except (ValueError, TypeError):
                        user_id = None

        # Capture request body summary for mutation methods — never for
        # paths that may carry credentials (see _SKIP_BODY_PATHS above)
        body_summary = None
        if request.url.path not in _SKIP_BODY_PATHS:
            try:
                body_bytes = await request.body()
                if body_bytes:
                    text = body_bytes.decode("utf-8", errors="replace")
                    body_summary = text[:200] if len(text) > 200 else text
            except Exception:  # noqa: BLE001 -- an unreadable body only costs the summary
                # Expected on nearly every call: the body is read here after
                # call_next already consumed the stream in the handler.
                logger.debug("Audit log could not read the request body for %s", request.url.path)

        db = None
        try:
            db = SessionLocal()
            log_entry = models.AuditLog(
                user_id=user_id,
                username=username,
                method=request.method,
                path=str(request.url.path),
                status_code=response.status_code,
                duration_ms=duration_ms,
                body_summary=body_summary,
            )
            db.add(log_entry)
            db.commit()
        except Exception as exc:  # noqa: BLE001 -- auditing must never fail the request it records
            logger.warning("Audit log write failed for %s %s: %s", request.method, request.url.path, exc)
        finally:
            if db is not None:
                db.close()

        return response


# Upload routes whose bodies are bounded before any parsing or spooling.
# preview: 50 MB file + 1 MB multipart slack; confirm: JSON round-trip of the parsed rows.
BODY_LIMITS: dict[tuple[str, str], int] = {
    ("POST", "/api/amazon/preview"): 51 * 1024 * 1024,
    ("POST", "/api/amazon/confirm"): 64 * 1024 * 1024,
}


class BodySizeLimitMiddleware:
    """Pure ASGI cap on request bodies for named routes: a declared
    Content-Length over the limit is refused before the body is read, and a
    body with no (or a lying) Content-Length is counted as it streams and
    aborted once over. Runs outside auth so nothing oversized is ever spooled."""

    def __init__(self, app, limits: dict[tuple[str, str], int] | None = None):
        self.app = app
        self.limits = BODY_LIMITS if limits is None else limits

    async def __call__(self, scope, receive, send):
        limit = self.limits.get((scope.get("method"), scope.get("path"))) if scope["type"] == "http" else None
        if limit is None:
            await self.app(scope, receive, send)
            return

        headers = dict(scope.get("headers") or [])
        declared = headers.get(b"content-length")
        if declared is not None:
            try:
                too_big = int(declared) > limit
            except ValueError:
                too_big = True
            if too_big:
                await self._reject(scope, receive, send)
                return

        received = 0
        started = False
        overflowed = False

        async def counting_receive():
            # Never raise from here: BaseHTTPMiddleware layers inside this one
            # wrap exceptions in an ExceptionGroup. Report a disconnect to the
            # inner app instead and send the 413 ourselves.
            nonlocal received, overflowed
            if overflowed:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    overflowed = True
                    return {"type": "http.disconnect"}
            return message

        async def tracking_send(message):
            nonlocal started
            if overflowed:
                return  # whatever the inner app says about a cut-off body is dropped
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, counting_receive, tracking_send)
        except Exception:
            if not overflowed:
                raise
        if overflowed and not started:
            await self._reject(scope, receive, send)

    @staticmethod
    async def _reject(scope, receive, send):
        response = Response("Request body too large", status_code=413, media_type="text/plain")
        await response(scope, receive, send)
