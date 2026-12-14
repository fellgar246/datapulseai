.DEFAULT_GOAL := help
.PHONY: help install hooks lint fmt typecheck test test-critical test-llm cov migrate migration api dagster demo eval pre-commit check clean

UV := uv run --frozen

help: ## Show this help
	@awk 'BEGIN {FS = ":.*## "} /^[a-zA-Z_-]+:.*## / {printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)

install: ## Install the workspace and dev tools
	uv sync --frozen

hooks: ## Install the git pre-commit hooks
	$(UV) pre-commit install

lint: ## Lint, check formatting and architecture rules (no changes)
	$(UV) ruff check .
	$(UV) ruff format --check .
	$(UV) lint-imports

fmt: ## Format code and apply safe lint fixes
	$(UV) ruff format .
	$(UV) ruff check --fix .

typecheck: ## Type-check with pyright
	$(UV) pyright

test: ## Run tests, excluding the ones that call a real LLM
	$(UV) pytest -m "not llm"

test-critical: ## Run the critical tests used by push and pull request CI
	$(UV) pytest -m "not llm" \
		packages/agents/tests/unit/test_agent_budget.py \
		packages/agents/tests/unit/test_llm_provider.py \
		packages/agents/tests/unit/test_openai_provider.py \
		packages/agents/tests/unit/test_rca_graph.py \
		packages/agents/tests/unit/test_rca_verify.py \
		packages/agents/tests/unit/test_sql_agent.py \
		packages/agents/tests/unit/test_sql_guardrails.py \
		packages/agents/tests/unit/test_triage.py \
		packages/core/tests/unit/test_arq_queue.py \
		packages/core/tests/unit/test_sse_notifier.py \
		packages/core/tests/integration/test_domain_event_outbox.py \
		packages/core/tests/integration/test_metadata_store.py \
		packages/core/tests/integration/test_incident_service.py \
		apps/api/tests/unit/test_sql_assistant.py \
		apps/api/tests/unit/test_stream_openapi.py \
		apps/api/tests/integration/test_investigations.py \
		apps/api/tests/integration/test_read_endpoints.py \
		apps/api/tests/integration/test_sql_assistant.py \
		apps/api/tests/integration/test_stream.py \
		apps/worker/tests/unit/test_worker_tasks.py \
		apps/worker/tests/integration/test_agent_recorder.py \
		apps/worker/tests/integration/test_agent_tools.py \
		apps/worker/tests/integration/test_investigation_queue.py \
		apps/worker/tests/integration/test_openai_integration.py \
		apps/worker/tests/integration/test_rca_and_worker.py \
		apps/worker/tests/integration/test_triage.py \
		pipelines/dagster_shopflow/tests/test_dbt_integration.py \
		tests/unit/test_rca_eval.py \
		tests/unit/test_sql_eval.py

test-llm: ## Run only the tests that call a real LLM (needs an API key)
	$(UV) pytest -m llm || [ $$? -eq 5 ]  # exit code 5 means no tests were collected

cov: ## Run tests with coverage; fails below 80%
	$(UV) pytest -m "not llm" --cov --cov-report=term-missing --cov-report=xml

migrate: ## Apply database migrations up to the latest revision
	$(UV) alembic upgrade head

seed: ## Seed the local demo users (viewer, engineer, approver1, approver2, admin)
	$(UV) python scripts/seed_users.py

migration: ## Create a migration from model changes: make migration m="add x"
	@test -n "$(m)" || { echo 'usage: make migration m="describe the change"'; exit 1; }
	$(UV) alembic revision --autogenerate -m "$(m)"

api: ## Run the API with auto-reload on http://127.0.0.1:8000
	$(UV) uvicorn datapulse_api.main:create_app --factory --reload --host 127.0.0.1 --port 8000

dagster: ## Run the ShopFlow Dagster UI and daemon on http://127.0.0.1:3000
	mkdir -p data/dagster
	cp pipelines/dagster_shopflow/dagster.yaml data/dagster/dagster.yaml
	DAGSTER_HOME="$(CURDIR)/data/dagster" $(UV) dagster dev -m datapulse_dagster_shopflow.definitions

demo: ## Start the full local stack, migrate, seed users and open a first incident
	bash scripts/demo.sh

aws-up: ## Scale up the AWS demo ECS services (desired_count=1)
	terraform -chdir=infra/terraform/envs/demo apply -var="desired_count=1"

aws-down: ## Scale down the AWS demo ECS services to 0 to eliminate idle compute cost
	terraform -chdir=infra/terraform/envs/demo apply -var="desired_count=0"

EVAL ?= detection
eval: ## Run the ShopFlow detection, SQL, or RCA evaluation
	$(UV) python -m evals.run_evals --eval "$(EVAL)" $(EVAL_ARGS)

pre-commit: ## Run every pre-commit hook on all files
	$(UV) pre-commit run --all-files

check: lint typecheck test ## Run lint, typecheck and tests

clean: ## Remove caches and build artifacts
	rm -rf .pytest_cache .ruff_cache htmlcov .coverage coverage.xml
	find . -type d -name __pycache__ -not -path "./.venv/*" -prune -exec rm -rf {} +
