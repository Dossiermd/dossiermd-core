"""Has a newer release of an imported reference catalog been published?

ICD-10-CM changes every year (CMS/CDC publish in June, effective 1 October), USDA Foundation
Foods about twice a year, and Open Food Facts every day. None of them publishes a feed, so
this reads the listings they do publish and compares the newest release with the one this
server imported. It only ever reports — an import is always an operator's click.

- ICD-10-CM: the CDC's directory listing has one folder per fiscal year (the April-update
  folders are ignored). A year counts only once its folder holds the code-descriptions zip.
  The download itself stays CMS's zip, whose layout the importer reads.
- USDA: the download page lists every Foundation release zip with its date in the name.
- Open Food Facts: the export's ``Last-Modified``; a month behind counts as stale.

Used by the daily ``catalog_release_check`` worker cron and by
``scripts/check_catalog_releases.py`` (the scheduled GitHub workflow that keeps the shipped
default URLs current). A page that can't be read or no longer looks as expected raises
``ReleaseCheckError`` — it must never read as "up to date".
"""

from __future__ import annotations

import datetime
import email.utils
import logging
import re
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import get_settings
from app.models.admin_user import AdminRole, AdminUser
from app.models.medical_code import CodeSourceStatus
from app.models.nutrition import FoodSourceStatus
from app.services.email import MailIntent, send_email
from app.services.email_budgets import opaque_id
from app.services.instance_settings import get_setting, set_setting
from app.services.net_guard import validate_public_url
from app.services.pinned_http import pinned_client

_log = logging.getLogger(__name__)

ICD10_LISTING_URL = "https://ftp.cdc.gov/pub/Health_Statistics/NCHS/Publications/ICD10CM/"
CMS_ICD10_ZIP = "https://www.cms.gov/files/zip/{year}-code-descriptions-tabular-order.zip"
# The trailing slash matters: without it the page 302s, and redirects are refused.
USDA_LISTING_URL = "https://fdc.nal.usda.gov/download-datasets/"
USDA_FOUNDATION_ZIP = (
    "https://fdc.nal.usda.gov/fdc-datasets/FoodData_Central_foundation_food_json_{date}.zip"
)
OFF_STALE_DAYS = 30

LABELS = {"icd10": "ICD-10-CM", "usda": "USDA FoodData Central", "off": "Open Food Facts"}

_ICD10_YEAR_DIR = re.compile(r"/ICD10CM/(\d{4})/", re.IGNORECASE)
_YEAR = re.compile(r"(?<!\d)(20\d{2})(?!\d)")
_USDA_FOUNDATION = re.compile(
    r"FoodData_Central_foundation_food_(?:json|csv)_(\d{4}-\d{2}-\d{2})\.zip"
)


class ReleaseCheckError(Exception):
    """A listing couldn't be read or no longer looks as expected."""


@dataclass(frozen=True)
class Latest:
    release: str
    url: str | None  # a URL the admin Import box can load, when one is known


class EmailSender(Protocol):
    async def send(self, *, to: str, subject: str, text: str) -> None: ...


Fetch = Callable[..., Awaitable[Latest]]


def icd10_years(listing: str) -> list[int]:
    """Fiscal-year folders in the CDC listing, newest first."""
    return sorted({int(y) for y in _ICD10_YEAR_DIR.findall(listing)}, reverse=True)


def usda_foundation_dates(page: str) -> list[str]:
    """Foundation Foods release dates on the USDA download page, newest first."""
    return sorted(set(_USDA_FOUNDATION.findall(page)), reverse=True)


def release_of(source: str, refs: Iterable[str], *, today: datetime.date) -> str | None:
    """The release an import of ``refs`` loaded, or None when it can't be told."""
    refs = list(refs)
    if source == "off":
        return today.isoformat()  # the export is continuous: its release is the day it was read
    for ref in refs:
        name = ref.rstrip("/").rsplit("/", 1)[-1]
        if source == "icd10" and (hit := _YEAR.search(name)):
            return hit.group(1)
        if source == "usda" and (hit := _USDA_FOUNDATION.search(name)):
            return hit.group(1)
    return None


def update_available(
    source: str,
    imported: str | None,
    latest: str | None,
    *,
    refreshed_on: datetime.date | None = None,
) -> bool:
    """True when ``latest`` is newer than what was imported. An unknown import is never
    claimed to be behind (the admin page says the release wasn't recorded instead)."""
    if not imported or not latest:
        return False
    if source == "off":
        have = datetime.date.fromisoformat(imported)
        if refreshed_on is not None:
            have = max(have, refreshed_on)  # the daily delta sync keeps it current
        return (datetime.date.fromisoformat(latest) - have).days > OFF_STALE_DAYS
    return latest > imported  # ICD-10 years and USDA ISO dates both order as strings


# A listing page is a few hundred kilobytes; anything far past that is not one.
MAX_LISTING_BYTES = 4 * 1024 * 1024

# Opens the client for ONE checked URL, given the addresses the check returned for it.
Opener = Callable[[str, Sequence[str]], httpx.AsyncClient]


def pinned_opener(url: str, addresses: Sequence[str]) -> httpx.AsyncClient:
    """A client that connects only to the address the public-URL check returned, so a DNS
    answer that changes after the check (rebinding) never reaches an internal service."""
    return pinned_client(url, addresses, timeout=30.0)


async def _request(client: Opener, method: str, url: str) -> httpx.Response:
    addresses = validate_public_url(url)
    try:
        async with client(url, addresses) as http, http.stream(method, url) as resp:
            if resp.status_code != 200:
                raise ReleaseCheckError(f"HTTP {resp.status_code} from {url}")
            body = bytearray()
            async for chunk in resp.aiter_bytes():
                body += chunk
                if len(body) > MAX_LISTING_BYTES:
                    raise ReleaseCheckError(f"{url} answered with more than a listing page")
            return httpx.Response(200, headers=resp.headers, content=bytes(body))
    except httpx.HTTPError as exc:
        raise ReleaseCheckError(f"couldn't reach {url}: {type(exc).__name__}") from exc


async def _exists(client: Opener, url: str) -> bool:
    try:
        await _request(client, "HEAD", url)
    except ReleaseCheckError:
        return False
    return True


async def _latest_icd10(client: Opener) -> Latest:
    years = icd10_years((await _request(client, "GET", ICD10_LISTING_URL)).text)
    for year in years[:3]:
        folder = (await _request(client, "GET", f"{ICD10_LISTING_URL}{year}/")).text
        if f"icd10cm-code-descriptions-{year}" in folder.lower():
            cms = CMS_ICD10_ZIP.format(year=year)
            return Latest(str(year), cms if await _exists(client, cms) else None)
    raise ReleaseCheckError("no ICD-10-CM release found in the CDC listing")


async def _latest_usda(client: Opener) -> Latest:
    dates = usda_foundation_dates((await _request(client, "GET", USDA_LISTING_URL)).text)
    if not dates:
        raise ReleaseCheckError("no Foundation Foods release found on the USDA download page")
    return Latest(dates[0], USDA_FOUNDATION_ZIP.format(date=dates[0]))


async def _latest_off(client: Opener, url: str) -> Latest:
    modified = (await _request(client, "HEAD", url)).headers.get("last-modified")
    try:
        when = email.utils.parsedate_to_datetime(modified or "")
    except (TypeError, ValueError) as exc:
        raise ReleaseCheckError("the Open Food Facts export has no Last-Modified date") from exc
    # No URL: the configured export always points at the latest data.
    return Latest(when.date().isoformat(), None)


async def fetch_latest(source: str, client: Opener, *, off_url: str | None = None) -> Latest:
    """The newest published release of ``source`` (icd10 | usda | off)."""
    if source == "icd10":
        return await _latest_icd10(client)
    if source == "usda":
        return await _latest_usda(client)
    if source == "off":
        return await _latest_off(client, off_url or get_settings().off_dump_url)
    raise ValueError(f"no release check for {source!r}")


_CHECKED: tuple[tuple[type[FoodSourceStatus] | type[CodeSourceStatus], str], ...] = (
    (CodeSourceStatus, "icd10"),
    (FoodSourceStatus, "usda"),
    (FoodSourceStatus, "off"),
)


def refreshed_on(row: Any) -> datetime.date | None:
    last_delta = getattr(row, "last_delta_at", None)
    return last_delta.date() if last_delta is not None else None


async def _notify(
    session: AsyncSession,
    sender: EmailSender | None,
    source: str,
    row: Any,
    receipt: dict[str, Any],
) -> None:
    label = LABELS[source]
    admins = (
        await session.execute(
            select(AdminUser.email).where(
                AdminUser.is_active.is_(True),
                AdminUser.role.in_([AdminRole.admin, AdminRole.super_admin]),
            )
        )
    ).scalars()
    text = (
        f"A newer {label} release is available: {row.latest_release}. This server last "
        f"imported {row.imported_release}.\n\n"
        f"To load it, sign in to the operator console, open Data sources and click Import "
        f"on {label}. Nothing is imported automatically.\n"
    )
    accepted = set(receipt.get("accepted", []))
    complete = True
    for to in admins:
        recipient = opaque_id(to.strip().casefold())
        if recipient in accepted:
            continue
        try:
            outcome = await send_email(
                MailIntent("ordinary", to, f"catalog:{source}:{row.latest_release}", None, None),
                subject=f"New {label} release available",
                text=text,
                _transport=sender,
            )
            if outcome in {"sent", "uncertain"}:
                accepted.add(recipient)
            else:
                complete = False
        except Exception:  # noqa: BLE001 — best-effort; the console still shows it
            complete = False
            _log.warning("mail purpose=ordinary outcome=failed")
        # Keep successful recipients across daily checks, beyond the 24-hour mail dedupe.
        await set_setting(
            session,
            f"catalog_mail:{source}",
            {
                "release": row.latest_release,
                "accepted": sorted(accepted),
                "complete": False,
            },
        )
        await session.commit()
    await set_setting(
        session,
        f"catalog_mail:{source}",
        {
            "release": row.latest_release,
            "accepted": sorted(accepted),
            "complete": complete,
        },
    )
    await session.commit()


async def check_catalog_releases(
    sessionmaker: async_sessionmaker[AsyncSession],
    *,
    fetch: Fetch = fetch_latest,
    sender: EmailSender | None = None,
) -> None:
    """Check every imported catalog once. Records the result on its status row and emails
    the operators the first time a newer release shows up. A source never imported is
    skipped, so a server that hasn't loaded a catalog makes no outbound calls for it.
    ``DM_CATALOG_RELEASE_CHECK_ENABLED=false`` turns the whole check off."""
    if not get_settings().catalog_release_check_enabled:
        return
    now = datetime.datetime.now(tz=datetime.UTC)
    for model, source in _CHECKED:
        async with sessionmaker() as session:
            row: Any = await session.get(model, source)
            if row is None or row.last_import_at is None:
                continue
            row.release_checked_at = now
            try:
                latest = await fetch(source, pinned_opener)
            except Exception as exc:  # noqa: BLE001 — surfaced on the admin page
                row.release_check_error = str(exc)[:500]
                await session.commit()
                continue
            newly = latest.release != row.latest_release
            row.latest_release = latest.release
            row.latest_release_url = latest.url
            row.release_check_error = None
            behind = update_available(
                source, row.imported_release, latest.release, refreshed_on=refreshed_on(row)
            )
            receipt = await get_setting(session, f"catalog_mail:{source}")
            pending = (
                receipt and receipt.get("release") == latest.release and not receipt.get("complete")
            )
            if behind and (newly or pending):
                if not pending:
                    receipt = {"release": latest.release, "accepted": [], "complete": False}
                    await set_setting(session, f"catalog_mail:{source}", receipt)
                # Record pending mail with the observed release, before any transport.
                await session.commit()
                await _notify(session, sender, source, row, receipt or {})
            else:
                await session.commit()
