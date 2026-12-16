"""Data-plane core: token identity + the family roster."""

from __future__ import annotations

import contextlib
import datetime
import uuid

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import ApiCaller, require_scope
from app.models.erasure import ErasureRequest
from app.models.family import FamilyMember
from app.security.envelope import PrivateSlotUnavailableError
from app.security.field_aad import field_aad
from app.security.grant_context import is_blind_ingest_request
from app.security.tno_metadata import open_tno_grant_cipher

router = APIRouter(tags=["v1-core"])


class WhoAmIOut(BaseModel):
    user_id: uuid.UUID
    email: str
    family_id: uuid.UUID
    scopes: list[str]
    token_id: uuid.UUID
    server_time: datetime.datetime


class PatRosterMemberOut(BaseModel):
    id: uuid.UUID
    display_name: str
    relationship_label: str | None


@router.get("/whoami", response_model=WhoAmIOut)
async def whoami(
    caller: ApiCaller = Depends(require_scope("profile:read")),
) -> WhoAmIOut:
    """Confirm what a token can do: the bound family and granted scopes."""
    return WhoAmIOut(
        user_id=caller.user.id,
        email=caller.user.email,
        family_id=caller.family_id,
        scopes=sorted(caller.scopes),
        token_id=caller.token_id,
        server_time=datetime.datetime.now(tz=datetime.UTC),
    )


@router.get(
    "/members",
    response_model=list[PatRosterMemberOut],
    responses={
        404: {"description": "Feature not available"},
        422: {"description": "Validation Error"},
    },
)
async def list_members(
    caller: ApiCaller = Depends(require_scope("profile:read")),
    session: AsyncSession = Depends(get_session),
) -> list[PatRosterMemberOut]:
    """Names-only roster; broader patient identity requires separate consent."""
    rows = (
        await session.execute(
            select(FamilyMember.id, FamilyMember.display_name, FamilyMember.relationship_label)
            .where(
                FamilyMember.family_id == caller.family_id,
                FamilyMember.erasure_requested_at.is_(None),
                ~select(ErasureRequest.id)
                .where(
                    ErasureRequest.scope == "person",
                    ErasureRequest.target_member_id == FamilyMember.id,
                    ErasureRequest.completed_at.is_(None),
                )
                .exists(),
            )
            .order_by(FamilyMember.created_at, FamilyMember.id)
        )
    ).all()
    decrypted_names: dict[uuid.UUID, str] = {}
    if rows and not is_blind_ingest_request() and any(not r.display_name for r in rows):
        ct_rows = (
            await session.execute(
                select(FamilyMember.id, FamilyMember.display_name_ciphertext).where(
                    FamilyMember.family_id == caller.family_id,
                    FamilyMember.id.in_([r.id for r in rows]),
                    FamilyMember.display_name_ciphertext.is_not(None),
                )
            )
        ).all()
        if ct_rows:
            cipher = await open_tno_grant_cipher(session, caller.family_id)
            try:
                for mid, ct in ct_rows:
                    if ct:
                        with contextlib.suppress(PrivateSlotUnavailableError, KeyError):
                            decrypted_names[mid] = cipher.decrypt_str(
                                ct,
                                context=field_aad("member", mid, "display_name_ciphertext"),
                            )
            finally:
                cipher.close()
    return [
        PatRosterMemberOut(
            id=row.id,
            display_name=decrypted_names.get(row.id, row.display_name),
            relationship_label=row.relationship_label,
        )
        for row in rows
    ]
