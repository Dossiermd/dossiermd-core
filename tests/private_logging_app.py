"""Uvicorn factory for the private-diagnostics subprocess test; never imported by app/."""

from __future__ import annotations

import os

from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse

from app.main import create_app


class RequestBearingError(RuntimeError):
    """Fictional failure whose text and attributes carry the request's secrets."""

    def __init__(self, request: Request, secret: str) -> None:
        super().__init__(f"{request.url} {secret}")
        self.request = request
        self.headers = request.headers


def create() -> FastAPI:
    app = create_app()
    secret = os.environ["DM_PRIVATE_LOG_SENTINEL"]

    @app.post("/__privacy/request/{token}")
    async def request_bearing(token: str, request: Request):
        raise RequestBearingError(request, secret)

    @app.post("/__privacy/group/{token}")
    async def grouped(token: str):
        raise ExceptionGroup(
            secret, [ValueError(secret), ExceptionGroup(secret, [KeyError(secret)])]
        )

    @app.get("/__privacy/stream/{token}")
    async def stream(token: str):
        async def body():
            yield b"first"
            raise ValueError(secret)

        return StreamingResponse(body(), media_type="text/plain")

    return app
