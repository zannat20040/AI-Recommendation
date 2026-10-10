.PHONY: dev test migrate lint worker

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

worker:
	cd backend && celery -A app.worker.celery_app worker --loglevel=info -Q celery,embedding_migration
