"""Exceptions raised by the zero-key external telemetry connectors."""

from __future__ import annotations


class ExternalFeedError(RuntimeError):
    """Base error for external feed fetch, validation, or snapshot failures."""


class FeedValidationError(ExternalFeedError):
    """Upstream payload did not match the expected public schema."""


class FeedFetchError(ExternalFeedError):
    """A live HTTP fetch failed after the configured retry budget."""

    def __init__(self, message: str, *, attempts: int) -> None:
        """Store the upstream error message and consumed attempt count."""
        super().__init__(message)
        self.attempts = attempts


class SnapshotNotFoundError(ExternalFeedError):
    """A required fallback snapshot file is missing from the snapshot store."""


class SnapshotIntegrityError(ExternalFeedError):
    """A snapshot file does not match the SHA-256 recorded in the manifest."""
