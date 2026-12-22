"""Security audit contracts: CORS, rate limiting, admin key and secret scan."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError

from control_tower.api.main import create_app
from control_tower.api.runtime import ApiRuntime
from control_tower.api.security import SlidingWindowRateLimiter
from control_tower.config import Settings

PROJECT_ROOT = Path(__file__).resolve().parents[2]
LIVE_ADMIN_KEY = "live-admin-key-0123456789abcdef"
SAFE_TEST_DB_URL = (
    "postgresql://control_tower:s3cure-db-pass-2026@localhost:5432/control_tower"
)

SECRET_PATTERNS: dict[str, re.Pattern[str]] = {
    "private_key": re.compile(r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----"),
    "openai_style_key": re.compile(
        r"\bsk-(?:proj-[A-Za-z0-9_-]{20,}|(?!proj-)[A-Za-z0-9_-]{20,})\b"
    ),
    "aws_access_key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "github_token": re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"),
    "slack_token": re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    "google_api_key": re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
}
PLACEHOLDER_MARKERS = (
    "changeme",
    "dummy",
    "example",
    "integration",
    "placeholder",
    "replay",
    "test",
)
FORBIDDEN_FILENAMES = frozenset({".env", "id_rsa", "id_ed25519"})
FORBIDDEN_SUFFIXES = (".pem", ".key", ".p12", ".pfx")


class _StubRuntime(ApiRuntime):
    """Minimal runtime exposing only the settings needed by guarded routes."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def get_incident(self, incident_id: str) -> Any:
        raise KeyError(f"Unknown incident_id: {incident_id}")


def _live_settings() -> Settings:
    return Settings(
        app_mode="live",
        admin_api_key=SecretStr(LIVE_ADMIN_KEY),
        database_url=SAFE_TEST_DB_URL,
        mlflow_tracking_uri="http://localhost:5000",
    )


def _stub_app(settings: Settings) -> TestClient:
    runtime = _StubRuntime(settings)
    return TestClient(create_app(settings, runtime=runtime))


# --- CORS strictness ---------------------------------------------------------
def test_cors_allows_only_configured_origin_without_credentials() -> None:
    settings = Settings(
        cors_allowed_origins="http://localhost:3000,http://127.0.0.1:3000"
    )
    client = _stub_app(settings)

    preflight = client.options(
        "/health",
        headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "X-Admin-Key",
        },
    )
    assert preflight.status_code == 200
    assert preflight.headers["access-control-allow-origin"] == "http://localhost:3000"
    assert "access-control-allow-credentials" not in preflight.headers
    allowed_headers = preflight.headers.get("access-control-allow-headers", "").lower()
    assert "*" not in allowed_headers
    assert "x-admin-key" in allowed_headers

    allowed_get = client.get("/health", headers={"Origin": "http://127.0.0.1:3000"})
    assert allowed_get.status_code == 200
    assert allowed_get.headers["access-control-allow-origin"] == "http://127.0.0.1:3000"

    evil_preflight = client.options(
        "/health",
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert "access-control-allow-origin" not in evil_preflight.headers

    evil_get = client.get("/health", headers={"Origin": "https://evil.example"})
    assert evil_get.status_code == 200
    assert "access-control-allow-origin" not in evil_get.headers


@pytest.mark.parametrize(
    "raw",
    [
        "*",
        "http://localhost:3000,*",
        "localhost:3000",
        "http://localhost:3000/app",
        "http://user:pass@localhost:3000",
        "javascript:alert(1)",
        "http://localhost:3000?debug=1",
    ],
)
def test_cors_rejects_wildcard_and_malformed_origins(raw: str) -> None:
    with pytest.raises(ValidationError):
        Settings(cors_allowed_origins=raw)


def test_cors_normalizes_deduplicates_and_strips_trailing_slashes() -> None:
    settings = Settings(
        cors_allowed_origins=" https://app.example/ ,http://localhost:3000/,https://app.example "
    )
    assert settings.cors_origins == ("https://app.example", "http://localhost:3000")


# --- Rate limiting -----------------------------------------------------------
def test_sliding_window_limiter_resets_and_isolates_clients() -> None:
    now = [100.0]
    limiter = SlidingWindowRateLimiter(
        max_requests=2,
        window_seconds=60.0,
        clock=lambda: now[0],
    )

    allowed, remaining, reset_after = limiter.check("203.0.113.10")
    assert allowed is True
    assert remaining == 1
    assert reset_after == pytest.approx(60.0)
    second_allowed, second_remaining, _ = limiter.check("203.0.113.10")
    assert second_allowed is True
    assert second_remaining == 0
    blocked, blocked_remaining, blocked_reset = limiter.check("203.0.113.10")
    assert blocked is False
    assert blocked_remaining == 0
    assert blocked_reset == pytest.approx(60.0)

    assert limiter.check("203.0.113.11")[0] is True
    now[0] = 161.0
    allowed_after_window, remaining_after_window, _ = limiter.check("203.0.113.10")
    assert allowed_after_window is True
    assert remaining_after_window == 1


def test_rate_limit_middleware_returns_429_and_skips_preflight_budget() -> None:
    settings = Settings(rate_limit_requests_per_minute=2)
    client = _stub_app(settings)

    preflight = client.options(
        "/health",
        headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert preflight.status_code == 200

    first = client.get("/health")
    assert first.status_code == 200
    assert first.headers["x-ratelimit-limit"] == "2"
    assert first.headers["x-ratelimit-remaining"] == "1"

    second = client.get("/health")
    assert second.status_code == 200
    assert second.headers["x-ratelimit-remaining"] == "0"

    throttled = client.get("/health")
    assert throttled.status_code == 429
    assert throttled.json()["detail"].startswith("Rate limit exceeded")
    assert throttled.headers["x-ratelimit-remaining"] == "0"
    assert int(throttled.headers["retry-after"]) >= 1
    assert throttled.headers["x-content-type-options"] == "nosniff"
    assert throttled.headers["x-frame-options"] == "DENY"


def test_security_headers_attached_to_ok_and_preflight_responses() -> None:
    client = _stub_app(Settings())

    for response in (
        client.get("/health"),
        client.options(
            "/health",
            headers={
                "Origin": "http://localhost:3000",
                "Access-Control-Request-Method": "GET",
            },
        ),
    ):
        assert response.status_code == 200
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["referrer-policy"] == "strict-origin-when-cross-origin"
        assert response.headers["x-frame-options"] == "DENY"
        assert response.headers["permissions-policy"] == (
            "camera=(), microphone=(), geolocation=()"
        )
        assert response.headers["cross-origin-resource-policy"] == "cross-origin"


# --- Admin key guard ---------------------------------------------------------
def test_live_mode_admin_key_requires_exact_header_and_never_echoes_secret() -> None:
    client = _stub_app(_live_settings())

    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["live_admin_key_required"] is True
    assert LIVE_ADMIN_KEY not in health.text

    missing = client.get("/incidents/INC-UNKNOWN")
    assert missing.status_code == 401
    assert "X-Admin-Key" in missing.headers.get("www-authenticate", "")
    assert LIVE_ADMIN_KEY not in missing.text

    wrong = client.get(
        "/incidents/INC-UNKNOWN",
        headers={"X-Admin-Key": "wrong-admin-key-0123456789abcdef"},
    )
    assert wrong.status_code == 403
    assert LIVE_ADMIN_KEY not in wrong.text

    authorized = client.get(
        "/incidents/INC-UNKNOWN",
        headers={"X-Admin-Key": LIVE_ADMIN_KEY},
    )
    assert authorized.status_code == 404
    assert LIVE_ADMIN_KEY not in authorized.text


def test_live_mode_rejects_weak_admin_key_and_missing_configuration() -> None:
    with pytest.raises(ValidationError):
        Settings(
            app_mode="live",
            admin_api_key=SecretStr("short-key"),
            database_url=SAFE_TEST_DB_URL,
        )
    with pytest.raises(ValidationError):
        Settings(app_mode="live", database_url=SAFE_TEST_DB_URL)


# --- Secret scan -------------------------------------------------------------
def scan_for_secrets(text: str) -> list[str]:
    """Return high-confidence credential findings in ``text``."""
    findings: list[str] = []
    for name, pattern in SECRET_PATTERNS.items():
        for match in pattern.finditer(text):
            token = match.group(0)
            lowered = token.lower()
            if name != "private_key" and any(
                marker in lowered for marker in PLACEHOLDER_MARKERS
            ):
                continue
            findings.append(f"{name}: {token[:24]}...")
    return findings


def _tracked_files() -> list[Path]:
    raw = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=PROJECT_ROOT,
        check=True,
        capture_output=True,
    ).stdout
    return [PROJECT_ROOT / entry.decode("utf-8") for entry in raw.split(b"\0") if entry]


def test_secret_scanner_detects_realistic_secrets_and_ignores_placeholders() -> None:
    # Assemble the synthetic fixtures at runtime so this guard test never
    # embeds a literal credential-shaped token in a tracked source file.
    sample = "\n".join(
        [
            "token = '" + "sk-" + "proj-AbCdEfGhIjKlMnOpQrStUvWxYz012345'",
            "aws = '" + "AKIA" + "IOSFODNN7EXAMPLE'",
            "-----BEGIN RSA " + "PRIVATE KEY-----",
        ]
    )
    findings = scan_for_secrets(sample)
    assert any(item.startswith("openai_style_key") for item in findings)
    assert any(item.startswith("private_key") for item in findings)
    assert scan_for_secrets("sk-" + "example-placeholder-0123456789abcdef") == []


def test_repository_tracks_no_secrets_or_populated_env_file() -> None:
    findings: list[str] = []
    tracked = _tracked_files()
    for path in tracked:
        rel = path.relative_to(PROJECT_ROOT).as_posix()
        if (
            path.name in FORBIDDEN_FILENAMES or path.name.startswith(".env.")
        ) and path.name != ".env.example":
            findings.append(f"forbidden file: {rel}")
        if path.suffix in FORBIDDEN_SUFFIXES:
            findings.append(f"forbidden credential file: {rel}")
        if not path.is_file():
            continue
        data = path.read_bytes()
        if b"\0" in data:
            continue
        text = data.decode("utf-8", errors="ignore")
        for finding in scan_for_secrets(text):
            findings.append(f"{rel}: {finding}")
    assert findings == [], "Secret scan findings:\n" + "\n".join(findings)


def test_env_example_lists_names_only_with_empty_values() -> None:
    env_example = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8")
    assert ".env" not in {path.name for path in _tracked_files() if path.name == ".env"}
    for line in env_example.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        key, separator, value = stripped.partition("=")
        assert separator == "=", f"Malformed .env.example line: {line!r}"
        assert key.isupper(), f"Env name must be upper-case: {key!r}"
        assert value.strip() == "", (
            f".env.example must not contain secret values ({key}={value!r})"
        )
