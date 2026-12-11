"""SqlAlchemyEvaluationStore: what the worker uses."""

import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from db.adapters import ClaimLostError, SubmissionNotFoundError
from shared.contracts import TestResultDraft as ResultDraft
from shared.enums import SubmissionStatus
from shared.enums import TestResultStatus as ResultStatus


def draft(case_id, status=ResultStatus.PASSED, out="x\n"):
    return ResultDraft(
        test_case_id=case_id, status=status, actual_stdout=out, exit_code=0, duration_ms=10
    )


@pytest.fixture
def submission_id(submission_store, problem):
    return submission_store.create(problem.problem_id, "print(int(input())*2)").submission.id


def state(query, submission_id):
    """(status, worker_id, started_at is set, finished_at is set)"""
    status, worker, started, finished = query(
        "SELECT status, worker_id, started_at, finished_at FROM submissions WHERE id = :i",
        i=submission_id,
    )[0]
    return status, worker, started is not None, finished is not None


def result_count(query, submission_id):
    return query("SELECT count(*) FROM test_results WHERE submission_id = :i", i=submission_id)[0][0]


def make_old(engine, *submission_ids, minutes=10):
    with engine.begin() as connection:
        connection.execute(
            text("UPDATE submissions SET started_at = now() - make_interval(mins => :m) "
                 "WHERE id = ANY(:ids)"),
            {"m": minutes, "ids": list(submission_ids)},
        )


# ---------------------------------------------------------------- claim_job


def test_claim_of_an_unknown_submission_returns_none(evaluation_store):
    assert evaluation_store.claim_job(uuid.uuid4(), "w1") is None


def test_claim_returns_the_job_with_limits_mode_and_all_tests(evaluation_store, submission_id, problem):
    job = evaluation_store.claim_job(submission_id, "w1")
    assert job.submission_id == submission_id
    assert job.code == "print(int(input())*2)"
    assert (job.time_limit_ms, job.memory_limit_mb) == (5000, 256)
    assert job.output_mode.value == "normalized"
    assert {t.id for t in job.tests} == {problem.sample_id, problem.hidden_id}


def test_the_worker_receives_hidden_tests_with_their_expected_output(evaluation_store, submission_id, problem):
    job = evaluation_store.claim_job(submission_id, "w1")
    hidden = {t.id: t for t in job.tests}[problem.hidden_id]
    assert hidden.is_hidden is True
    assert hidden.stdin == "21\n"
    assert hidden.expected_stdout == "42\n"


def test_claim_marks_the_submission_running(evaluation_store, submission_id, query):
    evaluation_store.claim_job(submission_id, "w1")
    assert state(query, submission_id) == ("running", "w1", True, False)


def test_claim_of_a_running_submission_by_another_worker_takes_it_over(evaluation_store, submission_id, query):
    evaluation_store.claim_job(submission_id, "w1")
    assert evaluation_store.claim_job(submission_id, "w2") is not None
    assert state(query, submission_id)[1] == "w2"


@pytest.mark.parametrize("final", ["passed", "failed", "error", "timed_out"])
def test_claim_of_a_finished_submission_returns_none(evaluation_store, submission_id, engine, query, final):
    with engine.begin() as connection:
        connection.execute(text("UPDATE submissions SET status = :s"), {"s": final})
    assert evaluation_store.claim_job(submission_id, "w1") is None
    assert state(query, submission_id)[0] == final  # untouched


def test_claim_for_a_problem_without_tests_returns_an_empty_test_list(evaluation_store, submission_id, engine):
    with engine.begin() as connection:
        connection.execute(text("DELETE FROM test_cases"))
    assert evaluation_store.claim_job(submission_id, "w1").tests == ()


# -------------------------------------------------------------- sample runs


def test_sample_job_contains_only_published_tests(evaluation_store, problem):
    job = evaluation_store.get_sample_job(problem.problem_id, "print(4)")

    assert job is not None
    assert job.problem_id == problem.problem_id
    assert job.code == "print(4)"
    assert (job.time_limit_ms, job.memory_limit_mb) == (5000, 256)
    assert job.output_mode.value == "normalized"
    assert {test.id for test in job.tests} == {problem.sample_id}
    assert all(test.is_hidden is False for test in job.tests)


def test_sample_job_for_an_unknown_problem_returns_none(evaluation_store):
    assert evaluation_store.get_sample_job(uuid.uuid4(), "print(4)") is None


# -------------------------------------------------------------- save_results


def test_save_stores_results_status_and_finish_time(evaluation_store, submission_store, submission_id, problem, query):
    evaluation_store.claim_job(submission_id, "w1")
    evaluation_store.save_results(
        submission_id,
        (draft(problem.sample_id, out="4\n"), draft(problem.hidden_id, out="42\n")),
        SubmissionStatus.PASSED,
        "w1",
    )
    assert state(query, submission_id) == ("passed", "w1", True, True)
    detail = submission_store.get(submission_id)
    assert detail.submission.status is SubmissionStatus.PASSED
    assert detail.submission.finished_at is not None
    assert len(detail.results) == 2


def test_saving_again_replaces_the_previous_results(evaluation_store, submission_id, problem, query):
    evaluation_store.claim_job(submission_id, "w1")
    evaluation_store.save_results(
        submission_id, (draft(problem.sample_id), draft(problem.hidden_id)), SubmissionStatus.PASSED, "w1"
    )
    evaluation_store.save_results(
        submission_id, (draft(problem.sample_id, ResultStatus.FAILED, "5\n"),), SubmissionStatus.FAILED, "w1"
    )
    assert result_count(query, submission_id) == 1
    assert state(query, submission_id)[0] == "failed"


def test_save_without_any_result_still_sets_the_final_status(evaluation_store, submission_id, query):
    evaluation_store.claim_job(submission_id, "w1")
    evaluation_store.save_results(submission_id, (), SubmissionStatus.ERROR, "w1")
    assert state(query, submission_id) == ("error", "w1", True, True)


def test_a_worker_that_lost_the_claim_cannot_save(evaluation_store, submission_id, problem, query):
    evaluation_store.claim_job(submission_id, "w1")
    evaluation_store.claim_job(submission_id, "w2")  # re-claimed, for example after a crash
    with pytest.raises(ClaimLostError):
        evaluation_store.save_results(submission_id, (draft(problem.sample_id),), SubmissionStatus.PASSED, "w1")
    assert result_count(query, submission_id) == 0
    assert state(query, submission_id)[:2] == ("running", "w2")


def test_save_without_a_claim_is_refused(evaluation_store, submission_id, problem, query):
    with pytest.raises(ClaimLostError):
        evaluation_store.save_results(submission_id, (draft(problem.sample_id),), SubmissionStatus.PASSED, "w1")
    assert state(query, submission_id)[0] == "queued"


@pytest.mark.parametrize("final", [SubmissionStatus.QUEUED, SubmissionStatus.RUNNING])
def test_save_needs_a_final_status(evaluation_store, submission_id, query, final):
    evaluation_store.claim_job(submission_id, "w1")
    with pytest.raises(ValueError):
        evaluation_store.save_results(submission_id, (), final, "w1")
    assert state(query, submission_id)[0] == "running"


def test_save_for_an_unknown_submission_raises(evaluation_store):
    with pytest.raises(SubmissionNotFoundError):
        evaluation_store.save_results(uuid.uuid4(), (), SubmissionStatus.ERROR, "w1")


def test_a_failing_save_changes_nothing(evaluation_store, submission_id, problem, query):
    evaluation_store.claim_job(submission_id, "w1")
    evaluation_store.save_results(submission_id, (draft(problem.sample_id),), SubmissionStatus.PASSED, "w1")
    before = state(query, submission_id)
    with pytest.raises(IntegrityError):  # two results for the same test case
        evaluation_store.save_results(
            submission_id,
            (draft(problem.sample_id), draft(problem.sample_id)),
            SubmissionStatus.FAILED,
            "w1",
        )
    assert state(query, submission_id) == before
    assert result_count(query, submission_id) == 1


def test_a_result_for_an_unknown_test_case_rolls_everything_back(evaluation_store, submission_id, problem, query):
    evaluation_store.claim_job(submission_id, "w1")
    with pytest.raises(IntegrityError):
        evaluation_store.save_results(
            submission_id,
            (draft(problem.sample_id), draft(uuid.uuid4())),
            SubmissionStatus.PASSED,
            "w1",
        )
    assert result_count(query, submission_id) == 0
    assert state(query, submission_id)[0] == "running"


# ------------------------------------------------------- find_stale_running


def test_stale_recovery_requeues_only_old_running_submissions(evaluation_store, submission_store, problem, engine, query):
    old = submission_store.create(problem.problem_id, "a").submission.id
    fresh = submission_store.create(problem.problem_id, "b").submission.id
    evaluation_store.claim_job(old, "w1")
    evaluation_store.claim_job(fresh, "w1")
    make_old(engine, old)
    assert evaluation_store.find_stale_running(65) == (old,)
    assert state(query, old) == ("queued", None, False, False)
    assert state(query, fresh)[0] == "running"


def test_stale_recovery_ignores_queued_and_finished_submissions(evaluation_store, submission_store, problem, engine, query):
    queued = submission_store.create(problem.problem_id, "a").submission.id
    done = submission_store.create(problem.problem_id, "b").submission.id
    evaluation_store.claim_job(done, "w1")
    evaluation_store.save_results(done, (), SubmissionStatus.ERROR, "w1")
    make_old(engine, queued, done)
    assert evaluation_store.find_stale_running(65) == ()
    assert state(query, done)[0] == "error"
    assert state(query, queued)[0] == "queued"


def test_a_second_sweep_finds_nothing(evaluation_store, submission_id, engine):
    evaluation_store.claim_job(submission_id, "w1")
    make_old(engine, submission_id)
    assert evaluation_store.find_stale_running(65) == (submission_id,)
    assert evaluation_store.find_stale_running(65) == ()


def test_a_threshold_longer_than_the_age_finds_nothing(evaluation_store, submission_id, engine):
    evaluation_store.claim_job(submission_id, "w1")
    make_old(engine, submission_id, minutes=1)
    assert evaluation_store.find_stale_running(3600) == ()


def test_a_requeued_submission_can_be_claimed_and_finished(evaluation_store, submission_id, problem, engine, query):
    evaluation_store.claim_job(submission_id, "w1")
    make_old(engine, submission_id)
    evaluation_store.find_stale_running(65)
    assert evaluation_store.claim_job(submission_id, "w2") is not None
    evaluation_store.save_results(submission_id, (draft(problem.sample_id),), SubmissionStatus.PASSED, "w2")
    assert state(query, submission_id) == ("passed", "w2", True, True)


def test_the_original_worker_cannot_save_after_recovery(evaluation_store, submission_id, problem, engine):
    evaluation_store.claim_job(submission_id, "w1")
    make_old(engine, submission_id)
    evaluation_store.find_stale_running(65)  # the sweeper gave the job back
    with pytest.raises(ClaimLostError):
        evaluation_store.save_results(submission_id, (draft(problem.sample_id),), SubmissionStatus.PASSED, "w1")


# --------------------------------------------------------------- concurrency


def test_eight_workers_claiming_at_once_leave_one_owner(evaluation_store, submission_id, query):
    with ThreadPoolExecutor(8) as pool:
        jobs = list(pool.map(lambda i: evaluation_store.claim_job(submission_id, f"w{i}"), range(8)))
    assert all(job is not None for job in jobs)
    status, worker, _, _ = state(query, submission_id)
    assert status == "running"
    assert worker in {f"w{i}" for i in range(8)}


def test_four_sweepers_recover_every_stale_submission_exactly_once(evaluation_store, submission_store, problem, engine):
    ids = [submission_store.create(problem.problem_id, "x").submission.id for _ in range(20)]
    for submission_id in ids:
        evaluation_store.claim_job(submission_id, "w1")
    make_old(engine, *ids)
    with ThreadPoolExecutor(4) as pool:
        batches = list(pool.map(lambda _: evaluation_store.find_stale_running(65), range(4)))
    found = [i for batch in batches for i in batch]
    leftover = evaluation_store.find_stale_running(65)
    assert len(found) == len(set(found)), "a submission was recovered twice"
    assert set(found) | set(leftover) == set(ids)
    assert len(found) + len(leftover) == 20