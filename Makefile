# Unitra — common dev tasks.
# Run `make help` for the full list.

.PHONY: help setup install install-dev test test-ui test-py test-cov lint lint-py lint-js format build run clean

PYTHON ?= python3
VENV   ?= .venv
PIP    := $(VENV)/bin/pip
PY     := $(VENV)/bin/python
PYTEST := $(VENV)/bin/pytest

help:                  ## Show this help.
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}'

# ── Setup ──────────────────────────────────────────────────────────────────

setup: install install-dev npm-install ## One-shot dev-env setup (venv + pip + npm + pre-commit hooks).
	@$(VENV)/bin/pre-commit install || true
	@echo "✓ Ready. Try: make test"

$(VENV)/bin/activate:
	$(PYTHON) -m venv $(VENV)

install: $(VENV)/bin/activate ## Install runtime + test dependencies.
	$(PIP) install --upgrade pip
	$(PIP) install -r requirements.txt
	$(PIP) install -e .

install-dev: $(VENV)/bin/activate ## Install dev tools (ruff, bandit, pre-commit).
	$(PIP) install "ruff>=0.11.0" "bandit[toml]" "pre-commit>=4.0.0"

npm-install:           ## Install JS dependencies for SPA build + tests.
	npm install

# ── Tests ──────────────────────────────────────────────────────────────────

test: test-py test-ui ## Run the full test suite (Python + SPA).

test-py:               ## Run the Python test suite.
	$(PYTEST) tests/ --ignore=tests/spa -q

test-ui:               ## Run the Vitest SPA test suite.
	npm run test:ui

test-cov:              ## Python tests with coverage report.
	$(PYTEST) tests/ --ignore=tests/spa --cov=src --cov=routes --cov-report=term-missing

# ── Lint / format ──────────────────────────────────────────────────────────

lint: lint-py lint-js  ## Run all linters.

lint-py:               ## Ruff lint on Python.
	$(VENV)/bin/ruff check .

lint-js:               ## ESLint on SPA ES-module files.
	npm run lint:js

format:                ## Ruff auto-format Python.
	$(VENV)/bin/ruff format .

# ── App ────────────────────────────────────────────────────────────────────

build:                 ## Build the SPA bundle (dev mode).
	npm run build:ui

build-prod:            ## Build the SPA bundle (minified).
	npm run build:ui:prod

run:                   ## Launch the desktop app.
	$(PY) app.py

# ── Housekeeping ──────────────────────────────────────────────────────────

clean:                 ## Remove build artefacts and caches.
	rm -rf static/ui/dist .pytest_cache .ruff_cache __pycache__
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
	find . -type f -name '*.pyc' -delete
