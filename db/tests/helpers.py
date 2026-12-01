"""Constants and helpers shared by the database tests."""

import os
import uuid
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

from alembic.config import Config

REPO_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_INI = REPO_ROOT / "db" / "migrations" / "alembic.ini"

PROBLEM_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
SAMPLE_CASE_ID = uuid.UUID("00000000-0000-0000-0001-000000000001")
HIDDEN_CASE_ID = uuid.UUID("00000000-0000-0000-0001-000000000101")


@contextmanager
def alembic_config(database_url: str):
    """Alembic configuration that targets database_url (env.py reads DATABASE_URL)."""
    with mock.patch.dict(os.environ, {"DATABASE_URL": database_url}):
        config = Config(str(ALEMBIC_INI))
        config.attributes["configure_logger"] = False
        yield config