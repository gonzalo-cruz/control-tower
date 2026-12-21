"""Deployment config and Replay cold-start contract guards (F6-01)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_vercel_config_targets_nextjs_web_app() -> None:
    config = json.loads((PROJECT_ROOT / "web" / "vercel.json").read_text("utf-8"))
    assert config["framework"] == "nextjs"
    assert config["outputDirectory"] == ".next"
    assert "npm run build" in config["buildCommand"]
    header_names = {
        header["key"] for rule in config["headers"] for header in rule["headers"]
    }
    assert {
        "X-Content-Type-Options",
        "Referrer-Policy",
        "X-Frame-Options",
    } <= header_names


def test_fly_config_is_replay_by_default_and_always_on() -> None:
    config = tomllib.loads((PROJECT_ROOT / "fly.toml").read_text("utf-8"))
    assert config["build"]["dockerfile"] == "Dockerfile.api"
    env = config["env"]
    assert env["APP_MODE"] == "replay"
    assert env["EXTERNAL_FEEDS_MODE"] == "snapshot"
    assert env["DECISION_ENGINE"] == "deterministic"
    assert env["DELTA_ROOT"] == "/app/data/delta"
    http = config["http_service"]
    assert http["internal_port"] == 8000
    assert http["min_machines_running"] == 1
    assert http["auto_stop_machines"] == "off"
    assert config["deploy"]["release_command"] == (
        "python -m control_tower.db.bootstrap"
    )
    checks = config["http_service"]["checks"]
    assert any(check["path"] == "/health" for check in checks)


def test_render_blueprint_uses_replay_and_never_hardcodes_secrets() -> None:
    text = (PROJECT_ROOT / "render.yaml").read_text("utf-8")
    assert "runtime: docker" in text
    assert "dockerfilePath: ./Dockerfile.api" in text
    assert "healthCheckPath: /health" in text
    assert "key: APP_MODE\n        value: replay" in text
    assert "key: EXTERNAL_FEEDS_MODE\n        value: snapshot" in text
    assert "fromDatabase:" in text
    assert "ADMIN_API_KEY\n        sync: false" in text
    assert "DATABASE_URL\n        fromDatabase:" in text
    assert "postgresql://" not in text


def test_dockerfile_bakes_offline_assets_and_uses_hardened_entrypoint() -> None:
    dockerfile = (PROJECT_ROOT / "Dockerfile.api").read_text("utf-8")
    assert "control_tower.deploy_assets" in dockerfile
    assert "docker/entrypoint.sh" in dockerfile
    assert "libgomp1" in dockerfile
    assert "USER appuser" in dockerfile
    entrypoint = (PROJECT_ROOT / "docker" / "entrypoint.sh").read_text("utf-8")
    assert "control_tower.db.bootstrap" in entrypoint
    assert "--workers 1" in entrypoint
    assert "/health" in dockerfile


def test_replay_api_import_does_not_pull_mlflow_or_eval_harnesses() -> None:
    """Keep Replay cold starts fast: no MLflow/LangChain tracing at import."""
    code = (
        "import sys; "
        "import control_tower.api.main; "
        "forbidden = [m for m in ("
        "'mlflow', 'control_tower.evals.chaos', 'control_tower.evals.runner'"
        ") if m in sys.modules]; "
        "assert not forbidden, forbidden"
    )
    env = {
        **os.environ,
        "PYTHONPATH": str(PROJECT_ROOT / "src"),
        "MLFLOW_DISABLE_AGENT_HINT": "1",
    }
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr or result.stdout
