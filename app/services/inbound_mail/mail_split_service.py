"""Keyless isolated HTTP service for MIME splitting and ICS proposal extraction.

Runs on the restricted parser host (zero DB credentials, zero KMS/KHS tokens, zero
outbound egress) so ``api`` and ``worker`` never parse untrusted RFC822/ICS bytes locally
when it is configured.
"""

from __future__ import annotations

import asyncio
import base64
import hmac
import json

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

from app.services.inbound_mail.constants import ICS_MAX_BYTES, SCAN_MAX_FILE_BYTES
from app.services.inbound_mail.split_sandbox import (
    _ICS_OUTPUT_LIMIT,
    _STDOUT_OVERHEAD_BYTES,
    _run_child,
)


class MailSplitRequest(BaseModel):
    kind: str = Field(pattern=r"^(mime|ics)$")
    payload_b64: str
    include_data: bool = True
    ics_meta: dict[str, object] | None = None
    timeout_seconds: float = Field(default=60.0, ge=1.0, le=120.0)


def create_mail_split_app(service_token: str) -> FastAPI:
    if len(service_token.encode("utf-8")) < 32:
        raise ValueError("Mail-split service token must be at least 32 bytes")

    split_app = FastAPI(
        title="dossiermd-mail-split", docs_url=None, redoc_url=None, openapi_url=None
    )

    async def _require_auth(request: Request) -> None:
        supplied = request.headers.get("authorization", "")
        expected = f"Bearer {service_token}"
        if not hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8")):
            raise HTTPException(status_code=401, detail="unauthorized")

    @split_app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @split_app.post("/mail-split", dependencies=[Depends(_require_auth)])
    async def mail_split(req: MailSplitRequest) -> dict[str, object]:
        try:
            raw = base64.b64decode(req.payload_b64, validate=True)
        except Exception as exc:
            raise HTTPException(status_code=400, detail="invalid base64 payload") from exc

        if req.kind == "ics":
            if len(raw) > ICS_MAX_BYTES or not isinstance(req.ics_meta, dict):
                raise HTTPException(status_code=413, detail="ics payload limit exceeded")
            header = json.dumps({"ics": req.ics_meta}).encode("utf-8") + b"\n"
            out_limit = _ICS_OUTPUT_LIMIT
        else:
            if len(raw) > SCAN_MAX_FILE_BYTES:
                raise HTTPException(status_code=413, detail="mime payload limit exceeded")
            header = json.dumps({"include_data": req.include_data}).encode("utf-8") + b"\n"
            out_limit = 8 * len(raw) + _STDOUT_OVERHEAD_BYTES

        proc = await asyncio.to_thread(
            _run_child,
            header + raw,
            timeout=req.timeout_seconds,
            output_limit=out_limit,
        )
        if proc.returncode != 0:
            raise HTTPException(status_code=422, detail=f"exit {proc.returncode}")
        try:
            parsed = json.loads(proc.stdout or b"{}")
        except (ValueError, RecursionError) as exc:
            raise HTTPException(status_code=422, detail="unparseable worker output") from exc
        if not isinstance(parsed, dict) or parsed.get("ok") is not True:
            raise HTTPException(status_code=422, detail="declined")
        return parsed

    return split_app
