-include .env

export BOT_ENV
ifeq ($(shell printf '%s' '$(strip $(BOT_ENV))' | tr '[:upper:]' '[:lower:]'),prod)
export POSTGRES_BIND_HOST ?= 127.0.0.1
export POSTGRES_HOST_PORT ?= 5432
export POSTGRES_DB ?= jobbot
export POSTGRES_USER ?= jobbot
export POSTGRES_PASSWORD ?= jobbot
export DATABASE_URL ?= postgresql://$(POSTGRES_USER):$(POSTGRES_PASSWORD)@localhost:$(POSTGRES_HOST_PORT)/$(POSTGRES_DB)
else
export POSTGRES_BIND_HOST := $(or $(POSTGRES_BIND_HOST_DEV),127.0.0.1)
export POSTGRES_HOST_PORT := $(or $(POSTGRES_HOST_PORT_DEV),5433)
export POSTGRES_DB := $(or $(POSTGRES_DB_DEV),jobbot)
export POSTGRES_USER := $(or $(POSTGRES_USER_DEV),jobbot)
export POSTGRES_PASSWORD := $(or $(POSTGRES_PASSWORD_DEV),jobbot)
export COMPOSE_PROJECT_NAME := $(or $(COMPOSE_PROJECT_NAME_DEV),job-bot-dev)
export POSTGRES_CONTAINER_NAME := $(COMPOSE_PROJECT_NAME)-postgres
export DATABASE_URL_DEV ?= postgresql://$(POSTGRES_USER):$(POSTGRES_PASSWORD)@localhost:$(POSTGRES_HOST_PORT)/$(POSTGRES_DB)
endif
export SQLITE_DB_PATH ?= job_bot.db

PYTHON := .venv/bin/python
PYTEST := $(PYTHON) -m pytest
ALEMBIC := $(PYTHON) -m alembic

.PHONY: setup postgres-up postgres-down db-migrate db-import-sqlite dev-postgres test-postgres run-postgres

# Run once after cloning to enable post-commit doc hooks
setup:
	git config core.hooksPath .githooks
	@echo "Git hooks enabled (.githooks/post-commit)"

# Non-production Docker settings use *_DEV and default to port 5433 in a separate
# Compose project. Production retains the unsuffixed PostgreSQL settings.
postgres-up: setup
	docker compose up -d postgres
	$(PYTHON) scripts/wait_for_postgres.py

postgres-down:
	docker compose down

db-migrate:
	$(ALEMBIC) upgrade head

db-import-sqlite:
	$(PYTHON) -m scripts.import_sqlite_to_postgres

run-postgres:
	$(PYTHON) bot.py

dev-postgres: postgres-up db-migrate
	@if [ -f "$(SQLITE_DB_PATH)" ] && [ "$$IMPORT_SQLITE" = "1" ]; then \
		echo "Importing existing SQLite data into Postgres..."; \
		$(PYTHON) -m scripts.import_sqlite_to_postgres; \
	fi
	$(PYTHON) bot.py

test-postgres: postgres-up db-migrate
	$(PYTEST) tests/test_postgres_backend.py -q

.PHONY: docs docs-check

docs:
	$(PYTHON) scripts/generate_docs.py

docs-check:
	$(PYTHON) scripts/generate_docs.py --check
