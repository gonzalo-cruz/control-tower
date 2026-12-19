.PHONY: help verify doctor seed pipeline health test lint format format-check type-check check clean

help:
	@echo "Available commands:"
	@echo "  make verify       - Run the canonical verification gate (ruff, format, mypy, tests)"
	@echo "  make doctor       - Smoke-check toolchain, Postgres+pgvector, MLflow 3, Delta"
	@echo "  make seed         - Seed deterministic synthetic ERP baseline into PostgreSQL erp.*"
	@echo "  make pipeline     - Fetch 5 cached feeds, build Delta v0..v2, run dbt and health"
	@echo "  make health       - Print Delta v0..v2 diff, feed freshness and quarantine impact"
	@echo "  make test         - Run pytest"
	@echo "  make lint         - Run ruff check"
	@echo "  make format       - Format with ruff"
	@echo "  make format-check - Verify formatting (no edits)"
	@echo "  make type-check   - Run mypy"
	@echo "  make check        - Alias for verify"
	@echo "  make clean        - Remove cache and build artifacts"

verify:
	bash scripts/verify.sh

doctor:
	uv run python -m control_tower.doctor

seed:
	uv run python -m control_tower.db.seed

pipeline:
	uv run python -m control_tower.lakehouse.ingest

health:
	uv run python -m control_tower.lakehouse.health

test:
	uv run pytest -v

lint:
	uv run ruff check .

format:
	uv run ruff format .

format-check:
	uv run ruff format --check .

type-check:
	uv run mypy .

check: verify

clean:
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
	find . -type f -name "*.pyc" -delete
	rm -rf .pytest_cache .mypy_cache .ruff_cache dist build
