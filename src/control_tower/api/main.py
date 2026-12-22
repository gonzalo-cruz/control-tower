"""FastAPI application factory for the Control Tower API.

``APP_MODE=replay`` (default) serves the public zero-key demo. ``APP_MODE=live``
requires ``X-Admin-Key`` on every non-health route; missing keys return 401 and
wrong keys return 403 (see :mod:`control_tower.api.security`).
"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from control_tower.config import DEFAULT_CORS_ALLOWED_ORIGINS, Settings

from .routes import public_router, router
from .runtime import ApiRuntime
from .security import (
    RateLimitMiddleware,
    SecurityHeadersMiddleware,
    SlidingWindowRateLimiter,
)

API_VERSION = "2.0.0"
DEFAULT_CORS_ORIGINS = tuple(DEFAULT_CORS_ALLOWED_ORIGINS.split(","))
CORS_ALLOW_HEADERS = ("Accept", "Content-Type", "X-Admin-Key")
CORS_EXPOSE_HEADERS = (
    "Retry-After",
    "X-Contract-BBoxes",
    "X-Contract-Height-Pt",
    "X-Contract-Height-Px",
    "X-Contract-Page-DPI",
    "X-Contract-Page-Number",
    "X-Contract-Width-Pt",
    "X-Contract-Width-Px",
    "X-PDF-SHA256",
    "X-Fork-Branch-Id",
    "X-Postmortem-Content-SHA256",
    "X-Postmortem-Cost-EUR",
    "X-Postmortem-Ledger-Signature",
    "X-Postmortem-SHA256",
    "X-Postmortem-Signature",
    "X-RateLimit-Limit",
    "X-RateLimit-Remaining",
    "X-RateLimit-Reset",
    "X-Recommendation-Id",
)


def create_app(
    settings: Settings | None = None,
    *,
    runtime: ApiRuntime | None = None,
) -> FastAPI:
    """Create an isolated FastAPI app with an injectable runtime.

    Args:
        settings: Validated runtime settings; defaults to environment ``.env``.
        runtime: Optional preconfigured :class:`ApiRuntime` (tests/workers).

    Returns:
        Configured FastAPI app exposing public health and typed SSE/JSON routes.
    """
    resolved_settings = settings if settings is not None else Settings()
    resolved_runtime = runtime if runtime is not None else ApiRuntime(resolved_settings)
    app = FastAPI(
        title="Iberian Supply Chain Disruption Control Tower API",
        description=(
            "Typed SSE LangGraph streaming, PyMuPDF contract page PNG/bbox "
            "forensics, Delta v0..v2 diffs, quarantine counterfactual, "
            "ablation and chaos reports."
        ),
        version=API_VERSION,
    )
    # Strict CORS: explicit validated origins only (no wildcard), no credentials,
    # minimal methods/headers, and response headers exposed for PDF forensics.
    # SecurityHeadersMiddleware sits outermost so even 429 and CORS preflight
    # responses carry baseline hardening headers.
    limiter = SlidingWindowRateLimiter(
        max_requests=resolved_settings.rate_limit_requests_per_minute,
        window_seconds=60.0,
    )
    app.add_middleware(RateLimitMiddleware, limiter=limiter)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(resolved_settings.cors_origins),
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=list(CORS_ALLOW_HEADERS),
        expose_headers=list(CORS_EXPOSE_HEADERS),
    )
    app.add_middleware(SecurityHeadersMiddleware)
    app.state.settings = resolved_settings
    app.state.runtime = resolved_runtime
    app.include_router(public_router)
    app.include_router(router)
    return app


app = create_app()


__all__ = ["API_VERSION", "app", "create_app"]
