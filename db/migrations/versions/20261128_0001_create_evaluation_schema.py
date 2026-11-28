"""create evaluation schema

Revision ID: 0001
Revises:
Create Date: 2026-11-28 20:05:05.481436
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "0001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Status lists are written out on purpose: a migration is a frozen snapshot and
# must not import live code (shared/enums.py may change in later revisions).


def upgrade() -> None:
    # 1. problems
    op.create_table(
        "problems",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("time_limit_ms", sa.Integer(), nullable=False),
        sa.Column("memory_limit_mb", sa.Integer(), nullable=False),
        sa.Column("output_mode", sa.String(length=16), server_default="normalized", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("time_limit_ms > 0", name=op.f("ck_problems_time_limit_positive")),
        sa.CheckConstraint("memory_limit_mb > 0", name=op.f("ck_problems_memory_limit_positive")),
        sa.CheckConstraint("output_mode IN ('exact', 'normalized')", name=op.f("ck_problems_output_mode_valid")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_problems")),
    )

    # 2. test_cases
    op.create_table(
        "test_cases",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("problem_id", sa.Uuid(), nullable=False),
        sa.Column("stdin", sa.Text(), server_default="", nullable=False),
        sa.Column("expected_stdout", sa.Text(), nullable=False),
        sa.Column("is_hidden", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["problem_id"], ["problems.id"], name=op.f("fk_test_cases_problem_id_problems"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_test_cases")),
    )
    op.create_index("ix_test_case_problem_id", "test_cases", ["problem_id"], unique=False)

    # 3. submissions
    op.create_table(
        "submissions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("problem_id", sa.Uuid(), nullable=False),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=32), server_default="queued", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("worker_id", sa.String(length=128), nullable=True),
        sa.CheckConstraint("status IN ('queued', 'running', 'passed', 'failed', 'error', 'timed_out')", name=op.f("ck_submissions_status_valid")),
        sa.ForeignKeyConstraint(["problem_id"], ["problems.id"], name=op.f("fk_submissions_problem_id_problems"), ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_submissions")),
    )
    op.create_index("ix_submission_status", "submissions", ["status"], unique=False)
    op.create_index("ix_submission_created_at", "submissions", ["created_at"], unique=False)

    # 4. test_results
    op.create_table(
        "test_results",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("submission_id", sa.Uuid(), nullable=False),
        sa.Column("test_case_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("actual_stdout", sa.Text(), server_default="", nullable=False),
        sa.Column("stderr", sa.Text(), server_default="", nullable=False),
        sa.Column("exit_code", sa.Integer(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), server_default="0", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("status IN ('passed', 'failed', 'error', 'timed_out', 'oom_killed')", name=op.f("ck_test_results_status_valid")),
        sa.CheckConstraint("duration_ms >= 0", name=op.f("ck_test_results_duration_non_negative")),
        sa.ForeignKeyConstraint(["submission_id"], ["submissions.id"], name=op.f("fk_test_results_submission_id_submissions"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["test_case_id"], ["test_cases.id"], name=op.f("fk_test_results_test_case_id_test_cases"), ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_test_results")),
        sa.UniqueConstraint("submission_id", "test_case_id", name="uq_test_result_submission_case"),
    )
    op.create_index("ix_test_result_submission_id", "test_results", ["submission_id"], unique=False)


def downgrade() -> None:
    # Reverse order: children first, then parents.
    op.drop_index("ix_test_result_submission_id", table_name="test_results")
    op.drop_table("test_results")
    op.drop_index("ix_submission_created_at", table_name="submissions")
    op.drop_index("ix_submission_status", table_name="submissions")
    op.drop_table("submissions")
    op.drop_index("ix_test_case_problem_id", table_name="test_cases")
    op.drop_table("test_cases")
    op.drop_table("problems")