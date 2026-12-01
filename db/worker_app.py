"""Celery entry point of the worker with the PostgreSQL store plugged in.

Student 1's tasks need an evaluation store. This module configures ours and
exposes the same Celery app, tasks included:

    celery -A db.worker_app:celery_app worker -Q evaluation
"""

from db.adapters import SqlAlchemyEvaluationStore
from services.worker.worker.store import configure_evaluation_store
from services.worker.worker.tasks import celery_app

configure_evaluation_store(SqlAlchemyEvaluationStore())

__all__ = ["celery_app"]