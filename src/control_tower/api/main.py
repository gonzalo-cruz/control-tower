"""FastAPI application factory for the Control Tower API.

``APP_MODE=replay`` (default) serves the public zero-key demo. ``APP_MODE=live``
requires ``X-Admin-Key`` on every non-health route; missing keys return 401 and
wrong keys return 403 (see :mod:`control_tower.api.security`).
"""

from __future__ import annotations

import os

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from control_tower.config import Settings

from .routes import public_router, router
from .runtime import ApiRuntime

API_VERSION = "2.0.0"
DEFAULT_CORS_ORIGINS = (
    "http://localhost:3000",
    "http://127.0.0.1:3000",
)


def _resolve_cors_origins() -> list[str]:
    """Parse ``CORS_ALLOW_ORIGINS`` env var or default to local Next.js."""
    raw = os.environ.get("CORS_ALLOW_ORIGINS", "").strip()
    if not raw:
        return list(DEFAULT_CORS_ORIGINS)
    origins = [origin.strip() for origin in raw.split(",") if origin.strip()]
    return origins or list(DEFAULT_CORS_ORIGINS)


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
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_resolve_cors_origins(),
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["*"],
    )
    app.state.settings = resolved_settings
    app.state.runtime = resolved_runtime
    app.include_router(public_router)
    app.include_router(router)
    return app


app = create_app()


__all__ = ["API_VERSION", "app", "create_app"]
