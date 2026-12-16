"""Public (pre-auth) instance info.

This endpoint is reachable with no credentials, which makes it a public recon
surface: the response must NEVER grow config, version, or deployment details.
It exists solely so the login screens know whether to show "Try the demo"
 — resist every future temptation to hang instance metadata
off it.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.extensions import demo_user_resolver
from app.schemas import ClientMinimumVersions, ClientPolicyOut, InstanceInfoOut
from app.services.client_signal import POLICY_PATH, minimum_versions

router = APIRouter(tags=["instance"])


@router.get("/instance-info", response_model=InstanceInfoOut)
async def instance_info(
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> InstanceInfoOut:
    """Whether the demo entry should show: true only when demo mode is enabled AND
    the demo dataset is seeded (the same check ``/auth/demo-session`` gates on)."""
    # The demo is an extension's: with none loaded there is no resolver and this is false.
    response.headers["cache-control"] = "no-store"
    resolve = demo_user_resolver()
    return InstanceInfoOut(demo_enabled=resolve is not None and await resolve(session) is not None)


@router.get(POLICY_PATH, response_model=ClientPolicyOut)
async def client_policy(response: Response) -> ClientPolicyOut:
    """The minimum supported client versions (ADR-0062). A client reads it at start and shows
    "Update required" when it is below its floor. Reads settings only: no session, no store.
    Never refused by the floor itself."""
    response.headers["cache-control"] = "no-store"
    return ClientPolicyOut(minimum_versions=ClientMinimumVersions(**minimum_versions()))
