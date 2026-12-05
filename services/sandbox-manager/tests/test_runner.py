"""Docker isolation controls verified with an injected fake Docker client."""

from __future__ import annotations

import base64
from types import SimpleNamespace
from typing import Any

from sandbox_manager.config import SandboxSettings
from sandbox_manager.runner import DockerRejected, DockerRunner
from shared.contracts import SandboxLimits, SandboxRunRequest


class ReadTimeout(Exception):
    """Stand-in for requests.exceptions.ReadTimeout."""


class FakeContainer:
    def __init__(
        self,
        stdout: bytes = b"4\n",
        stderr: bytes = b"",
        exit_code: int = 0,
        oom: bool = False,
        timeout: bool = False,
    ) -> None:
        self.stdout = stdout
        self.stderr = stderr
        self.exit_code = exit_code
        self.oom = oom
        self.timeout = timeout
        self.attrs = {
            "State": {"ExitCode": exit_code, "OOMKilled": oom}
        }
        self.kwargs: dict[str, Any] = {}
        self.command: list[str] | None = None
        self.image: str | None = None
        self.exec_command: list[str] | None = None
        self.exec_environment: dict[str, str] | None = None
        self.started = False
        self.executed_after_start = False
        self.killed = False
        self.removed = False

    @property
    def containers(self) -> "FakeContainer":  # pragma: no cover - symmetry helper
        return self

    def exec_run(
        self,
        command: list[str],
        environment: dict[str, str] | None = None,
    ) -> SimpleNamespace:
        self.exec_command = command
        self.exec_environment = environment
        self.executed_after_start = self.started
        return SimpleNamespace(exit_code=0, output=b"")

    def start(self) -> None:
        self.started = True

    def wait(self, timeout: float | None = None) -> dict[str, int]:
        if self.timeout and not self.killed:
            raise ReadTimeout("wall clock exceeded")
        return {"StatusCode": self.exit_code}

    def logs(self, stdout: bool = True, stderr: bool = True) -> bytes:
        payload = b""
        if stdout:
            payload += self.stdout
        if stderr:
            payload += self.stderr
        return payload

    def kill(self) -> None:
        self.killed = True

    def reload(self) -> None:
        self.attrs = {"State": {"ExitCode": self.exit_code, "OOMKilled": self.oom}}

    def remove(self, force: bool = False) -> None:
        self.removed = True


class FakeClient:
    def __init__(self, container: FakeContainer) -> None:
        self.container = container
        self.containers = SimpleNamespace(create=self._create)

    def _create(self, image: str, command: list[str], **kwargs: Any) -> FakeContainer:
        self.container.image = image
        self.container.command = command
        self.container.kwargs = kwargs
        return self.container

    def ping(self) -> bool:
        return True


SETTINGS = SandboxSettings()


def _request() -> SandboxRunRequest:
    return SandboxRunRequest(
        run_id="sub-1:case-1",
        image="code-eval-python:3.12-slim",
        code="print(2)",
        stdin="3\n",
        limits=SandboxLimits(
            time_limit_ms=1000,
            memory_limit_mb=128,
            wall_timeout_ms=2000,
            pids_limit=32,
            cpu_nanos=250_000_000,
        ),
    )


def _runner(container: FakeContainer) -> tuple[DockerRunner, FakeContainer]:
    client = FakeClient(container)
    return DockerRunner(SETTINGS, client=client), container


def test_run_captures_output_and_applies_isolation_controls() -> None:
    runner, container = _runner(FakeContainer())
    result = runner.run(_request())

    assert result.stdout == "4\n"
    assert result.stderr == ""
    assert result.exit_code == 0
    assert result.timed_out is False
    assert result.oom_killed is False
    assert result.duration_ms >= 0

    kwargs = container.kwargs
    assert kwargs["user"] == "65534:65534"
    assert kwargs["cap_drop"] == ["ALL"]
    assert kwargs["security_opt"] == ["no-new-privileges:true"]
    assert kwargs["network_mode"] == "none"
    assert kwargs["read_only"] is True
    assert "/tmp" in kwargs["tmpfs"]
    assert kwargs["nano_cpus"] == 250_000_000
    assert kwargs["mem_limit"] == "128m"
    assert kwargs["memswap_limit"] == "128m"
    assert kwargs["pids_limit"] == 32
    assert {ulimit["name"] for ulimit in kwargs["ulimits"]} == {
        "nofile",
        "fsize",
        "cpu",
    }
    assert container.image == "code-eval-python:3.12-slim"
    assert container.started is True
    assert container.executed_after_start is True
    assert container.removed is True


def test_runner_refuses_images_outside_the_allowlist() -> None:
    runner, container = _runner(FakeContainer())
    request = _request()
    request.image = "python:latest"
    try:
        runner.run(request)
    except DockerRejected:
        pass
    else:
        raise AssertionError("expected DockerRejected")
    assert container.image is None


def test_runner_kills_container_on_wall_clock_timeout() -> None:
    runner, container = _runner(FakeContainer(timeout=True))
    request = _request()
    request.limits.time_limit_ms = 10
    request.limits.wall_timeout_ms = 10
    result = runner.run(request)
    assert result.timed_out is True
    assert container.killed is True
    assert container.removed is True


def test_runner_reports_oom_kill() -> None:
    runner, _ = _runner(FakeContainer(exit_code=137, oom=True))
    result = runner.run(_request())
    assert result.oom_killed is True
    assert result.exit_code == 137


def test_stage_inputs_encodes_code_and_stdin() -> None:
    runner, container = _runner(FakeContainer())
    runner.run(_request())
    assert container.exec_environment is not None
    assert base64.b64decode(
        container.exec_environment["CODE_EVAL_CODE_B64"]
    ) == b"print(2)"
    assert base64.b64decode(
        container.exec_environment["CODE_EVAL_STDIN_B64"]
    ) == b"3\n"
