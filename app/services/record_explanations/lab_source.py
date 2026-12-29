"""One canonical lab panel and its result rows, with current server-resolved flags."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.lab import LabPanel, LabResult
from app.schemas import LabPanelOut
from app.schemas.record_explanations import SourceKind, SourceRef, SourceSnapshot
from app.security.boundary import open_family_cipher
from app.security.envelope import FamilyCipher
from app.security.principal import Principal
from app.services.lab import decrypt_panel, decrypt_result, result_out

_OPTIONAL_RESULT_KEYS = ("ref_source", "report_flag")


def lab_snapshot(panel: LabPanel, results: list[LabResult], cipher: FamilyCipher) -> SourceSnapshot:
    """Canonical builder; the caller authorises the panel and scopes its children."""
    from app.services.record_explanations.sources import structured_snapshot

    content = decrypt_panel(cipher, panel)
    decoded = [(row, decrypt_result(cipher, row)) for row in results]
    canonical = LabPanelOut(
        id=panel.id,
        member_id=panel.member_id,
        document_id=panel.document_id,
        panel_type=panel.panel_type,
        panel_name=content.panel_name,
        collected_on=panel.collected_on,
        fasting=panel.fasting,
        source=panel.source,
        lab_name=content.lab_name,
        notes=content.notes,
        exclude_from_processing=panel.exclude_from_processing,
        results=[result_out(row, data) for row, data in decoded],
        created_at=panel.created_at,
    ).model_dump(mode="json")
    # A result with no range source and no recorded report flag hashes exactly as it did
    # before those keys existed, so saved explanations of older panels stay current.
    for item in canonical["results"]:
        for key in _OPTIONAL_RESULT_KEYS:
            if item.get(key) is None:
                item.pop(key, None)
    return structured_snapshot(
        source=SourceRef(kind=SourceKind.lab_panel, id=panel.id),
        family_id=panel.family_id,
        member_id=panel.member_id,
        title=content.panel_name,
        occurred_on=panel.collected_on,
        canonical=canonical,
        revision_metadata={
            "results": [
                {"id": str(row.id), "collected_on": row.collected_on.isoformat(), "payload": data}
                for row, data in decoded
            ]
        },
    )


async def load_lab_source(
    session: AsyncSession,
    family_id: UUID,
    ref: SourceRef,
    principal: Principal,
    *,
    user_id: UUID,
    expected_member_id: UUID | None = None,
) -> SourceSnapshot:
    from app.services.record_explanations.sources import authorize_source

    panel = await session.scalar(
        select(LabPanel)
        .execution_options(populate_existing=True)
        .where(LabPanel.id == ref.id, LabPanel.family_id == family_id)
    )
    panel = await authorize_source(
        session,
        family_id,
        panel,
        user_id=user_id,
        flag="labs",
        expected_member_id=expected_member_id,
    )
    results = list(
        (
            await session.scalars(
                select(LabResult)
                .execution_options(populate_existing=True)
                .where(
                    LabResult.panel_id == panel.id,
                    LabResult.family_id == family_id,
                    LabResult.member_id == panel.member_id,
                )
                .order_by(LabResult.id)
            )
        ).all()
    )
    async with open_family_cipher(
        session, family_id, principal, reason="explain lab source", for_write=False
    ) as cipher:
        return lab_snapshot(panel, results, cipher)
