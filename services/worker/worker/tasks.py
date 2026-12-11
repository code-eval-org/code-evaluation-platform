from uuid import UUID

from celery import Task

from services.worker.worker.comparator import determine_final_status, evaluate_run
from services.worker.worker.config import worker_settings
from services.worker.worker.sandbox_client import SandboxClient, SandboxUnavailable
from services.worker.worker.store import get_evaluation_store
from shared.celery import celery_app, enqueue_submission
from shared.config import settings
from shared.contracts import (
    SampleRunResult,
    SandboxLimits,
    SandboxRunRequest,
    TestCaseContract,
    TestResultDraft,
)
from shared.enums import SubmissionStatus, TestResultStatus
from shared.store_contracts import EvaluationJob, SampleRunJob


def _sandbox_limits(time_limit_ms: int, memory_limit_mb: int) -> SandboxLimits:
    wall_timeout_ms = int(settings.sandbox_timeout_s * 1000)
    wall_timeout_ms = max(wall_timeout_ms, time_limit_ms + 1000)
    return SandboxLimits(
        time_limit_ms=time_limit_ms,
        memory_limit_mb=memory_limit_mb,
        wall_timeout_ms=wall_timeout_ms,
        pids_limit=settings.sandbox_pids_limit,
        cpu_nanos=settings.sandbox_cpu_nanos,
    )


def _run_request(
    run_id: str,
    code: str,
    test_case: TestCaseContract,
    limits: SandboxLimits,
) -> SandboxRunRequest:
    return SandboxRunRequest(
        run_id=run_id,
        image=settings.sandbox_image,
        code=code,
        stdin=test_case.stdin,
        limits=limits,
    )


def build_run_request(
    job: EvaluationJob,
    test_case: TestCaseContract,
) -> SandboxRunRequest:
    return _run_request(
        f"{job.submission_id}:{test_case.id}",
        job.code,
        test_case,
        _sandbox_limits(job.time_limit_ms, job.memory_limit_mb),
    )


def build_sample_run_request(
    job: SampleRunJob,
    test_case: TestCaseContract,
    run_id: str,
) -> SandboxRunRequest:
    return _run_request(
        f"{run_id}:{test_case.id}",
        job.code,
        test_case,
        _sandbox_limits(job.time_limit_ms, job.memory_limit_mb),
    )


@celery_app.task(bind=True, name="worker.tasks.evaluate_submission")
def evaluate_submission(self: Task, submission_id: str) -> dict[str, str]:
    resolved_id = UUID(str(submission_id))
    store = get_evaluation_store()
    job = store.claim_job(resolved_id, worker_settings.worker_id)
    if job is None:
        return {"submission_id": str(resolved_id), "status": "skipped"}

    client = SandboxClient()
    drafts: list[TestResultDraft] = []
    try:
        for test_case in job.tests:
            response = client.run(build_run_request(job, test_case))
            drafts.append(
                evaluate_run(
                    response,
                    test_case.expected_stdout,
                    job.output_mode,
                    test_case.id,
                )
            )
    except SandboxUnavailable as exc:
        raise self.retry(exc=exc, countdown=5, max_retries=3) from exc
    except Exception as exc:
        error_result = TestResultDraft(
            test_case_id=None,
            status=TestResultStatus.ERROR,
            stderr=str(exc),
        )
        store.save_results(
            resolved_id,
            (error_result,),
            SubmissionStatus.ERROR,
            worker_settings.worker_id,
        )
        return {"submission_id": str(resolved_id), "status": "error"}
    finally:
        client.close()

    final_status = determine_final_status(drafts)
    store.save_results(
        resolved_id,
        tuple(drafts),
        final_status,
        worker_settings.worker_id,
    )
    return {"submission_id": str(resolved_id), "status": final_status.value}


@celery_app.task(name="worker.tasks.run_sample_tests")
def run_sample_tests(run_id: str, problem_id: str, code: str) -> dict[str, object]:
    resolved_problem_id = UUID(str(problem_id))
    job = get_evaluation_store().get_sample_job(resolved_problem_id, code)
    if job is None:
        return SampleRunResult(
            status=SubmissionStatus.ERROR,
            message="Problem not found.",
        ).model_dump(mode="json")
    if not job.tests:
        return SampleRunResult(
            status=SubmissionStatus.ERROR,
            message="No published sample tests are available for this problem.",
        ).model_dump(mode="json")

    client = SandboxClient()
    drafts: list[TestResultDraft] = []
    try:
        for test_case in job.tests:
            response = client.run(build_sample_run_request(job, test_case, run_id))
            drafts.append(
                evaluate_run(
                    response,
                    test_case.expected_stdout,
                    job.output_mode,
                    test_case.id,
                )
            )
    except SandboxUnavailable as exc:
        return SampleRunResult(
            status=SubmissionStatus.ERROR,
            message=f"The sample runner is unavailable: {exc}",
        ).model_dump(mode="json")
    except Exception as exc:
        return SampleRunResult(
            status=SubmissionStatus.ERROR,
            message=f"The sample run failed: {exc}",
        ).model_dump(mode="json")
    finally:
        client.close()

    final_status = determine_final_status(drafts)
    return SampleRunResult(
        status=final_status,
        results=drafts,
    ).model_dump(mode="json")


@celery_app.task(name="worker.tasks.requeue_stale_submissions")
def requeue_stale_submissions() -> dict[str, object]:
    threshold_seconds = (settings.default_time_limit_ms / 1000) + settings.stale_grace_s
    stale_ids = get_evaluation_store().find_stale_running(threshold_seconds)
    for submission_id in stale_ids:
        enqueue_submission(submission_id)
    return {
        "requeued": len(stale_ids),
        "submission_ids": [str(submission_id) for submission_id in stale_ids],
    }


@celery_app.task(name="worker.tasks.worker_identity")
def worker_identity() -> dict[str, str]:
    return {"worker_id": worker_settings.worker_id}
