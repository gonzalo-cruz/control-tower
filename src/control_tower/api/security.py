"""Access control for Live mode via the ``X-Admin-Key`` header.

Replay mode stays public so the zero-key hosted demo works; Live mode requires
an exact, constant-time comparison against ``ADMIN_API_KEY``. Missing headers
return 401 and wrong keys return 403 without echoing either value.
"""

from __future__ import annotations

import hmac
import math
import threading
import time
from collections import deque
from collections.abc import Callable

from fastapi import Header, HTTPException, Request, status
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from control_tower.config import Settings


async def require_admin_key(
    request: Request,
    x_admin_key: str | None = Header(default=None, alias="X-Admin-Key"),
) -> None:
    """Reject Live-mode requests missing or carrying a wrong admin key."""
    settings = request.app.state.settings
    if not isinstance(settings, Settings) or settings.app_mode != "live":
        return
    configured = settings.admin_api_key
    expected = configured.get_secret_value() if configured is not None else ""
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Live mode is locked; ADMIN_API_KEY is not configured",
        )
    provided = x_admin_key.strip() if isinstance(x_admin_key, str) else ""
    if not provided:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="X-Admin-Key header required in Live mode",
            headers={"WWW-Authenticate": "X-Admin-Key"},
        )
    if not hmac.compare_digest(
        provided.encode("utf-8"),
        expected.encode("utf-8"),
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid X-Admin-Key",
        )


class SlidingWindowRateLimiter:
    """Thread-safe per-client sliding-window request limiter.

    The limiter is intentionally in-process and dependency-free: one worker
    protects the zero-key Replay deployment from burst scans or accidental
    feedback loops without adding Redis to the demo stack. ``clock`` is
    injectable so tests can exercise window expiry deterministically.
    """

    def __init__(
        self,
        *,
        max_requests: int,
        window_seconds: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Configure the budget, window length and injectable monotonic clock."""
        if max_requests < 1:
            raise ValueError("max_requests must be >= 1")
        if window_seconds <= 0:
            raise ValueError("window_seconds must be > 0")
        self.max_requests = int(max_requests)
        self.window_seconds = float(window_seconds)
        self._clock = clock
        self._lock = threading.Lock()
        self._hits: dict[str, deque[float]] = {}

    def check(self, client_key: str) -> tuple[bool, int, float]:
        """Consume one request slot for ``client_key``.

        Returns:
            Tuple of ``(allowed, remaining, reset_after_seconds)``.
        """
        now = self._clock()
        cutoff = now - self.window_seconds
        with self._lock:
            if len(self._hits) > 4096:
                stale_keys = [
                    key
                    for key, bucket in self._hits.items()
                    if not bucket or bucket[-1] <= cutoff
                ]
                for key in stale_keys:
                    del self._hits[key]
            bucket = self._hits.setdefault(client_key, deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.max_requests:
                reset_after = max(0.0, self.window_seconds - (now - bucket[0]))
                return False, 0, reset_after
            bucket.append(now)
            remaining = self.max_requests - len(bucket)
            reset_after = max(0.0, self.window_seconds - (now - bucket[0]))
            return True, remaining, reset_after


class RateLimitMiddleware:
    """ASGI middleware enforcing per-client request budgets.

    Preflight ``OPTIONS`` requests are not charged so CORS negotiation cannot
    exhaust an operator's budget. Rejections return HTTP 429 with standard
    ``Retry-After`` and ``X-RateLimit-*`` headers; allowed responses echo the
    remaining budget. Direct client addresses are used (never spoofable
    ``X-Forwarded-For``) to prevent trivial bypass.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        limiter: SlidingWindowRateLimiter,
    ) -> None:
        """Wrap ``app`` with the shared per-client limiter."""
        self.app = app
        self.limiter = limiter

    async def __call__(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        """Enforce the request budget or pass the request through."""
        if scope["type"] != "http" or scope.get("method") == "OPTIONS":
            await self.app(scope, receive, send)
            return
        client = scope.get("client")
        client_host = client[0] if isinstance(client, tuple) and client else "unknown"
        allowed, remaining, reset_after = self.limiter.check(str(client_host))
        headers = {
            "X-RateLimit-Limit": str(self.limiter.max_requests),
            "X-RateLimit-Remaining": str(remaining),
            "X-RateLimit-Reset": str(max(0, math.ceil(reset_after))),
        }
        if not allowed:
            retry_after = str(max(1, math.ceil(reset_after)))
            headers["Retry-After"] = retry_after
            response = JSONResponse(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                content={"detail": "Rate limit exceeded; retry after window reset"},
                headers=headers,
            )
            await response(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                raw_headers = list(message.get("headers", []))
                raw_headers.extend(
                    (name.lower().encode("latin-1"), value.encode("latin-1"))
                    for name, value in headers.items()
                )
                message = {**message, "headers": raw_headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)


SECURITY_HEADERS: tuple[tuple[str, str], ...] = (
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "strict-origin-when-cross-origin"),
    ("X-Frame-Options", "DENY"),
    ("Permissions-Policy", "camera=(), microphone=(), geolocation=()"),
    ("Cross-Origin-Resource-Policy", "cross-origin"),
)


class SecurityHeadersMiddleware:
    """ASGI middleware setting baseline HTTP security headers on every response.

    Matches the frontend ``web/vercel.json`` policy without breaking cross-origin
    API reads from the Vercel origin (``Cross-Origin-Resource-Policy: cross-origin``)
    or SSE/PDF response-specific headers. Existing header keys are preserved.
    """

    def __init__(self, app: ASGIApp) -> None:
        """Wrap ``app`` so every HTTP response carries baseline security headers."""
        self.app = app

    async def __call__(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        """Inject missing security headers into ``http.response.start`` messages."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_security_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                raw_headers = list(message.get("headers", []))
                present = {key.lower() for key, _ in raw_headers}
                for name, value in SECURITY_HEADERS:
                    encoded_name = name.lower().encode("latin-1")
                    if encoded_name not in present:
                        raw_headers.append((encoded_name, value.encode("latin-1")))
                message = {**message, "headers": raw_headers}
            await send(message)

        await self.app(scope, receive, send_with_security_headers)


__all__ = [
    "SECURITY_HEADERS",
    "RateLimitMiddleware",
    "SecurityHeadersMiddleware",
    "SlidingWindowRateLimiter",
    "require_admin_key",
]
