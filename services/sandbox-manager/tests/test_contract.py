"""Contract test: the real Student 1 worker client against the Student 3 service."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from sandbox_manager.config import SandboxSettings
from sandbox_manager.main import create_app
from sandbox_manager.runner import DockerUnavailable
from services.worker.worker.sandbox_client import (
    SandboxClient,
    SandboxRejected,
    SandboxUnavailable,
)
from shared.contracts import SandboxLimits, SandboxRunRequest, SandboxRunResponse

TOKEN = "sandbox-token"
SETTINGS = SandboxSettings(token=TOKEN)


class ASGISyncTransport(httpx.BaseTransport):
    """Adapt the ASGI app so the synchronous worker client can call it."""

    def __init__(self, app: Any) -> None:
        self._app = app
        self.last_headers: dict[str, str] = {}

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.last_headers = dict(request.headers)

        async def call() -> httpx.Response:
            transport = httpx.ASGITransport(app=self._app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://sandbox.test"
            ) as client:
                raw = await client.request(
                    request.method,
                    request.url.path,
                    content=request.content,
                    headers=dict(request.headers),
                )
                await raw.aread()
            return httpx.Response(
                status_code=raw.status_code,
                content=raw.content,
                headers=raw.headers,
                request=request,
            )

        return asyncio.run(call())


class FakeRunner:
    def __init__(
        self,
        response: SandboxRunResponse | None = None,
        error: Exception | None = None,
    ) -> None:
        self.response = response or SandboxRunResponse(
            stdout="2\n", stderr="", exit_code=0, duration_ms=11
        )
        self.error = error
        self.last_request: SandboxRunRequest | None = None

    def run(self, request: SandboxRunRequest) -> SandboxRunResponse:
        self.last_request = request
        if self.error is not None:
            raise self.error
        return self.response

    def ping(self) -> bool:
        return True


def _run_request(image: str = "code-eval-python:3.12-slim") -> SandboxRunRequest:
    return SandboxRunRequest(
        run_id="sub-1:case-1",
        image=image,
        code="print(2)",
        stdin="",
        limits=SandboxLimits(
            time_limit_ms=1000,
            memory_limit_mb=128,
            wall_timeout_ms=2000,
        ),
    )


def _client(transport: ASGISyncTransport) -> SandboxClient:
    return SandboxClient(
        base_url="http://sandbox.test", token=TOKEN, transport=transport
    )


def _call(
    app: Any,
    method: str,
    path: str,
    *,
    json: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    async def request() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://sandbox.test"
        ) as client:
            return await client.request(method, path, json=json, headers=headers)

    return asyncio.run(request())


def _auth_headers(caller: str = "worker", token: str = TOKEN) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "X-Caller-Service": caller,
        "Accept": "application/json",
    }


def test_worker_client_receives_exact_sandbox_contract() -> None:
    runner = FakeRunner()
    transport = ASGISyncTransport(create_app(SETTINGS, runner))
    client = _client(transport)

    result = client.run(_run_request())
    client.close()

    assert result.model_dump() == {
        "stdout": "2\n",
        "stderr": "",
        "exit_code": 0,
        "duration_ms": 11,
        "timed_out": False,
        "oom_killed": False,
    }
    assert runner.last_request is not None
    assert runner.last_request.image == "code-eval-python:3.12-slim"
    assert transport.last_headers["authorization"] == f"Bearer {TOKEN}"
    assert transport.last_headers["x-caller-service"] == "worker"


def test_invalid_token_is_rejected_by_service() -> None:
    app = create_app(SETTINGS, FakeRunner())
    client = SandboxClient(
        base_url="http://sandbox.test",
        token="wrong-token",
        transport=ASGISyncTransport(app),
    )
    try:
        client.run(_run_request())
    except SandboxRejected:
        pass
    else:
        raise AssertionError("expected SandboxRejected")
    finally:
        client.close()


def test_only_worker_caller_is_allowed() -> None:
    app = create_app(SETTINGS, FakeRunner())
    response = _call(
        app,
        "POST",
        "/runs",
        json=_run_request().model_dump(mode="json"),
        headers=_auth_headers(caller="api"),
    )
    assert response.status_code == 403


def test_image_outside_allowlist_is_a_client_error() -> None:
    app = create_app(SETTINGS, FakeRunner())
    response = _call(
        app,
        "POST",
        "/runs",
        json=_run_request("python:latest").model_dump(mode="json"),
        headers=_auth_headers(),
    )
    assert response.status_code == 400
    assert "allowlist" in response.json()["detail"]


def test_sandbox_outage_is_retryable_by_worker() -> None:
    app = create_app(SETTINGS, FakeRunner(error=DockerUnavailable("docker is down")))
    client = _client(ASGISyncTransport(app))
    try:
        client.run(_run_request())
    except SandboxUnavailable:
        pass
    else:
        raise AssertionError("expected SandboxUnavailable")
    finally:
        client.close()


def test_invalid_limits_are_rejected_by_schema() -> None:
    app = create_app(SETTINGS, FakeRunner())
    payload = _run_request().model_dump(mode="json")
    payload["limits"]["wall_timeout_ms"] = 10
    response = _call(app, "POST", "/runs", json=payload, headers=_auth_headers())
    assert response.status_code == 422


def test_health_endpoints() -> None:
    app = create_app(SETTINGS, FakeRunner())
    assert _call(app, "GET", "/health/live").json() == {"status": "ok"}
    assert _call(app, "GET", "/health/ready").json() == {"status": "ok"}
