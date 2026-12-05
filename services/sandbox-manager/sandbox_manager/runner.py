"""Docker-backed execution of one submission against one test case.

The Docker SDK is imported lazily so the HTTP contract and the tests can run
without a Docker daemon. A client can be injected for testing.
"""

from __future__ import annotations

import base64
import math
import time
from typing import Any

from shared.contracts import SandboxRunRequest, SandboxRunResponse

from .config import SandboxSettings

_RUN_COMMAND = [
    "/bin/sh",
    "-c",
    (
        "while [ ! -f /tmp/.ready ]; do sleep 0.01; done; "
        "exec python /tmp/submission.py < /tmp/stdin.txt"
    ),
]

_STAGE_INPUTS_COMMAND = [
    "/bin/sh",
    "-c",
    (
        'printf %s "$CODE_EVAL_CODE_B64" | base64 -d > /tmp/submission.py; '
        'printf %s "$CODE_EVAL_STDIN_B64" | base64 -d > /tmp/stdin.txt; '
        "touch /tmp/.ready"
    ),
]


class DockerUnavailable(RuntimeError):
    """Retryable sandbox outage; the endpoint maps this to 5xx."""


class DockerRejected(RuntimeError):
    """Invalid run request; the endpoint maps this to 4xx."""


class DockerRunner:
    def __init__(self, settings: SandboxSettings, client: Any | None = None) -> None:
        self._settings = settings
        self._client = client

    @property
    def client(self) -> Any:
        if self._client is None:
            try:
                import docker
            except ImportError as exc:  # pragma: no cover - deployment concern
                raise DockerUnavailable("docker sdk is not installed") from exc
            try:
                if self._settings.docker_base_url:
                    self._client = docker.DockerClient(
                        base_url=self._settings.docker_base_url
                    )
                else:
                    self._client = docker.from_env()
            except Exception as exc:  # pragma: no cover - deployment concern
                raise DockerUnavailable("docker daemon is unreachable") from exc
        return self._client

    def ping(self) -> bool:
        try:
            return bool(self.client.ping())
        except DockerUnavailable:
            raise
        except Exception as exc:
            raise DockerUnavailable("docker daemon is unreachable") from exc

    def run(self, request: SandboxRunRequest) -> SandboxRunResponse:
        if request.image not in self._settings.allowed_images:
            raise DockerRejected("image is not in the runner allowlist")

        started = time.perf_counter()
        container: Any | None = None
        try:
            container = self.client.containers.create(
                request.image,
                _RUN_COMMAND,
                **self._container_kwargs(request),
            )
            container.start()
            self._stage_inputs(container, request)
            wait_result, timed_out = self._wait(
                container, request.limits.wall_timeout_ms / 1000.0
            )
            stdout = self._read_log(container, stdout=True, stderr=False)
            stderr = self._read_log(container, stdout=False, stderr=True)
            container.reload()
            oom_killed = self._oom_killed(container)
            exit_code = self._exit_code(container, wait_result)
        except (DockerRejected, DockerUnavailable):
            raise
        except Exception as exc:
            raise DockerUnavailable(f"sandbox run failed: {type(exc).__name__}") from exc
        finally:
            if container is not None:
                try:
                    container.remove(force=True)
                except Exception:  # cleanup must never hide the run result
                    pass

        duration_ms = max(0, int((time.perf_counter() - started) * 1000))
        return SandboxRunResponse(
            stdout=stdout,
            stderr=stderr,
            exit_code=exit_code,
            duration_ms=duration_ms,
            timed_out=timed_out,
            oom_killed=oom_killed,
        )

    def _container_kwargs(self, request: SandboxRunRequest) -> dict[str, Any]:
        limits = request.limits
        fsize_blocks = max(1, self._settings.max_output_bytes // 512)
        cpu_seconds = max(1, math.ceil(limits.time_limit_ms / 1000))
        return {
            "user": self._settings.container_user,
            "detach": True,
            "tty": False,
            "stdin_open": False,
            "auto_remove": False,
            "network_mode": "none",
            "read_only": True,
            "tmpfs": {
                "/tmp": (
                    f"rw,nosuid,size={self._settings.tmpfs_size_mb}m,"
                    f"uid=65534,gid=65534"
                )
            },
            "cap_drop": ["ALL"],
            "security_opt": ["no-new-privileges:true"],
            "nano_cpus": limits.cpu_nanos,
            "mem_limit": f"{limits.memory_limit_mb}m",
            "memswap_limit": f"{limits.memory_limit_mb}m",
            "pids_limit": limits.pids_limit,
            "ulimits": [
                {"name": "nofile", "soft": 256, "hard": 256},
                {"name": "fsize", "soft": fsize_blocks, "hard": fsize_blocks},
                {"name": "cpu", "soft": cpu_seconds, "hard": cpu_seconds},
            ],
            "working_dir": "/tmp",
            "environment": {
                "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONUNBUFFERED": "1",
                "PYTHONHASHSEED": "0",
            },
            "labels": {"code-eval.run-id": request.run_id[:128]},
            "log_config": {
                "Type": "json-file",
                "Config": {
                    "max-size": str(self._settings.max_output_bytes + 4096),
                    "max-file": "1",
                },
            },
        }

    @staticmethod
    def _stage_inputs(container: Any, request: SandboxRunRequest) -> None:
        result = container.exec_run(
            _STAGE_INPUTS_COMMAND,
            environment={
                "CODE_EVAL_CODE_B64": base64.b64encode(
                    request.code.encode("utf-8")
                ).decode("ascii"),
                "CODE_EVAL_STDIN_B64": base64.b64encode(
                    request.stdin.encode("utf-8")
                ).decode("ascii"),
            },
        )
        if getattr(result, "exit_code", 0) != 0:
            raise DockerUnavailable("failed to stage sandbox inputs")

    @staticmethod
    def _wait(container: Any, timeout_s: float) -> tuple[dict[str, Any], bool]:
        try:
            result = container.wait(timeout=timeout_s)
            return (result if isinstance(result, dict) else {}), False
        except Exception as exc:
            if not DockerRunner._is_timeout(exc):
                raise
            try:
                container.kill()
            except Exception:
                pass
            result = container.wait(timeout=5)
            return (result if isinstance(result, dict) else {}), True

    @staticmethod
    def _is_timeout(exc: BaseException) -> bool:
        current: BaseException | None = exc
        while current is not None:
            if isinstance(current, TimeoutError):
                return True
            if "timeout" in type(current).__name__.lower():
                return True
            current = current.__cause__ or current.__context__
        return False

    def _read_log(self, container: Any, stdout: bool, stderr: bool) -> str:
        try:
            payload = container.logs(stdout=stdout, stderr=stderr)
            return payload[: self._settings.max_output_bytes].decode(
                "utf-8", errors="replace"
            )
        except Exception:
            return ""

    @staticmethod
    def _oom_killed(container: Any) -> bool:
        state = (getattr(container, "attrs", None) or {}).get("State", {}) or {}
        return bool(state.get("OOMKilled", False))

    @staticmethod
    def _exit_code(container: Any, wait_result: dict[str, Any]) -> int | None:
        state = (getattr(container, "attrs", None) or {}).get("State", {}) or {}
        code = state.get("ExitCode", wait_result.get("StatusCode"))
        return int(code) if code is not None else None
