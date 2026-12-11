"""PostgreSQL implementations of the store protocols in shared/store_contracts.py.

Owner: Student 2. The API receives SqlAlchemySubmissionStore and the worker
receives SqlAlchemyEvaluationStore through the configure_* functions that
Student 1 already provides. Neither service imports SQLAlchemy directly.

Both stores build their engine lazily, so they are safe to create before a
Celery worker forks its child processes.
"""

import os
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta

from sqlalchemy import Engine, create_engine, delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from db.models import Problem, Submission, TestCase, TestResult
from db.urls import normalize_database_url
from shared.contracts import TestCaseContract, TestResultDraft
from shared.enums import (
    TERMINAL_STATUSES,
    OutputMode,
    SubmissionStatus,
    TestResultStatus,
)
from shared.store_contracts import (
    EvaluationJob,
    ProblemRecord,
    SampleRunJob,
    SubmissionDetail,
    SubmissionRecord,
    TestResultRecord,
)


class ProblemNotFoundError(LookupError):
    """create() was called with a problem_id that does not exist."""


class SubmissionNotFoundError(LookupError):
    """save_results() was called for a submission that does not exist."""


class ClaimLostError(RuntimeError):
    """save_results() was called by a worker that no longer owns the submission."""


def _violated_constraint(exc: IntegrityError) -> str | None:
    """Name of the PostgreSQL constraint behind an IntegrityError, if known."""
    diag = getattr(exc.orig, "diag", None)
    return getattr(diag, "constraint_name", None)


class _PostgresStore:
    """Engine and session handling shared by both stores."""

    def __init__(
        self,
        database_url: str | None = None,
        engine: Engine | None = None,
    ) -> None:
        self._database_url = database_url
        self._engine = engine
        self._owns_engine = engine is None
        self._pid = os.getpid()
        self._sessions: sessionmaker[Session] | None = None
        self._lock = threading.Lock()

    def _get_sessions(self) -> sessionmaker[Session]:
        with self._lock:
            forked = self._owns_engine and self._pid != os.getpid()
            if self._sessions is None or forked:
                if self._owns_engine:
                    url = self._database_url or os.environ.get("DATABASE_URL")
                    if not url:
                        raise RuntimeError("DATABASE_URL is not set")
                    if self._engine is not None:
                        # We are in a forked child: drop the parent's pooled
                        # connections without closing them for the parent.
                        self._engine.dispose(close=False)
                    self._engine = create_engine(
                        normalize_database_url(url), pool_pre_ping=True, pool_size=5, max_overflow=5
                    )
                    self._pid = os.getpid()
                self._sessions = sessionmaker(self._engine, expire_on_commit=False)
            return self._sessions

    @contextmanager
    def _session(self) -> Iterator[Session]:
        """One transaction: commit on success, roll back on any exception."""
        with self._get_sessions()() as session:
            with session.begin():
                yield session

    def ping(self) -> None:
        with self._session() as session:
            session.execute(text("SELECT 1"))

    def close(self) -> None:
        if self._owns_engine and self._engine is not None:
            self._engine.dispose()
            self._engine = None
            self._sessions = None


def _to_submission_record(row: Submission) -> SubmissionRecord:
    return SubmissionRecord(
        id=row.id,
        problem_id=row.problem_id,
        code=row.code,
        status=SubmissionStatus(row.status),
        created_at=row.created_at,
        finished_at=row.finished_at,
    )


def _to_result_record(row: TestResult, is_hidden: bool | None) -> TestResultRecord:
    # Output produced on a hidden test case is never returned: a passing run
    # would reveal the expected output, and a program can echo its stdin.
    hidden = bool(is_hidden)
    return TestResultRecord(
        id=row.id,
        test_case_id=row.test_case_id,
        status=TestResultStatus(row.status),
        actual_stdout="" if hidden else row.actual_stdout,
        stderr="" if hidden else row.stderr,
        exit_code=row.exit_code,
        duration_ms=row.duration_ms,
    )


class SqlAlchemySubmissionStore(_PostgresStore):
    """Used by the API: create submissions, read them, list public problems."""

    def create(
        self,
        problem_id: uuid.UUID,
        code: str,
        submission_id: uuid.UUID | None = None,
    ) -> SubmissionDetail:
        new_id = submission_id or uuid.uuid4()
        # ON CONFLICT DO NOTHING makes a repeated submission_id a no-op, even
        # when two requests with the same id arrive at the same moment.
        statement = (
            pg_insert(Submission)
            .values(
                id=new_id,
                problem_id=problem_id,
                code=code,
                status=SubmissionStatus.QUEUED.value,
            )
            .on_conflict_do_nothing(index_elements=["id"])
        )
        try:
            with self._session() as session:
                session.execute(statement)
        except IntegrityError as exc:
            if _violated_constraint(exc) == "fk_submissions_problem_id_problems":
                raise ProblemNotFoundError(str(problem_id)) from exc
            raise
        detail = self.get(new_id)
        if detail is None:  # cannot happen: the row was just inserted or existed
            raise RuntimeError(f"submission {new_id} disappeared after create")
        return detail

    def get(self, submission_id: uuid.UUID) -> SubmissionDetail | None:
        with self._session() as session:
            row = session.get(Submission, submission_id)
            if row is None:
                return None
            result_rows = session.execute(
                select(TestResult, TestCase.is_hidden)
                .outerjoin(TestCase, TestResult.test_case_id == TestCase.id)
                .where(TestResult.submission_id == submission_id)
                .order_by(TestResult.test_case_id, TestResult.id)
            ).all()
            return SubmissionDetail(
                submission=_to_submission_record(row),
                results=tuple(
                    _to_result_record(result, is_hidden)
                    for result, is_hidden in result_rows
                ),
            )

    def list_problems(self) -> tuple[ProblemRecord, ...]:
        with self._session() as session:
            rows = session.scalars(
                select(Problem).order_by(Problem.title, Problem.id)
            ).all()
            return tuple(
                ProblemRecord(
                    id=row.id,
                    title=row.title,
                    description=row.description,
                    time_limit_ms=row.time_limit_ms,
                    memory_limit_mb=row.memory_limit_mb,
                    output_mode=OutputMode(row.output_mode),
                )
                for row in rows
            )


class SqlAlchemyEvaluationStore(_PostgresStore):
    """Used by the worker: claim a job, save its results, recover stale jobs.

    Every method that changes a submission first locks its row with
    SELECT ... FOR UPDATE, so claim, save and stale recovery can never
    interleave on the same submission.
    """

    def claim_job(
        self,
        submission_id: uuid.UUID,
        worker_id: str,
    ) -> EvaluationJob | None:
        with self._session() as session:
            row = session.execute(
                select(Submission).where(Submission.id == submission_id).with_for_update()
            ).scalar_one_or_none()
            if row is None or SubmissionStatus(row.status) in TERMINAL_STATUSES:
                return None
            # A row that is already "running" is claimed again on purpose: that
            # is what a redelivered Celery task (worker crash, retry) needs.
            session.execute(
                update(Submission)
                .where(Submission.id == submission_id)
                .values(
                    status=SubmissionStatus.RUNNING.value,
                    started_at=func.now(),
                    worker_id=worker_id,
                )
            )
            problem = session.get(Problem, row.problem_id)
            tests = session.scalars(
                select(TestCase)
                .where(TestCase.problem_id == row.problem_id)
                .order_by(TestCase.id)
            ).all()
            return EvaluationJob(
                submission_id=row.id,
                code=row.code,
                time_limit_ms=problem.time_limit_ms,
                memory_limit_mb=problem.memory_limit_mb,
                output_mode=OutputMode(problem.output_mode),
                tests=tuple(TestCaseContract.model_validate(test) for test in tests),
            )

    def get_sample_job(
        self,
        problem_id: uuid.UUID,
        code: str,
    ) -> SampleRunJob | None:
        with self._session() as session:
            problem = session.get(Problem, problem_id)
            if problem is None:
                return None
            tests = session.scalars(
                select(TestCase)
                .where(
                    TestCase.problem_id == problem_id,
                    TestCase.is_hidden.is_(False),
                )
                .order_by(TestCase.id)
            ).all()
            return SampleRunJob(
                problem_id=problem.id,
                code=code,
                time_limit_ms=problem.time_limit_ms,
                memory_limit_mb=problem.memory_limit_mb,
                output_mode=OutputMode(problem.output_mode),
                tests=tuple(TestCaseContract.model_validate(test) for test in tests),
            )

    def save_results(
        self,
        submission_id: uuid.UUID,
        results: tuple[TestResultDraft, ...],
        final_status: SubmissionStatus,
        worker_id: str,
    ) -> None:
        if final_status not in TERMINAL_STATUSES:
            raise ValueError(f"final_status must be terminal, got {final_status.value}")
        with self._session() as session:
            row = session.execute(
                select(Submission).where(Submission.id == submission_id).with_for_update()
            ).scalar_one_or_none()
            if row is None:
                raise SubmissionNotFoundError(str(submission_id))
            if row.worker_id != worker_id:
                # The sweeper re-queued the job, or another worker claimed it.
                raise ClaimLostError(
                    f"submission {submission_id} is no longer claimed by {worker_id}"
                )
            # Replace, never append: running the same job twice gives one result set.
            session.execute(
                delete(TestResult).where(TestResult.submission_id == submission_id)
            )
            session.add_all(
                TestResult(
                    submission_id=submission_id,
                    test_case_id=draft.test_case_id,
                    status=draft.status.value,
                    actual_stdout=draft.actual_stdout,
                    stderr=draft.stderr,
                    exit_code=draft.exit_code,
                    duration_ms=draft.duration_ms,
                )
                for draft in results
            )
            session.execute(
                update(Submission)
                .where(Submission.id == submission_id)
                .values(status=final_status.value, finished_at=func.now())
            )

    def find_stale_running(self, threshold_seconds: float) -> tuple[uuid.UUID, ...]:
        cutoff = func.now() - timedelta(seconds=threshold_seconds)
        # SKIP LOCKED: rows another transaction is working on (a claim, a save,
        # another sweeper) are left alone instead of waited for.
        stale = (
            select(Submission.id)
            .where(
                Submission.status == SubmissionStatus.RUNNING.value,
                func.coalesce(Submission.started_at, Submission.created_at) < cutoff,
            )
            .order_by(Submission.created_at)
            .with_for_update(skip_locked=True)
        )
        with self._session() as session:
            rows = session.execute(
                update(Submission)
                .where(Submission.id.in_(stale))
                .values(
                    status=SubmissionStatus.QUEUED.value,
                    worker_id=None,
                    started_at=None,
                )
                .returning(Submission.id)
            ).all()
            return tuple(row.id for row in rows)