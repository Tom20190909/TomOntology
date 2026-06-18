.PHONY: check alembic-dry-run postgres-check

VENV ?= .venv
CHECK_VENV ?= .venv-check

ifeq ($(OS),Windows_NT)
export PATH := $(CURDIR)/$(VENV)/Scripts;$(CURDIR)/$(CHECK_VENV)/Scripts;$(PATH)
else
export PATH := $(CURDIR)/$(VENV)/bin:$(CURDIR)/$(CHECK_VENV)/bin:$(PATH)
endif

check:
	ruff check .
	ruff format --check .
	mypy app
	pytest -q

alembic-dry-run:
	alembic -x database_url=postgresql+psycopg://ontology:ontology@localhost:5432/ontology upgrade head --sql

postgres-check: # requires POSTGRES_CHECK_DATABASE_URL=postgresql+psycopg://...; optional POSTGRES_MIGRATION_DATABASE_URL=...
	python scripts/postgres_check.py
