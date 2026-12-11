from datetime import datetime, timezone
from uuid import UUID, uuid4

from celery.exceptions import TimeoutError as CeleryTimeoutError
from fastapi import APIRouter, Depends, HTTPException, status

from services.api.app.dependencies import get_submission_store
from services.api.app.mappers import to_problem_response, to_submission_response
from shared.celery import celery_app, enqueue_sample_run, enqueue_submission
from shared.config import settings
from shared.contracts import (
    HealthResponse,
    ProblemResponse,
    SampleRunCreate,
    SampleRunResponse,
    SampleRunResult,
    SubmissionCreate,
    SubmissionResponse,
    TestResultResponse,
)
from shared.store_contracts import SubmissionStore

router = APIRouter(prefix="/api/v1")
health_router = APIRouter()


@router.post(
    "/submissions",
    response_model=SubmissionResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def submit_submission(
    payload: SubmissionCreate,
    store: SubmissionStore = Depends(get_submission_store),
) -> SubmissionResponse:
    try:
        detail = store.create(
            problem_id=payload.problem_id,
            code=payload.code,
            submission_id=payload.submission_id,
        )
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Problem not found",
        ) from exc
    try:
        enqueue_submission(detail.submission.id)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Queue unavailable; retry with the same submission_id",
        ) from exc
    return to_submission_response(detail)


@router.post("/sample-runs", response_model=SampleRunResponse)
def run_samples(
    payload: SampleRunCreate,
    store: SubmissionStore = Depends(get_submission_store),
) -> SampleRunResponse:
    if not any(problem.id == payload.problem_id for problem in store.list_problems()):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Problem not found")

    run_id = uuid4()
    created_at = datetime.now(timezone.utc)
    try:
        task = enqueue_sample_run(run_id, payload.problem_id, payload.code)
        raw_result = task.get(timeout=settings.sample_run_timeout_s)
    except CeleryTimeoutError as exc:
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="Sample run timed out; try again.",
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Sample runner unavailable; try again.",
        ) from exc

    try:
        result = SampleRunResult.model_validate(raw_result)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Sample runner returned an invalid result.",
        ) from exc

    return SampleRunResponse(
        id=run_id,
        problem_id=payload.problem_id,
        status=result.status,
        created_at=created_at,
        finished_at=datetime.now(timezone.utc),
        message=result.message,
        results=[
            TestResultResponse(
                id=uuid4(),
                test_case_id=item.test_case_id,
                status=item.status,
                actual_stdout=item.actual_stdout,
                stderr=item.stderr,
                exit_code=item.exit_code,
                duration_ms=item.duration_ms,
            )
            for item in result.results
        ],
    )


@router.get("/submissions/{submission_id}", response_model=SubmissionResponse)
def read_submission(
    submission_id: UUID,
    store: SubmissionStore = Depends(get_submission_store),
) -> SubmissionResponse:
    detail = store.get(submission_id)
    if detail is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    return to_submission_response(detail)


@router.get("/problems", response_model=list[ProblemResponse])
def read_problems(
    store: SubmissionStore = Depends(get_submission_store),
) -> list[ProblemResponse]:
    return [to_problem_response(problem) for problem in store.list_problems()]


@health_router.get("/health/live", response_model=HealthResponse)
def live() -> HealthResponse:
    return HealthResponse(status="ok")


@health_router.get("/health/ready", response_model=HealthResponse)
def ready(store: SubmissionStore = Depends(get_submission_store)) -> HealthResponse:
    try:
        store.ping()
        celery_app.backend.client.ping()
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Dependency check failed",
        ) from exc
    return HealthResponse(status="ready")
