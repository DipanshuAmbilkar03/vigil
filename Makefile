.PHONY: help install dev test lint fmt ingest serve analyze docker-db docker-down clean

help:
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "\033[36m%-14s\033[0m %s\n", $$1, $$2}'

install: ## install runtime deps
	uv sync

dev: ## install dev + vision deps
	uv sync --extra dev --extra vision

test: ## run tests
	uv run pytest --cov=vigil --cov-report=term-missing

lint: ## lint and typecheck
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy

fmt: ## autoformat
	uv run ruff format .
	uv run ruff check --fix .

ingest: ## index the bundled policy corpus
	uv run vigil ingest data/policies --replace

analyze: ## analyse the sample frame
	uv run vigil analyze data/samples/north-03-hazard.json

serve: ## run the api
	uv run vigil serve --reload

demo: ## ingest + analyse in one shot
	uv run vigil ingest data/policies --replace && uv run vigil analyze data/samples/north-03-hazard.json

docker-db: ## start postgres + pgvector on :5433
	docker compose up -d db

docker-down: ## stop containers
	docker compose down

clean: ## remove caches and local state
	rm -rf .pytest_cache .ruff_cache .mypy_cache .coverage htmlcov vigil.db data/vector_store.json
