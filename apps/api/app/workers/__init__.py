"""Background workers (LLD §18): `celery -A app.workers worker` and the outbox relay."""

from app.workers.celery_app import celery

__all__ = ["celery"]
