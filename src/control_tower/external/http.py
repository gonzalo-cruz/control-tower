"""HTTP helper with exponential backoff for public zero-key Iberian APIs."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

import httpx

from .errors import FeedFetchError, FeedValidationError

logger = logging.getLogger(__name__)

_USER_AGENT = "control-tower/0.1 (+zero-key-public-telemetry)"


class JsonHttpFetcher:
    """Fetch JSON objects from HTTP endpoints with bounded retries."""

    def __init__(
        self,
        *,
        timeout_seconds: float = 60.0,
        max_attempts: int = 3,
        backoff_base_seconds: float = 0.25,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Configure timeout, retry count and exponential backoff base."""
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        self._timeout_seconds = timeout_seconds
        self._max_attempts = max_attempts
        self._backoff_base_seconds = backoff_base_seconds
        self._sleep = sleep

    def new_client(self, transport: httpx.BaseTransport | None = None) -> httpx.Client:
        """Create an ``httpx`` client honouring timeout and test transport."""
        return httpx.Client(
            timeout=self._timeout_seconds,
            transport=transport,
            follow_redirects=True,
            headers={"Accept": "application/json", "User-Agent": _USER_AGENT},
        )

    def get_json(
        self,
        client: httpx.Client,
        url: str,
        *,
        params: dict[str, str | int | float] | None = None,
    ) -> tuple[dict[str, Any], int]:
        """GET ``url`` and return the decoded JSON object plus attempt count."""
        last_error: Exception | None = None
        for attempt in range(1, self._max_attempts + 1):
            try:
                response = client.get(url, params=params)
                response.raise_for_status()
                payload = response.json()
                if not isinstance(payload, dict):
                    raise FeedValidationError(
                        f"Expected JSON object from {url}, got {type(payload).__name__}"
                    )
                return payload, attempt
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                if 400 <= status < 500 and status != 429:
                    raise FeedFetchError(
                        f"GET {url} failed with non-retryable HTTP {status}",
                        attempts=attempt,
                    ) from exc
                last_error = exc
            except (httpx.HTTPError, ValueError, FeedValidationError) as exc:
                last_error = exc
            if attempt < self._max_attempts:
                delay = self._backoff_base_seconds * (2 ** (attempt - 1))
                logger.warning(
                    "HTTP attempt %d/%d failed for %s (%s); retrying in %.2fs",
                    attempt,
                    self._max_attempts,
                    url,
                    last_error,
                    delay,
                )
                self._sleep(delay)
        raise FeedFetchError(
            f"GET {url} failed after {self._max_attempts} attempts: {last_error}",
            attempts=self._max_attempts,
        ) from last_error
