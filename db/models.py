"""SQLAlchemy models for the evaluation schema.

Owner: Student 2. The schema follows db/README.md and the records in
shared/store_contracts.py. Student 1 code never imports this module; only
db/adapters.py and the Alembic environment do.
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from shared.enums import OutputMode, SubmissionStatus, TestResultStatus

# Deterministic constraint names keep Alembic migrations and
# `alembic check` stable. Names given explicitly (the ix_* indexes and
# uq_test_result_submission_case) are kept as written.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def _in_list(values) -> str:
    """Render ('a', 'b') for a CHECK constraint from an enum class."""
    return ", ".join(f"'{member.value}'" for member in values)


class Problem(Base):
    __tablename__ = "problems"
    __table_args__ = (
        CheckConstraint("time_limit_ms > 0", name="time_limit_positive"),
        CheckConstraint("memory_limit_mb > 0", name="memory_limit_positive"),
        CheckConstraint(
            f"output_mode IN ({_in_list(OutputMode)})", name="output_mode_valid"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text)
    time_limit_ms: Mapped[int] = mapped_column(Integer)
    memory_limit_mb: Mapped[int] = mapped_column(Integer)
    output_mode: Mapped[str] = mapped_column(
        String(16), server_default=OutputMode.NORMALIZED.value
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    test_cases: Mapped[list["TestCase"]] = relationship(
        back_populates="problem",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    submissions: Mapped[list["Submission"]] = relationship(back_populates="problem")


class TestCase(Base):
    __test__ = False  # not a pytest test class, despite the name
    __tablename__ = "test_cases"
    __table_args__ = (Index("ix_test_case_problem_id", "problem_id"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    problem_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("problems.id", ondelete="CASCADE")
    )
    stdin: Mapped[str] = mapped_column(Text, server_default="")
    expected_stdout: Mapped[str] = mapped_column(Text)
    is_hidden: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    problem: Mapped["Problem"] = relationship(back_populates="test_cases")
    results: Mapped[list["TestResult"]] = relationship(back_populates="test_case")


class Submission(Base):
    __tablename__ = "submissions"
    __table_args__ = (
        CheckConstraint(
            f"status IN ({_in_list(SubmissionStatus)})", name="status_valid"
        ),
        Index("ix_submission_status", "status"),
        Index("ix_submission_created_at", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    problem_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("problems.id", ondelete="RESTRICT")
    )
    code: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(
        String(32), server_default=SubmissionStatus.QUEUED.value
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    worker_id: Mapped[str | None] = mapped_column(String(128))

    problem: Mapped["Problem"] = relationship(back_populates="submissions")
    results: Mapped[list["TestResult"]] = relationship(
        back_populates="submission",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class TestResult(Base):
    __test__ = False  # not a pytest test class, despite the name
    __tablename__ = "test_results"
    __table_args__ = (
        CheckConstraint(
            f"status IN ({_in_list(TestResultStatus)})", name="status_valid"
        ),
        CheckConstraint("duration_ms >= 0", name="duration_non_negative"),
        Index("ix_test_result_submission_id", "submission_id"),
        # PostgreSQL treats NULLs as distinct, so several submission-level
        # error rows (test_case_id IS NULL) are still allowed.
        UniqueConstraint(
            "submission_id", "test_case_id", name="uq_test_result_submission_case"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    submission_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("submissions.id", ondelete="CASCADE")
    )
    test_case_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("test_cases.id", ondelete="RESTRICT")
    )
    status: Mapped[str] = mapped_column(String(32))
    actual_stdout: Mapped[str] = mapped_column(Text, server_default="")
    stderr: Mapped[str] = mapped_column(Text, server_default="")
    exit_code: Mapped[int | None] = mapped_column(Integer)
    duration_ms: Mapped[int] = mapped_column(Integer, server_default="0")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    submission: Mapped["Submission"] = relationship(back_populates="results")
    test_case: Mapped["TestCase | None"] = relationship(back_populates="results")