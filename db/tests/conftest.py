"""Fixtures for the database tests.

The tests run against a real PostgreSQL database named by TEST_DATABASE_URL and
are skipped when it is not set. The schema is built by Alembic itself, so the
migration is exercised on every run, and all tables are emptied before each test.
Run them from the repository root:

    python -m pytest db/tests
"""

import os
from dataclasses import dataclass
from uuid import UUID

import pytest
from alembic import command
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from db.adapters import SqlAlchemyEvaluationStore, SqlAlchemySubmissionStore
from db.models import Problem, TestCase
from db.tests.helpers import HIDDEN_CASE_ID, PROBLEM_ID, SAMPLE_CASE_ID, alembic_config


@pytest.fixture(scope="session")
def database_url() -> str:
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL is not set (a PostgreSQL test database is required)")
    name = make_url(url).database or ""
    if not name.endswith("_test"):
        pytest.exit(
            f"Refusing to run: the test database name must end with '_test' (got {name!r}). "
            "These tests erase all data.",
            returncode=2,
        )
    if url == os.environ.get("DATABASE_URL"):
        pytest.exit("Refusing to run: TEST_DATABASE_URL is the same as DATABASE_URL.", returncode=2)
    return url


@pytest.fixture(scope="session")
def engine(database_url):
    """Test database with the schema built by the real Alembic migration."""
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(text("DROP SCHEMA public CASCADE"))
        connection.execute(text("CREATE SCHEMA public"))
    with alembic_config(database_url) as config:
        command.upgrade(config, "head")
    yield engine
    engine.dispose()


@pytest.fixture(autouse=True)
def clean_db(request):
    """Tests that use the database start with empty tables; the others are not affected."""
    if not {"database_url", "engine"} & set(request.fixturenames):
        return
    engine = request.getfixturevalue("engine")
    with engine.begin() as connection:
        connection.execute(
            text("TRUNCATE test_results, submissions, test_cases, problems CASCADE")
        )


@pytest.fixture
def query(engine):
    """query("SELECT ... WHERE id = :id", id=...) -> list of rows."""

    def run(sql: str, **params):
        with engine.connect() as connection:
            return connection.execute(text(sql), params).all()

    return run


@dataclass(frozen=True)
class SeededProblem:
    problem_id: UUID
    sample_id: UUID
    hidden_id: UUID


@pytest.fixture
def problem(engine) -> SeededProblem:
    """One problem with a sample test case and a hidden test case."""
    with Session(engine) as session:
        session.add(
            Problem(
                id=PROBLEM_ID,
                title="Double It",
                description="Print twice the number.",
                time_limit_ms=5000,
                memory_limit_mb=256,
            )
        )
        session.flush()
        session.add_all(
            [
                TestCase(id=SAMPLE_CASE_ID, problem_id=PROBLEM_ID, stdin="2\n",
                         expected_stdout="4\n", is_hidden=False),
                TestCase(id=HIDDEN_CASE_ID, problem_id=PROBLEM_ID, stdin="21\n",
                         expected_stdout="42\n", is_hidden=True),
            ]
        )
        session.commit()
    return SeededProblem(PROBLEM_ID, SAMPLE_CASE_ID, HIDDEN_CASE_ID)


@pytest.fixture
def submission_store(database_url):
    store = SqlAlchemySubmissionStore(database_url)
    yield store
    store.close()


@pytest.fixture
def evaluation_store(database_url):
    store = SqlAlchemyEvaluationStore(database_url)
    yield store
    store.close()