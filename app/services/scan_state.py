"""Which scan status a newly stored file starts in."""

from __future__ import annotations

from app.config import Settings
from app.models.document import ScanStatus


def initial_scan_status(settings: Settings) -> ScanStatus:
    return (
        ScanStatus.not_scanned
        if settings.deployment_kind == "self_hosted" and not settings.clamav_host.strip()
        else ScanStatus.pending
    )
