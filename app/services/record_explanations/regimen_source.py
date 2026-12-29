"""One medication/supplement regimen; no doses, reminders or unrelated history."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.supplement import Supplement, SupplementSpan
from app.schemas import SupplementSpanOut
from app.schemas.record_explanations import SourceKind, SourceRef, SourceSnapshot
from app.security.boundary import open_family_cipher
from app.security.envelope import FamilyCipher
from app.security.principal import Principal
from app.services.dose_schedule import derived_frequency, effective_schedule
from app.services.supplement import decrypt_payload, regimen_fields


def regimen_snapshot(
    supp: Supplement, spans: list[SupplementSpan], cipher: FamilyCipher
) -> SourceSnapshot:
    """Canonical builder; the caller authorises this regimen and scopes its spans."""
    from app.services.record_explanations.sources import structured_snapshot

    payload = decrypt_payload(cipher, supp)
    # The schedule is the dose source of truth; `frequency` is shown as the API lists it,
    # derived from that same schedule, so the evidence never pairs a stale legacy string with it.
    schedule = effective_schedule(supp)
    canonical = dict(
        id=str(supp.id),
        member_id=str(supp.member_id),
        kind=supp.kind,
        active=supp.active,
        frequency=derived_frequency(schedule),
        schedule=schedule.model_dump(mode="json"),
        is_course=supp.is_course,
        started_on=supp.started_on.isoformat() if supp.started_on else None,
        ended_on=supp.ended_on.isoformat() if supp.ended_on else None,
        spans=[
            SupplementSpanOut(started_on=s.started_on, ended_on=s.ended_on).model_dump(mode="json")
            for s in spans
        ],
        **regimen_fields(supp, payload),
    )
    return structured_snapshot(
        source=SourceRef(kind=SourceKind.supplement, id=supp.id),
        family_id=supp.family_id,
        member_id=supp.member_id,
        title=canonical["name"],
        occurred_on=supp.started_on,
        canonical=canonical,
        # Supply is not evidence (nothing above carries it), so its settings must not mark the
        # explanation stale: every supply-settings write rewrites the payload's `supply` key.
        revision_metadata={
            "payload": {k: v for k, v in payload.items() if k != "supply"},
            "span_ids": [str(s.id) for s in spans],
        },
    )


async def load_regimen_source(
    session: AsyncSession,
    family_id: UUID,
    ref: SourceRef,
    principal: Principal,
    *,
    user_id: UUID,
    expected_member_id: UUID | None = None,
) -> SourceSnapshot:
    from app.services.record_explanations.sources import authorize_source

    supp = await session.scalar(
        select(Supplement)
        .execution_options(populate_existing=True)
        .where(Supplement.id == ref.id, Supplement.family_id == family_id)
    )
    supp = await authorize_source(
        session,
        family_id,
        supp,
        user_id=user_id,
        flag="medications" if supp and supp.kind == "medication" else "supplements",
        expected_member_id=expected_member_id,
    )
    spans = list(
        (
            await session.scalars(
                select(SupplementSpan)
                .execution_options(populate_existing=True)
                .where(
                    SupplementSpan.supplement_id == supp.id,
                    SupplementSpan.family_id == family_id,
                    SupplementSpan.member_id == supp.member_id,
                )
                .order_by(SupplementSpan.started_on, SupplementSpan.created_at, SupplementSpan.id)
            )
        ).all()
    )
    async with open_family_cipher(
        session, family_id, principal, reason="explain regimen source", for_write=False
    ) as cipher:
        return regimen_snapshot(supp, spans, cipher)
