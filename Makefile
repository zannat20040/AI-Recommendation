.PHONY: dev test migrate lint

dev:
	docker compose up -d
	cd backend && uvicorn app.main:app --reload

test:
	cd backend && pytest

smoke:
	cd backend && pytest -m smoke

migrate:
	cd backend && alembic upgrade head

lint:
	cd backend && black --check . && ruff check .
