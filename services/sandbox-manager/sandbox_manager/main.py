"""FastAPI application exposing the worker -> Sandbox Manager contract."""

from __future__ import annotations

from fastapi import Depends, FastAPI, HTTPException, Request
from shared.contracts import SandboxRunRequest, SandboxRunResponse

from .auth import require_worker
from .config import SandboxSettings, settings as default_settings
from .runner import DockerRejected, DockerRunner, DockerUnavailable
from .validation import RequestRejected, validate_run_request


def create_app(
    settings: SandboxSettings | None = None,
    runner: DockerRunner | None = None,
) -> FastAPI:
    settings = settings or default_settings
    app = FastAPI(title="Code Evaluation Sandbox Manager", version="1.0.0")
    app.state.settings = settings
    app.state.runner = runner if runner is not None else DockerRunner(settings)

    @app.get("/health/live")
    def health_live() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health/ready")
    def health_ready(request: Request) -> dict[str, str]:
        try:
            request.app.state.runner.ping()
        except DockerUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return {"status": "ok"}

    @app.post("/runs", response_model=SandboxRunResponse)
    def run(
        body: SandboxRunRequest,
        request: Request,
        _worker: None = Depends(require_worker),
    ) -> SandboxRunResponse:
        try:
            validate_run_request(body, request.app.state.settings)
        except RequestRejected as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        try:
            return request.app.state.runner.run(body)
        except DockerRejected as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except DockerUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    return app


app = create_app()
