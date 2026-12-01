"""The database itself protects the data: constraints, defaults and cascades."""

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError


def execute(engine, sql, **params):
    with engine.begin() as connection:
        connection.execute(text(sql), params)


def new_submission(engine, problem, status="queued"):
    submission_id = uuid.uuid4()
    execute(
        engine,
        "INSERT INTO submissions (id, problem_id, code, status) VALUES (:id, :p, 'x', :s)",
        id=submission_id, p=problem.problem_id, s=status,
    )
    return submission_id


def new_result(engine, submission_id, test_case_id, status="passed"):
    execute(
        engine,
        "INSERT INTO test_results (id, submission_id, test_case_id, status) "
        "VALUES (:id, :s, :t, :st)",
        id=uuid.uuid4(), s=submission_id, t=test_case_id, st=status,
    )


def test_new_submission_defaults_to_queued(engine, problem, query):
    submission_id = new_submission(engine, problem)
    status, created_at = query(
        "SELECT status, created_at FROM submissions WHERE id = :i", i=submission_id
    )[0]
    assert status == "queued"
    assert created_at is not None


def test_new_test_case_is_hidden_by_default(engine, problem, query):
    case_id = uuid.uuid4()
    execute(
        engine,
        "INSERT INTO test_cases (id, problem_id, expected_stdout) VALUES (:id, :p, 'x')",
        id=case_id, p=problem.problem_id,
    )
    assert query("SELECT is_hidden FROM test_cases WHERE id = :i", i=case_id)[0][0] is True


@pytest.mark.parametrize("status", ["pending", "timeout", "done", ""])
def test_unknown_submission_status_is_rejected(engine, problem, status):
    with pytest.raises(IntegrityError):
        new_submission(engine, problem, status=status)


@pytest.mark.parametrize("status", ["queued", "running", "passed", "failed", "error", "timed_out"])
def test_every_contract_submission_status_is_accepted(engine, problem, status):
    new_submission(engine, problem, status=status)


def test_unknown_result_status_is_rejected(engine, problem):
    submission_id = new_submission(engine, problem)
    with pytest.raises(IntegrityError):
        new_result(engine, submission_id, problem.sample_id, status="weird")


def test_oom_killed_is_a_valid_result_status(engine, problem):
    new_result(engine, new_submission(engine, problem), problem.sample_id, status="oom_killed")


def test_unknown_output_mode_is_rejected(engine, problem):
    with pytest.raises(IntegrityError):
        execute(engine, "UPDATE problems SET output_mode = 'loose'")


@pytest.mark.parametrize("column", ["time_limit_ms", "memory_limit_mb"])
def test_problem_limits_must_be_positive(engine, problem, column):
    with pytest.raises(IntegrityError):
        execute(engine, f"UPDATE problems SET {column} = 0")


def test_negative_duration_is_rejected(engine, problem):
    submission_id = new_submission(engine, problem)
    with pytest.raises(IntegrityError):
        execute(
            engine,
            "INSERT INTO test_results (id, submission_id, test_case_id, status, duration_ms) "
            "VALUES (:id, :s, :t, 'passed', -1)",
            id=uuid.uuid4(), s=submission_id, t=problem.sample_id,
        )


def test_a_test_case_has_at_most_one_result_per_submission(engine, problem):
    submission_id = new_submission(engine, problem)
    new_result(engine, submission_id, problem.sample_id)
    with pytest.raises(IntegrityError):
        new_result(engine, submission_id, problem.sample_id)


def test_the_same_test_case_may_be_used_by_different_submissions(engine, problem):
    new_result(engine, new_submission(engine, problem), problem.sample_id)
    new_result(engine, new_submission(engine, problem), problem.sample_id)


def test_several_submission_level_results_without_a_test_case_are_allowed(engine, problem, query):
    submission_id = new_submission(engine, problem)
    new_result(engine, submission_id, None, status="error")
    new_result(engine, submission_id, None, status="error")
    assert query("SELECT count(*) FROM test_results")[0][0] == 2


def test_submission_needs_an_existing_problem(engine, problem):
    with pytest.raises(IntegrityError):
        execute(
            engine,
            "INSERT INTO submissions (id, problem_id, code) VALUES (:id, :p, 'x')",
            id=uuid.uuid4(), p=uuid.uuid4(),
        )


def test_result_needs_an_existing_submission(engine, problem):
    with pytest.raises(IntegrityError):
        new_result(engine, uuid.uuid4(), problem.sample_id)


def test_deleting_a_submission_deletes_its_results(engine, problem, query):
    submission_id = new_submission(engine, problem)
    new_result(engine, submission_id, problem.sample_id)
    execute(engine, "DELETE FROM submissions WHERE id = :i", i=submission_id)
    assert query("SELECT count(*) FROM test_results")[0][0] == 0


def test_deleting_a_problem_deletes_its_test_cases(engine, problem, query):
    execute(engine, "DELETE FROM problems WHERE id = :i", i=problem.problem_id)
    assert query("SELECT count(*) FROM test_cases")[0][0] == 0


def test_a_problem_with_submissions_cannot_be_deleted(engine, problem):
    new_submission(engine, problem)
    with pytest.raises(IntegrityError):
        execute(engine, "DELETE FROM problems WHERE id = :i", i=problem.problem_id)


def test_a_test_case_used_by_a_result_cannot_be_deleted(engine, problem):
    new_result(engine, new_submission(engine, problem), problem.sample_id)
    with pytest.raises(IntegrityError):
        execute(engine, "DELETE FROM test_cases WHERE id = :i", i=problem.sample_id)