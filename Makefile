PYTHON ?= ./venv/bin/python
PYTEST ?= ./venv/bin/pytest
RUFF ?= ./venv/bin/ruff

.PHONY: sync-config validate-config test lint up down ci-up ci-down

sync-config:
	$(PYTHON) -m kg_core.config sync --config config.yml --output docker-compose.yml --gpu-mode strict

validate-config:
	$(PYTHON) -m kg_core.config validate --config config.yml

lint:
	$(RUFF) check kg_core services tests

test:
	$(PYTEST) -v

up: sync-config
	docker compose up -d --build

down:
	docker compose down

ci-up:
	docker compose -f docker-compose.ci.yml up -d --build

ci-down:
	docker compose -f docker-compose.ci.yml down -v
