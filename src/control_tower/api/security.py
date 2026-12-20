"""Access control for Live mode via the ``X-Admin-Key`` header.

Replay mode stays public so the zero-key hosted demo works; Live mode requires
an exact, constant-time comparison against ``ADMIN_API_KEY``. Missing headers
return 401 and wrong keys return 403 without echoing either value.
"""

from __future__ import annotations

import hmac

from fastapi import Header, HTTPException, Request, status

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


__all__ = ["require_admin_key"]
