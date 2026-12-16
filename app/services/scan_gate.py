"""The one egress predicate for stored files. Authenticated callers learn
the state (409 while a scan is pending, 410 once blocked); public callers get their route's
ordinary 404 — never the scan state. Call these AFTER the family-scoped lookup: the lookup's
404 is the existence guard."""

from __future__ import annotations

from collections.abc import Iterable

from fastapi import HTTPException, status

from app.config import get_settings
from app.models.document import ScanStatus
from app.services.file_safety import FILE_SECURITY_HEADERS

# Source-archive metadata validation only; live authority always uses is_servable.
SERVABLE = frozenset({ScanStatus.clean, ScanStatus.not_scanned})


def scanner_off() -> bool:
    settings = get_settings()
    return settings.deployment_kind == "self_hosted" and not settings.clamav_host.strip()


def is_servable(scan_status: ScanStatus | None, *, file_available: bool = True) -> bool:
    """None (no file, or an import that carried no status) is never servable. Nor is an
    original the archive import never received (``file_available`` false), whatever its
    scan state says."""
    return file_available and (
        scan_status == ScanStatus.clean or (scan_status == ScanStatus.not_scanned and scanner_off())
    )


#: The original was never received (metadata-only archive import). Final, like
#: ``file_blocked`` — never "still being checked", since nothing will ever be scanned.
FILE_UNAVAILABLE = "file_unavailable"


def require_servable(scan_status: ScanStatus | None, *, file_available: bool = True) -> None:
    """410 ``file_unavailable`` for an original that was never received, whatever its stored
    scan state; otherwise 409 while a scan is pending and 410 ``file_blocked`` once blocked."""
    if not file_available:
        raise HTTPException(status.HTTP_410_GONE, FILE_UNAVAILABLE, headers=FILE_SECURITY_HEADERS)
    if is_servable(scan_status):
        return
    if scan_status in (ScanStatus.pending, ScanStatus.not_scanned):
        raise HTTPException(
            status.HTTP_409_CONFLICT, "file_scan_pending", headers=FILE_SECURITY_HEADERS
        )
    raise HTTPException(status.HTTP_410_GONE, "file_blocked", headers=FILE_SECURITY_HEADERS)


def servable_or_404(
    scan_status: ScanStatus | None, not_found: HTTPException, *, file_available: bool = True
) -> None:
    if not is_servable(scan_status, file_available=file_available):
        raise not_found


def effective_scan_status(
    scan_status: ScanStatus | None, file_available: bool
) -> ScanStatus | None:
    """What a client or a collection sees: a missing original counts as blocked — left out of
    a zip, never "pending" (nothing will ever scan it). The stored state is unchanged."""
    return scan_status if file_available else ScanStatus.blocked


def _collection_blocker(statuses: Iterable[ScanStatus | None]) -> ScanStatus | None:
    """Why a collection can't leave now: ``pending`` while any slice is (never a partial zip
    that silently drops files), ``blocked`` when no slice is servable. None otherwise — blocked
    slices are left out, and an empty collection is the caller's own "empty" answer."""
    seen = list(statuses)
    if ScanStatus.pending in seen or (
        ScanStatus.not_scanned in seen and not is_servable(ScanStatus.not_scanned)
    ):
        return ScanStatus.pending
    if seen and not any(is_servable(s) for s in seen):
        return ScanStatus.blocked
    return None


def collection_servable(statuses: Iterable[ScanStatus | None]) -> bool:
    return _collection_blocker(statuses) is None


def require_collection_servable(statuses: Iterable[ScanStatus | None]) -> None:
    """409 while any slice is pending; 410 when every slice is blocked."""
    blocker = _collection_blocker(statuses)
    if blocker is not None:
        require_servable(blocker)
