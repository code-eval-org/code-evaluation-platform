"""Request validation that must happen before any Docker API call."""

from __future__ import annotations

from shared.contracts import SandboxRunRequest

from .config import SandboxSettings


class RequestRejected(ValueError):
    """The caller sent a request that must never reach the Docker daemon."""


def validate_run_request(request: SandboxRunRequest, settings: SandboxSettings) -> None:
    if not request.run_id.strip() or len(request.run_id) > 256:
        raise RequestRejected("run_id must be a non-empty string of at most 256 chars")

    if request.image not in settings.allowed_images:
        raise RequestRejected("image is not in the runner allowlist")

    code_size = len(request.code.encode("utf-8"))
    if code_size == 0 or code_size > settings.max_code_bytes:
        raise RequestRejected("code size is outside the allowed range")

    stdin_size = len(request.stdin.encode("utf-8"))
    if stdin_size > settings.max_stdin_bytes:
        raise RequestRejected("stdin exceeds the maximum allowed size")

    limits = request.limits
    if limits.wall_timeout_ms > settings.max_wall_timeout_ms:
        raise RequestRejected("wall_timeout_ms exceeds the sandbox maximum")
    if limits.memory_limit_mb > settings.max_memory_limit_mb:
        raise RequestRejected("memory_limit_mb exceeds the sandbox maximum")
    if limits.cpu_nanos > settings.max_cpu_nanos:
        raise RequestRejected("cpu_nanos exceeds the sandbox maximum")
