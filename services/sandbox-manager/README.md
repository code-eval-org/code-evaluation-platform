# Sandbox Manager (Student 3)

FastAPI service that is the **only** component allowed to talk to the Docker daemon and execute submitted code. The API and worker never receive the Docker socket.

## Contract

`POST /runs` follows `docs/api-contracts.md` and `shared/contracts.py`.

Headers:

```text
Authorization: Bearer <SANDBOX_MANAGER_TOKEN>
X-Caller-Service: worker
```

Request: `run_id`, `image`, `code`, `stdin`, `limits`.
Response: exactly `stdout`, `stderr`, `exit_code`, `duration_ms`, `timed_out`, `oom_killed`.

Status codes:

- `400` invalid request (bad image, oversized input, disallowed limits) and rejected Docker request.
- `401`/`403` missing/invalid bearer token or caller other than `worker`.
- `422` schema validation failure from Pydantic.
- `503` retryable Docker outage; the worker's `SandboxClient` turns this into `SandboxUnavailable`.

`GET /health/live` and `GET /health/ready` are provided for container and Kubernetes probes.

## Execution controls

One ephemeral container is created per test case and removed in a `finally` block:

- fixed image allowlist from `SANDBOX_ALLOWED_IMAGES` (default `code-eval-python:3.12-slim`);
- `user=65534:65534`, `cap_drop=ALL`, `security_opt=no-new-privileges:true`;
- `network_mode=none`, `read_only=True`, writable `tmpfs=/tmp` only;
- `nano_cpus`, `mem_limit`, `memswap_limit`, `pids_limit`;
- ulimits for `NOFILE`, `FSIZE`, `CPU`;
- hard wall-clock timeout, `kill`, then container removal.

The container starts with a read-only rootfs, then code and stdin are staged into the writable `/tmp` tmpfs with an in-container `exec` handshake. The submission runs as the container's main process, and its stdout/stderr are read from container logs so the response fields match the contract exactly.

## Run locally

```bash
pip install -r services/sandbox-manager/requirements.txt
export SANDBOX_MANAGER_TOKEN=replace-with-shared-secret
PYTHONPATH=.:services/sandbox-manager \
  uvicorn sandbox_manager.main:app --host 0.0.0.0 --port 8000
```

The Docker SDK is imported lazily, so importing the app does not require a running daemon. Tests use an injected fake Docker client.

## Tests

From the platform repository root:

```bash
pytest services/sandbox-manager/tests
python -m compileall -q services/sandbox-manager
```

`tests/test_contract.py` drives the real Student 1 `SandboxClient` against this service through an ASGI transport. `tests/test_runner.py` asserts the isolation controls and container cleanup with a fake Docker client.

## Handoff notes

- Student 4: CI should also run `pytest services/sandbox-manager/tests`. The repo-level `pytest.ini` currently limits discovery to `tests/`, which is owned by Student 1.
- Student 5/Kubernetes: mount the Docker socket only into the sandbox-manager pod and set its supplementary group to the host `docker` GID.
