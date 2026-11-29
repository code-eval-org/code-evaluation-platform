"""Docker isolation controls verified with an injected fake Docker client."""

from __future__ import annotations

import io
import tarfile
from types import SimpleNamespace
from typing import Any

from sandbox_manager.config import SandboxSettings
from sandbox_manager.runner import DockerRejected, DockerRunner
from shared.contracts import SandboxLimits, SandboxRunRequest


class ReadTimeout(Exception):
    """Stand-in for requests.exceptions.ReadTimeout."""


def _archive(name: str, data: bytes) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        info = tarfile.TarInfo(name)
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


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
        self.input_path: str | None = None
        self.input_data: bytes | None = None
        self.started = False
        self.killed = False
        self.removed = False

    @property
    def containers(self) -> "FakeContainer":  # pragma: no cover - symmetry helper
        return self

    def put_archive(self, path: str, data: bytes) -> None:
        self.input_path = path
        self.input_data = data

    def start(self) -> None:
        self.started = True

    def wait(self, timeout: float | None = None) -> dict[str, int]:
        if self.timeout and not self.killed:
            raise ReadTimeout("wall clock exceeded")
        return {"StatusCode": self.exit_code}

    def kill(self) -> None:
        self.killed = True

    def reload(self) -> None:
        self.attrs = {"State": {"ExitCode": self.exit_code, "OOMKilled": self.oom}}

    def get_archive(self, path: str) -> tuple[list[bytes], dict[str, Any]]:
        data = self.stdout if path.endswith("stdout.txt") else self.stderr
        return ([_archive(path.rsplit("/", 1)[-1], data)], {})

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
    result = runner.run(_request())
    assert result.timed_out is True
    assert container.killed is True
    assert container.removed is True


def test_runner_reports_oom_kill() -> None:
    runner, _ = _runner(FakeContainer(exit_code=137, oom=True))
    result = runner.run(_request())
    assert result.oom_killed is True
    assert result.exit_code == 137


def test_input_archive_contains_code_and_stdin() -> None:
    runner, container = _runner(FakeContainer())
    runner.run(_request())
    assert container.input_path == "/tmp"
    assert container.input_data is not None
    with tarfile.open(fileobj=io.BytesIO(container.input_data), mode="r") as archive:
        names = archive.getnames()
        assert "submission.py" in names
        assert "stdin.txt" in names
        assert archive.extractfile("submission.py").read() == b"print(2)"
        assert archive.extractfile("stdin.txt").read() == b"3\n"
