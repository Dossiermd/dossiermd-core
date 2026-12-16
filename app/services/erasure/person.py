"""Person erasure completion, using the shared mapper sweep."""

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.erasure import ErasureRequest
from app.services.erasure.sweep import sweep_person


async def execute_person(session: AsyncSession, req: ErasureRequest) -> dict[str, int]:
    assert req.target_family_id is not None  # noqa: S101 — internal request invariant
    assert req.target_member_id is not None  # noqa: S101 — internal request invariant
    counts = await sweep_person(
        session,
        req.target_family_id,
        req.target_member_id,
        stays=req.options["stays"],
        request_id=req.id,
    )
    # Finish person writes before completion locks the child request; cuts use this order too.
    await session.flush()
    return counts
