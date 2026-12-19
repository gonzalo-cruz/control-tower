"""Tests for the environment doctor smoke-check."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from control_tower.config import Settings
from control_tower.doctor import (
    CheckResult,
    check_delta,
    check_mlflow,
    check_postgres,
    exit_code,
    format_results,
    main,
    run_doctor,
)


@pytest.fixture(autouse=True)
def _isolated_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Keep tests independent from local ``.env`` files and shell variables."""
    for name in (
        "DATABASE_URL",
        "DELTA_ROOT",
        "MLFLOW_TRACKING_URI",
        "POSTGRES_DB",
        "POSTGRES_PASSWORD",
        "POSTGRES_USER",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)


def make_settings(**overrides: Any) -> Settings:
    """Build isolated settings with explicit overrides."""
    return Settings(**overrides)


def test_all_passing_checks_exit_zero() -> None:
    checks = (
        lambda _settings: CheckResult("toolchain", True, "ok"),
        lambda _settings: CheckResult("delta", True, "ok"),
    )

    results = run_doctor(make_settings(), checks)

    assert exit_code(results) == 0
    assert format_results(results) == [
        "[PASS] toolchain: ok",
        "[PASS] delta: ok",
        "Summary: 2 passed, 0 failed",
    ]
    assert main(checks=checks) == 0


def test_failing_check_exits_nonzero() -> None:
    checks = (
        lambda _settings: CheckResult("postgres", True, "up"),
        lambda _settings: CheckResult("mlflow", False, "connection refused"),
    )

    results = run_doctor(make_settings(), checks)

    assert exit_code(results) == 1
    assert "[FAIL] mlflow: connection refused" in format_results(results)
    assert main(checks=checks) == 1


def test_unexpected_exception_is_reported_as_failure() -> None:
    def check_boom(_settings: Settings) -> CheckResult:
        raise RuntimeError("kaboom")

    results = run_doctor(make_settings(), (check_boom,))

    assert exit_code(results) == 1
    assert results[0].name == "boom"
    assert results[0].ok is False
    assert "RuntimeError: kaboom" in results[0].detail


def test_no_checks_is_failure() -> None:
    assert exit_code([]) == 1


def test_postgres_probe_fails_when_server_is_down() -> None:
    settings = make_settings(
        database_url="postgresql://control_tower:control_tower@127.0.0.1:1/control_tower"
    )

    result = check_postgres(settings)

    assert result.ok is False
    assert "cannot connect to 127.0.0.1:1/control_tower" in result.detail


def test_mlflow_probe_fails_when_server_is_down() -> None:
    settings = make_settings(mlflow_tracking_uri="http://127.0.0.1:1")

    result = check_mlflow(settings)

    assert result.ok is False
    assert "server unreachable at http://127.0.0.1:1" in result.detail


def test_mlflow_probe_rejects_non_http_uri() -> None:
    settings = make_settings(mlflow_tracking_uri="file:///tmp/mlruns")

    result = check_mlflow(settings)

    assert result.ok is False
    assert "must be http(s)" in result.detail


def test_delta_probe_commits_and_cleans_probe_table(tmp_path: Path) -> None:
    delta_root = tmp_path / "delta"
    settings = make_settings(delta_root=delta_root)

    result = check_delta(settings)

    assert result.ok is True
    assert "probe commit v0" in result.detail
    assert delta_root.is_dir()
    assert list(delta_root.iterdir()) == []


def test_delta_probe_fails_when_root_is_a_file(tmp_path: Path) -> None:
    blocked = tmp_path / "not-a-directory"
    blocked.write_text("x", encoding="utf-8")
    settings = make_settings(delta_root=blocked)

    result = check_delta(settings)

    assert result.ok is False
    assert "cannot write Delta table" in result.detail
