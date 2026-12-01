"""ASGI entry point of the API with the PostgreSQL store plugged in.

Student 1's application starts without a store (every request answers 503
until one is configured). This module configures ours and exposes the same app:

    uvicorn db.api_app:app --host 0.0.0.0 --port 8000
"""

from db.adapters import SqlAlchemySubmissionStore
from services.api.app.dependencies import configure_submission_store
from services.api.app.main import app

configure_submission_store(app, SqlAlchemySubmissionStore())