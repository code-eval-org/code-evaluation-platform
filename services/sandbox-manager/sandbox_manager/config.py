"""Runtime configuration for the Sandbox Manager.

All values come from the environment; no secret is stored in the repository.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

DEFAULT_RUNNER_IMAGE = "code-eval-python:3.12-slim"


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def _allowed_images() -> frozenset[str]:
    raw = os.getenv("SANDBOX_ALLOWED_IMAGES")
    if raw is None:
        raw = os.getenv("SANDBOX_IMAGE", DEFAULT_RUNNER_IMAGE)
    images = {item.strip() for item in raw.split(",") if item.strip()}
    return frozenset(images or {DEFAULT_RUNNER_IMAGE})


@dataclass(frozen=True)
class SandboxSettings:
    token: str = field(
        default_factory=lambda: os.getenv(
            "SANDBOX_MANAGER_TOKEN", "dev-only-sandbox-token"
        )
    )
    allowed_images: frozenset[str] = field(default_factory=_allowed_images)
    docker_base_url: str | None = field(
        default_factory=lambda: os.getenv("DOCKER_HOST") or None
    )
    container_user: str = "65534:65534"
    max_code_bytes: int = field(default_factory=lambda: _int("MAX_CODE_BYTES", 65_536))
    max_stdin_bytes: int = field(
        default_factory=lambda: _int("SANDBOX_MAX_STDIN_BYTES", 65_536)
    )
    max_output_bytes: int = field(
        default_factory=lambda: _int("SANDBOX_MAX_OUTPUT_BYTES", 1_048_576)
    )
    max_wall_timeout_ms: int = field(
        default_factory=lambda: _int("SANDBOX_MAX_WALL_TIMEOUT_MS", 30_000)
    )
    max_memory_limit_mb: int = field(
        default_factory=lambda: _int("SANDBOX_MAX_MEMORY_LIMIT_MB", 1_024)
    )
    max_cpu_nanos: int = field(
        default_factory=lambda: _int("SANDBOX_MAX_CPU_NANOS", 1_000_000_000)
    )
    tmpfs_size_mb: int = field(default_factory=lambda: _int("SANDBOX_TMPFS_SIZE_MB", 64))


settings = SandboxSettings()
