"""Student 1's API and worker running on top of the real PostgreSQL stores.

Only two things are replaced: the queue (no Redis: the ids are collected in a
list) and the sandbox (no Docker: the submitted code runs with the local Python).
Everything else is the real code: routes, Celery tasks, comparator and stores.
"""

import subprocess
import sys
import uuid
from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from db.adapters import ClaimLostError, SqlAlchemyEvaluationStore, SqlAlchemySubmissionStore
from services.api.app.dependencies import configure_submission_store
from services.api.app.main import app
from services.worker.worker import tasks
from services.worker.worker.store import configure_evaluation_store
from shared.contracts import SandboxRunResponse
from shared.enums import SubmissionStatus

DOUBLE = "print(int(input()) * 2)"


class FakeSandboxClient:
    """Runs the code with the local interpreter and answers like the real sandbox."""

    def run(self, request):
        done = subprocess.run(
            [sys.executable, "-c", request.code],
            input=request.stdin, capture_output=True, text=True, timeout=20,
        )
        return SandboxRunResponse(
            stdout=done.stdout, stderr=done.stderr, exit_code=done.returncode, duration_ms=1
        )

    def close(self):
        pass


@dataclass
class Stack:
    client: TestClient
    queued: list
    worker_store: SqlAlchemyEvaluationStore
    problem: object

    def submit(self, code=DOUBLE, **extra):
        body = {"problem_id": str(self.problem.problem_id), "code": code, **extra}
        return self.client.post("/api/v1/submissions", json=body)

    def run_worker(self, submission_id):
        return tasks.evaluate_submission.apply(args=(str(submission_id),)).get()

    def read(self, submission_id):
        return self.client.get(f"/api/v1/submissions/{submission_id}")


@pytest.fixture
def stack(database_url, problem, monkeypatch):
    queued = []
    monkeypatch.setattr("services.api.app.routes.enqueue_submission", queued.append)
    monkeypatch.setattr(tasks, "enqueue_submission", queued.append)
    monkeypatch.setattr(tasks, "SandboxClient", FakeSandboxClient)
    api_store = SqlAlchemySubmissionStore(database_url)
    worker_store = SqlAlchemyEvaluationStore(database_url)
    configure_submission_store(app, api_store)
    configure_evaluation_store(worker_store)
    yield Stack(TestClient(app), queued, worker_store, problem)
    api_store.close()
    worker_store.close()


def test_a_correct_submission_goes_from_queued_to_passed(stack, query):
    response = stack.submit()
    assert response.status_code == 202
    submission_id = uuid.UUID(response.json()["id"])
    assert response.json()["status"] == "queued"
    assert stack.queued == [submission_id]

    assert stack.run_worker(submission_id)["status"] == "passed"

    final = stack.read(submission_id).json()
    assert final["status"] == "passed"
    assert final["finished_at"] is not None
    assert len(final["results"]) == 2
    assert {r["status"] for r in final["results"]} == {"passed"}
    assert query("SELECT count(*) FROM test_results")[0][0] == 2


def test_the_api_never_returns_the_output_of_a_hidden_test(stack):
    submission_id = uuid.UUID(stack.submit().json()["id"])
    stack.run_worker(submission_id)
    results = {r["test_case_id"]: r for r in stack.read(submission_id).json()["results"]}
    assert results[str(stack.problem.sample_id)]["actual_stdout"] == "4\n"
    hidden = results[str(stack.problem.hidden_id)]
    assert hidden["actual_stdout"] == ""
    assert hidden["stderr"] == ""
    assert hidden["status"] == "passed"  # the verdict itself is visible


def test_a_wrong_answer_is_failed(stack):
    submission_id = uuid.UUID(stack.submit(code="print(0)").json()["id"])
    assert stack.run_worker(submission_id)["status"] == "failed"
    assert stack.read(submission_id).json()["status"] == "failed"


def test_a_sample_run_executes_only_visible_tests_and_persists_nothing(stack, monkeypatch, query):
    class ImmediateSampleTask:
        def __init__(self, run_id, problem_id, code):
            self.args = (str(run_id), str(problem_id), code)

        def get(self, timeout):
            return tasks.run_sample_tests.apply(args=self.args).get()

    def fake_enqueue(run_id, problem_id, code):
        return ImmediateSampleTask(run_id, problem_id, code)

    monkeypatch.setattr("services.api.app.routes.enqueue_sample_run", fake_enqueue)

    response = stack.client.post(
        "/api/v1/sample-runs",
        json={"problem_id": str(stack.problem.problem_id), "code": DOUBLE},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "passed"
    assert len(body["results"]) == 1
    assert body["results"][0]["test_case_id"] == str(stack.problem.sample_id)
    assert query("SELECT count(*) FROM submissions")[0][0] == 0
    assert query("SELECT count(*) FROM test_results")[0][0] == 0


def test_a_crashing_program_is_an_error(stack):
    submission_id = uuid.UUID(stack.submit(code="import sys; sys.exit(3)").json()["id"])
    assert stack.run_worker(submission_id)["status"] == "error"
    assert stack.read(submission_id).json()["status"] == "error"


def test_sending_the_same_submission_id_twice_gives_one_submission(stack, query):
    submission_id = str(uuid.uuid4())
    first = stack.submit(submission_id=submission_id)
    again = stack.submit(code="print(999)", submission_id=submission_id)
    assert first.json()["id"] == again.json()["id"] == submission_id
    assert query("SELECT count(*) FROM submissions")[0][0] == 1
    assert query("SELECT code FROM submissions")[0][0] == DOUBLE  # the original code is kept


def test_a_finished_submission_is_not_processed_again(stack):
    submission_id = uuid.UUID(stack.submit().json()["id"])
    assert stack.run_worker(submission_id)["status"] == "passed"
    assert stack.run_worker(submission_id)["status"] == "skipped"


def test_an_unknown_submission_is_404(stack):
    assert stack.read(uuid.uuid4()).status_code == 404


def test_the_problem_list_has_public_fields_only(stack):
    response = stack.client.get("/api/v1/problems")
    assert response.status_code == 200
    (item,) = response.json()
    assert item["title"] == "Double It"
    assert set(item) == {"id", "title", "description", "time_limit_ms", "memory_limit_mb", "output_mode"}


def test_a_job_lost_by_a_crashed_worker_is_recovered_and_finished(stack, engine, query):
    submission_id = uuid.UUID(stack.submit().json()["id"])
    # a worker takes the job and dies before saving anything
    assert stack.worker_store.claim_job(submission_id, "crashed-worker") is not None
    assert stack.read(submission_id).json()["status"] == "running"
    with engine.begin() as connection:
        connection.execute(text("UPDATE submissions SET started_at = now() - interval '10 minutes'"))
    stack.queued.clear()

    swept = tasks.requeue_stale_submissions.apply().get()
    assert swept["requeued"] == 1
    assert swept["submission_ids"] == [str(submission_id)]
    assert stack.queued == [submission_id]  # the sweeper put it back on the queue
    assert stack.read(submission_id).json()["status"] == "queued"

    assert stack.run_worker(submission_id)["status"] == "passed"
    assert stack.read(submission_id).json()["status"] == "passed"

    # the crashed worker comes back to life too late: it cannot overwrite anything
    with pytest.raises(ClaimLostError):
        stack.worker_store.save_results(submission_id, (), SubmissionStatus.ERROR, "crashed-worker")
    assert stack.read(submission_id).json()["status"] == "passed"
    assert query("SELECT count(*) FROM test_results")[0][0] == 2


def test_the_sweeper_leaves_running_jobs_alone(stack):
    submission_id = uuid.UUID(stack.submit().json()["id"])
    stack.worker_store.claim_job(submission_id, "busy-worker")
    stack.queued.clear()
    assert tasks.requeue_stale_submissions.apply().get() == {"requeued": 0, "submission_ids": []}
    assert stack.read(submission_id).json()["status"] == "running"