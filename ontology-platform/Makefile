.PHONY: check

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
