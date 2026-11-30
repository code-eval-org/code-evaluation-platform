"""Authentication for worker -> Sandbox Manager calls."""

from __future__ import annotations

import hmac

from fastapi import Header, HTTPException, Request


def require_worker(
    request: Request,
    authorization: str | None = Header(default=None),
    x_caller_service: str | None = Header(default=None),
) -> None:
    settings = request.app.state.settings

    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=401,
            detail="missing bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = authorization[len("Bearer ") :]
    if not hmac.compare_digest(token, settings.token):
        raise HTTPException(
            status_code=401,
            detail="invalid bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if x_caller_service != "worker":
        raise HTTPException(status_code=403, detail="caller service is not allowed")
