"""The Alembic migration builds exactly the schema the models describe."""

from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import inspect

from db.tests.helpers import alembic_config

TABLES = {"problems", "test_cases", "submissions", "test_results"}
REQUIRED_INDEXES = {
    "ix_test_case_problem_id",
    "ix_submission_status",
    "ix_submission_created_at",
    "ix_test_result_submission_id",
}


def test_upgrade_creates_the_four_tables(engine):
    assert TABLES <= set(inspect(engine).get_table_names())


def test_required_indexes_and_unique_constraint_exist(engine):
    inspector = inspect(engine)
    index_names = {ix["name"] for table in TABLES for ix in inspector.get_indexes(table)}
    unique_names = {uq["name"] for uq in inspector.get_unique_constraints("test_results")}
    assert REQUIRED_INDEXES <= index_names
    assert "uq_test_result_submission_case" in unique_names


def test_columns_the_contracts_need_exist(engine):
    inspector = inspect(engine)
    submissions = {c["name"] for c in inspector.get_columns("submissions")}
    assert {"id", "problem_id", "code", "status", "created_at",
            "started_at", "finished_at", "worker_id"} <= submissions
    problems = {c["name"] for c in inspector.get_columns("problems")}
    assert {"id", "title", "description", "time_limit_ms",
            "memory_limit_mb", "output_mode"} <= problems
    results = {c["name"] for c in inspector.get_columns("test_results")}
    assert {"id", "submission_id", "test_case_id", "status", "actual_stdout",
            "stderr", "exit_code", "duration_ms"} <= results


def test_models_and_migration_agree(database_url, engine):
    with alembic_config(database_url) as config:
        command.check(config)  # raises if the models differ from the migrated database


def test_there_is_a_single_migration_head(database_url):
    with alembic_config(database_url) as config:
        assert len(ScriptDirectory.from_config(config).get_heads()) == 1


def test_downgrade_to_base_then_upgrade_again(database_url, engine):
    with alembic_config(database_url) as config:
        try:
            command.downgrade(config, "base")
            assert set(inspect(engine).get_table_names()) == {"alembic_version"}
        finally:
            command.upgrade(config, "head")
    assert TABLES <= set(inspect(engine).get_table_names())