.PHONY: install dev worker test docker-up docker-down

install:
	python3 -m venv .venv
	.venv/bin/pip install -e ".[dev]"

dev:
	.venv/bin/uvicorn app.main:app --reload

worker:
	.venv/bin/python -m app.worker

test:
	.venv/bin/pytest

docker-up:
	docker compose up --build

docker-down:
	docker compose down
