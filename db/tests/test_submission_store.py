"""SqlAlchemySubmissionStore: what the API uses."""

import os
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy.orm import Session

from db.adapters import ProblemNotFoundError, SqlAlchemySubmissionStore
from db.models import Problem, TestResult
from shared.enums import OutputMode, SubmissionStatus
from shared.enums import TestResultStatus as ResultStatus


def test_ping_succeeds(submission_store):
    submission_store.ping()


def test_create_returns_a_queued_submission_without_results(submission_store, problem):
    detail = submission_store.create(problem.problem_id, "print(1)")
    assert detail.submission.status is SubmissionStatus.QUEUED
    assert detail.submission.problem_id == problem.problem_id
    assert detail.submission.code == "print(1)"
    assert detail.submission.finished_at is None
    assert detail.results == ()


def test_create_uses_the_given_submission_id(submission_store, problem):
    submission_id = uuid.uuid4()
    detail = submission_store.create(problem.problem_id, "print(1)", submission_id)
    assert detail.submission.id == submission_id


def test_create_with_a_known_id_returns_the_original_unchanged(submission_store, problem):
    submission_id = uuid.uuid4()
    first = submission_store.create(problem.problem_id, "original code", submission_id)
    again = submission_store.create(problem.problem_id, "different code", submission_id)
    assert again.submission.code == "original code"
    assert again.submission.created_at == first.submission.created_at


def test_create_keeps_a_finished_submission_finished(submission_store, evaluation_store, problem):
    from shared.contracts import TestResultDraft as ResultDraft

    submission_id = submission_store.create(problem.problem_id, "print(1)").submission.id
    evaluation_store.claim_job(submission_id, "w1")
    evaluation_store.save_results(
        submission_id,
        (ResultDraft(test_case_id=problem.sample_id, status=ResultStatus.PASSED),),
        SubmissionStatus.PASSED,
        "w1",
    )
    again = submission_store.create(problem.problem_id, "print(1)", submission_id)
    assert again.submission.status is SubmissionStatus.PASSED
    assert len(again.results) == 1


def test_sixteen_simultaneous_creates_with_one_id_make_one_row(submission_store, problem, query):
    submission_id = uuid.uuid4()
    with ThreadPoolExecutor(8) as pool:
        ids = list(pool.map(
            lambda _: submission_store.create(problem.problem_id, "print(1)", submission_id).submission.id,
            range(16),
        ))
    assert set(ids) == {submission_id}
    assert query("SELECT count(*) FROM submissions")[0][0] == 1


def test_create_for_an_unknown_problem_raises(submission_store, problem, query):
    with pytest.raises(ProblemNotFoundError):
        submission_store.create(uuid.uuid4(), "print(1)")
    assert query("SELECT count(*) FROM submissions")[0][0] == 0


def test_get_unknown_submission_returns_none(submission_store):
    assert submission_store.get(uuid.uuid4()) is None


def test_get_returns_the_submission(submission_store, problem):
    created = submission_store.create(problem.problem_id, "print(1)")
    fetched = submission_store.get(created.submission.id)
    assert fetched.submission == created.submission


def _add_results(engine, submission_id, problem):
    with Session(engine) as session:
        session.add_all([
            TestResult(submission_id=submission_id, test_case_id=problem.sample_id, status="passed",
                       actual_stdout="4\n", stderr="sample note", exit_code=0, duration_ms=12),
            TestResult(submission_id=submission_id, test_case_id=problem.hidden_id, status="passed",
                       actual_stdout="42\n", stderr="echo of hidden input", exit_code=0, duration_ms=15),
            TestResult(submission_id=submission_id, test_case_id=None, status="error",
                       stderr="internal error", duration_ms=0),
        ])
        session.commit()


def test_get_includes_all_results(submission_store, engine, problem):
    submission_id = submission_store.create(problem.problem_id, "print(1)").submission.id
    _add_results(engine, submission_id, problem)
    assert len(submission_store.get(submission_id).results) == 3


def test_output_of_a_sample_test_is_visible(submission_store, engine, problem):
    submission_id = submission_store.create(problem.problem_id, "print(1)").submission.id
    _add_results(engine, submission_id, problem)
    by_case = {r.test_case_id: r for r in submission_store.get(submission_id).results}
    assert by_case[problem.sample_id].actual_stdout == "4\n"
    assert by_case[problem.sample_id].stderr == "sample note"


def test_output_of_a_hidden_test_is_never_returned(submission_store, engine, problem):
    submission_id = submission_store.create(problem.problem_id, "print(1)").submission.id
    _add_results(engine, submission_id, problem)
    hidden = {r.test_case_id: r for r in submission_store.get(submission_id).results}[problem.hidden_id]
    assert hidden.actual_stdout == ""
    assert hidden.stderr == ""
    # the verdict itself stays visible
    assert hidden.status is ResultStatus.PASSED
    assert hidden.exit_code == 0
    assert hidden.duration_ms == 15


def test_a_result_without_a_test_case_is_returned_as_is(submission_store, engine, problem):
    submission_id = submission_store.create(problem.problem_id, "print(1)").submission.id
    _add_results(engine, submission_id, problem)
    general = {r.test_case_id: r for r in submission_store.get(submission_id).results}[None]
    assert general.stderr == "internal error"


def test_list_problems_is_empty_without_problems(submission_store):
    assert submission_store.list_problems() == ()


def test_list_problems_returns_public_metadata_only(submission_store, problem):
    (record,) = submission_store.list_problems()
    assert record.id == problem.problem_id
    assert record.title == "Double It"
    assert record.time_limit_ms == 5000
    assert record.memory_limit_mb == 256
    assert record.output_mode is OutputMode.NORMALIZED
    public_fields = set(record.__dataclass_fields__)
    assert public_fields == {"id", "title", "description", "time_limit_ms",
                             "memory_limit_mb", "output_mode"}
    assert "42" not in repr(record)  # nothing of the hidden test case


def test_list_problems_is_sorted_by_title(submission_store, engine, problem):
    with Session(engine) as session:
        session.add(Problem(title="Add Them", description="d", time_limit_ms=1000, memory_limit_mb=64))
        session.commit()
    assert [p.title for p in submission_store.list_problems()] == ["Add Them", "Double It"]


def test_the_store_connects_lazily_and_needs_a_url(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    store = SqlAlchemySubmissionStore()  # no database needed to build it
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        store.ping()


def test_the_store_reads_database_url_from_the_environment(monkeypatch, database_url, problem):
    monkeypatch.setenv("DATABASE_URL", database_url)
    store = SqlAlchemySubmissionStore()
    try:
        assert len(store.list_problems()) == 1
    finally:
        store.close()


@pytest.mark.skipif(not hasattr(os, "fork"), reason="fork is not available on this system")
def test_a_forked_child_process_gets_its_own_connections(submission_store, problem):
    submission_store.ping()  # the parent builds its pool first
    pid = os.fork()
    if pid == 0:  # child
        try:
            submission_store.ping()
            submission_store.list_problems()
            os._exit(0)
        except BaseException:
            os._exit(1)
    _, status = os.waitpid(pid, 0)
    assert os.waitstatus_to_exitcode(status) == 0
    submission_store.ping()  # the parent still works