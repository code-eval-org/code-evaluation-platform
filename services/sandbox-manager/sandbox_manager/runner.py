"""Docker-backed execution of one submission against one test case.

The Docker SDK is imported lazily so the HTTP contract and the tests can run
without a Docker daemon. A client can be injected for testing.
"""

from __future__ import annotations

import io
import math
import tarfile
import time
from typing import Any

from shared.contracts import SandboxRunRequest, SandboxRunResponse

from .config import SandboxSettings

_RUN_COMMAND = [
    "/bin/sh",
    "-c",
    "python /tmp/submission.py < /tmp/stdin.txt > /tmp/stdout.txt 2> /tmp/stderr.txt",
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
            kwargs: dict[str, Any] = {}
            if self._settings.docker_base_url:
                kwargs["base_url"] = self._settings.docker_base_url
            try:
                self._client = docker.from_env(**kwargs)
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
            container.put_archive("/tmp", self._input_archive(request))
            container.start()
            wait_result, timed_out = self._wait(
                container, request.limits.wall_timeout_ms / 1000.0
            )
            stdout = self._read_output(container, "/tmp/stdout.txt")
            stderr = self._read_output(container, "/tmp/stderr.txt")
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
        }

    @staticmethod
    def _input_archive(request: SandboxRunRequest) -> bytes:
        files = {
            "submission.py": request.code.encode("utf-8"),
            "stdin.txt": request.stdin.encode("utf-8"),
        }
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as archive:
            for name, payload in files.items():
                info = tarfile.TarInfo(name)
                info.size = len(payload)
                info.mode = 0o444
                info.uid = 65534
                info.gid = 65534
                archive.addfile(info, io.BytesIO(payload))
        return buffer.getvalue()

    @staticmethod
    def _wait(container: Any, timeout_s: float) -> tuple[dict[str, Any], bool]:
        try:
            result = container.wait(timeout=timeout_s)
            return (result if isinstance(result, dict) else {}), False
        except Exception as exc:
            if type(exc).__name__ != "ReadTimeout":
                raise
            try:
                container.kill()
            except Exception:
                pass
            result = container.wait(timeout=5)
            return (result if isinstance(result, dict) else {}), True

    def _read_output(self, container: Any, path: str) -> str:
        try:
            stream, _ = container.get_archive(path)
            payload = b"".join(stream)
            with tarfile.open(fileobj=io.BytesIO(payload), mode="r") as archive:
                member = archive.extractfile(path.rsplit("/", 1)[-1])
                if member is None:
                    return ""
                return member.read(self._settings.max_output_bytes).decode(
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
