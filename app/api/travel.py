"""Travel-health catalog endpoint.

Serves the curated destination → vaccines / prophylaxis / advice reference data
(Tier-0, no decryption). The clients pair it with the person's existing
immunizations (coverage) and let the user record a vaccine or add a prophylaxis
medication course via the normal immunization / supplement endpoints.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends

from app.deps import CurrentUser, require_family_access, require_flag
from app.services.travel_catalog import catalog_payload

router = APIRouter(prefix="/families/{family_id}", tags=["travel"])


@router.get("/travel-catalog", dependencies=[Depends(require_flag("travel"))])
async def get_travel_catalog(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
) -> dict:
    """Curated travel-health guidance by destination (vaccines, prophylaxis, advice)."""
    return catalog_payload()
