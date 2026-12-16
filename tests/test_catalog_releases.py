"""Catalog release check: notices when ICD-10-CM, USDA or Open Food Facts publish a release
newer than the one this server imported, so a yearly update is never silently missed.

The listings parsed here are trimmed copies of the real pages (fetched 2026-10-09)."""

from __future__ import annotations

import datetime

import httpx
import pytest

from app.models.admin_user import AdminRole, AdminUser
from app.models.medical_code import CodeSourceStatus
from app.models.nutrition import FoodSourceStatus
from app.services import catalog_releases as cr

# The CDC's ICD-10-CM directory: year folders, plus April-update folders spelled two ways.
CDC_ROOT = """
<A HREF="/pub/Health_Statistics/NCHS/Publications/ICD10CM/2024-Update/">2024-Update</A><br>
<A HREF="/pub/Health_Statistics/NCHS/Publications/ICD10CM/2025/">2025</A><br>
<A HREF="/pub/Health_Statistics/NCHS/Publications/ICD10CM/2026/">2026</A><br>
<A HREF="/pub/Health_Statistics/NCHS/Publications/ICD10CM/2026-update/">2026-update</A><br>
<A HREF="/pub/Health_Statistics/NCHS/Publications/ICD10CM/2027/">2027</A><br>
<A HREF="/pub/Health_Statistics/NCHS/Publications/ICD10CM/April-1-2023-Update/">April</A><br>
<A HREF="/pub/Health_Statistics/NCHS/Publications/ICD10CM/CM-%20Committee/">CM- Committee</A>
"""
CDC_2027 = """
<A HREF="/pub/Health_Statistics/NCHS/Publications/ICD10CM/2027/icd10cm-addenda-2027.zip">a</A>
<A HREF="/pub/Health_Statistics/NCHS/Publications/ICD10CM/2027/icd10cm-code-descriptions-2027.zip">b</A>
"""
USDA_PAGE = """
<a href="/fdc-datasets/FoodData_Central_foundation_food_json_2025-12-18.zip">x</a>
<a href="/fdc-datasets/FoodData_Central_foundation_food_json_2026-04-30.zip">x</a>
<a href="/fdc-datasets/FoodData_Central_foundation_food_csv_2026-04-30.zip">x</a>
<a href="/fdc-datasets/FoodData_Central_branded_food_json_2026-10-30.zip">x</a>
<a href="/fdc-datasets/FoodData_Central_sr_legacy_food_json_2018-04.zip">x</a>
"""


def test_icd10_years_ignore_the_april_update_folders():
    assert cr.icd10_years(CDC_ROOT) == [2027, 2026, 2025]


def test_usda_foundation_dates_ignore_branded_and_sr_legacy():
    assert cr.usda_foundation_dates(USDA_PAGE) == ["2026-04-30", "2025-12-18"]


@pytest.mark.parametrize(
    ("source", "refs", "expected"),
    [
        (
            "icd10",
            ["https://www.cms.gov/files/zip/2027-code-descriptions-tabular-order.zip"],
            "2027",
        ),
        ("icd10", ["/data/icd10cm_codes_2026.txt"], "2026"),
        ("icd10", ["/data/codes.txt"], None),
        (
            "usda",
            [
                "https://fdc.nal.usda.gov/fdc-datasets/FoodData_Central_foundation_food_json_2026-04-30.zip",
                "https://fdc.nal.usda.gov/fdc-datasets/FoodData_Central_sr_legacy_food_json_2018-04.zip",
            ],
            "2026-04-30",
        ),
        ("usda", ["https://example.org/FoodData_Central_sr_legacy_food_json_2018-04.zip"], None),
        ("off", ["https://example.org/products.csv.gz"], "2026-10-09"),
        ("snomed", ["/data/sct2_Description.txt"], None),
    ],
)
def test_release_of_reads_the_release_from_what_was_imported(source, refs, expected):
    assert cr.release_of(source, refs, today=datetime.date(2026, 10, 9)) == expected


@pytest.mark.parametrize(
    ("source", "imported", "latest", "refreshed", "expected"),
    [
        ("icd10", "2027", "2028", None, True),
        ("icd10", "2027", "2027", None, False),
        ("icd10", None, "2028", None, False),  # unknown: shown, never claimed
        ("icd10", "2027", None, None, False),
        ("usda", "2026-04-30", "2026-10-30", None, True),
        ("usda", "2026-04-30", "2026-04-30", None, False),
        # Open Food Facts changes daily: only a month behind counts.
        ("off", "2026-09-01", "2026-09-30", None, False),
        ("off", "2026-09-01", "2026-10-02", None, True),
        # ...and a recent daily-delta run keeps it current.
        ("off", "2026-09-01", "2026-10-09", datetime.date(2026, 10, 8), False),
    ],
)
def test_update_available(source, imported, latest, refreshed, expected):
    assert cr.update_available(source, imported, latest, refreshed_on=refreshed) is expected


class _client:  # noqa: N801 - reads like the httpx client it stands in for
    """An opener over canned routes: each checked URL gets its own mock client, as the real
    opener gives each its own pinned one."""

    def __init__(self, routes: dict[tuple[str, str], httpx.Response]) -> None:
        self.routes, self.opened = routes, []

    def __call__(self, url: str, addresses) -> httpx.AsyncClient:
        self.opened.append((url, tuple(addresses)))

        def handler(request: httpx.Request) -> httpx.Response:
            return self.routes.get((request.method, str(request.url)), httpx.Response(404))

        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc) -> None:
        return None


@pytest.fixture(autouse=True)
def _public_hosts(monkeypatch):
    # The SSRF guard resolves DNS; the mock transport needs no network.
    monkeypatch.setattr(cr, "validate_public_url", lambda url: ("93.184.216.34",))


async def test_latest_icd10_confirms_the_codes_file_and_offers_the_cms_zip():
    cms = "https://www.cms.gov/files/zip/2027-code-descriptions-tabular-order.zip"
    async with _client(
        {
            ("GET", cr.ICD10_LISTING_URL): httpx.Response(200, text=CDC_ROOT),
            ("GET", cr.ICD10_LISTING_URL + "2027/"): httpx.Response(200, text=CDC_2027),
            ("HEAD", cms): httpx.Response(200),
        }
    ) as client:
        latest = await cr.fetch_latest("icd10", client)
    assert latest == cr.Latest("2027", cms)


async def test_latest_icd10_skips_a_year_folder_that_has_no_codes_file_yet():
    # CMS posts guidelines first; a folder without the codes file isn't a release yet.
    async with _client(
        {
            ("GET", cr.ICD10_LISTING_URL): httpx.Response(200, text=CDC_ROOT),
            ("GET", cr.ICD10_LISTING_URL + "2027/"): httpx.Response(200, text="guidelines.pdf"),
            ("GET", cr.ICD10_LISTING_URL + "2026/"): httpx.Response(
                200, text="icd10cm-code-descriptions-2026.zip"
            ),
        }
    ) as client:
        latest = await cr.fetch_latest("icd10", client)
    # The CMS zip name wasn't found, so there is no one-click URL — only the release.
    assert latest == cr.Latest("2026", None)


async def test_latest_usda_and_off():
    page = cr.USDA_LISTING_URL
    async with _client(
        {
            ("GET", page): httpx.Response(200, text=USDA_PAGE),
            ("HEAD", "https://off.example/products.csv.gz"): httpx.Response(
                200, headers={"Last-Modified": "Fri, 09 Oct 2026 12:33:08 GMT"}
            ),
        }
    ) as client:
        usda = await cr.fetch_latest("usda", client)
        off = await cr.fetch_latest("off", client, off_url="https://off.example/products.csv.gz")
    assert usda == cr.Latest(
        "2026-04-30",
        "https://fdc.nal.usda.gov/fdc-datasets/FoodData_Central_foundation_food_json_2026-04-30.zip",
    )
    assert off == cr.Latest("2026-10-09", None)


async def test_a_changed_page_is_an_error_never_up_to_date():
    async with _client(
        {("GET", cr.USDA_LISTING_URL): httpx.Response(200, text="<html>redesigned</html>")}
    ) as client:
        with pytest.raises(cr.ReleaseCheckError):
            await cr.fetch_latest("usda", client)
    async with _client({("GET", cr.ICD10_LISTING_URL): httpx.Response(302)}) as client:
        with pytest.raises(cr.ReleaseCheckError, match="302"):
            await cr.fetch_latest("icd10", client)


# --- the daily check ---------------------------------------------------------------------


async def _seed(sessionmaker) -> None:
    async with sessionmaker() as session:
        now = datetime.datetime(2026, 6, 1, tzinfo=datetime.UTC)
        session.add(
            CodeSourceStatus(
                source="icd10", status="ok", last_import_at=now, imported_release="2027"
            )
        )
        session.add(
            FoodSourceStatus(
                source="usda", status="ok", last_import_at=now, imported_release="2026-04-30"
            )
        )
        # Never imported: never checked, so a fresh server makes no outbound calls.
        session.add(FoodSourceStatus(source="off", status="idle"))
        for email, role, active in (
            ("super@example.com", AdminRole.super_admin, True),
            ("admin@example.com", AdminRole.admin, True),
            ("support@example.com", AdminRole.support, True),
            ("gone@example.com", AdminRole.admin, False),
        ):
            session.add(
                AdminUser(
                    email=email, password_hash="x", display_name="x", role=role, is_active=active
                )
            )
        await session.commit()


async def test_daily_check_records_releases_and_emails_operators_once(client, mail):
    import app.db as _appdb

    await _seed(_appdb.SessionLocal)
    asked: list[str] = []
    latest = {
        "icd10": cr.Latest("2028", "https://cms.example/2028.zip"),
        "usda": cr.Latest("2026-04-30", "https://usda.example/f.zip"),
    }

    async def fake_fetch(source, client, **_kw):
        asked.append(source)
        return latest[source]

    await cr.check_catalog_releases(_appdb.SessionLocal, fetch=fake_fetch, sender=mail)
    assert sorted(asked) == ["icd10", "usda"]

    async with _appdb.SessionLocal() as session:
        icd = await session.get(CodeSourceStatus, "icd10")
        usda = await session.get(FoodSourceStatus, "usda")
    assert (icd.latest_release, icd.latest_release_url) == ("2028", "https://cms.example/2028.zip")
    assert icd.release_checked_at is not None and icd.release_check_error is None
    assert usda.latest_release == "2026-04-30"

    # One mail per active admin/super_admin, only for the source that is behind.
    assert sorted(m["to"] for m in mail.sent) == ["admin@example.com", "super@example.com"]
    assert all("ICD-10-CM" in m["subject"] and "2028" in m["text"] for m in mail.sent)

    # Same release again tomorrow: nothing new to say.
    await cr.check_catalog_releases(_appdb.SessionLocal, fetch=fake_fetch, sender=mail)
    assert len(mail.sent) == 2


def test_the_release_check_is_on_by_default():
    from app.config import Settings

    assert Settings.model_fields["catalog_release_check_enabled"].default is True


async def test_switched_off_the_check_asks_no_one_and_sends_nothing(client, mail, monkeypatch):
    import app.db as _appdb
    from app.config import get_settings

    await _seed(_appdb.SessionLocal)
    monkeypatch.setattr(get_settings(), "catalog_release_check_enabled", False)

    def no_client(*_a, **_kw):
        raise AssertionError("no HTTP client may be opened while the check is off")

    monkeypatch.setattr(cr.httpx, "AsyncClient", no_client)
    asked: list[str] = []

    async def fake_fetch(source, client, **_kw):
        asked.append(source)
        return cr.Latest("2028", None)

    await cr.check_catalog_releases(_appdb.SessionLocal, fetch=fake_fetch, sender=mail)
    assert asked == []
    assert mail.sent == []
    async with _appdb.SessionLocal() as session:
        icd = await session.get(CodeSourceStatus, "icd10")
    assert icd.release_checked_at is None and icd.latest_release is None


async def test_release_notice_retries_only_undelivered_operators(client, mail, monkeypatch):
    import app.db as _appdb
    from app.services import email, email_budgets

    await _seed(_appdb.SessionLocal)
    clock = [1800000000]
    monkeypatch.setattr(email_budgets.time, "time", lambda: clock[0])
    for n in range(10):
        await email.reserve_email(email.MailIntent("ordinary", "super@example.com", f"other:{n}"))

    async def fetch(source, client, **kwargs):
        return cr.Latest("2028" if source == "icd10" else "2026-04-30", None)

    await cr.check_catalog_releases(_appdb.SessionLocal, fetch=fetch, sender=mail)
    assert [item["to"] for item in mail.sent] == ["admin@example.com"]
    clock[0] += 86401  # Retry after the transport receipt expires as well as the budget.
    await cr.check_catalog_releases(_appdb.SessionLocal, fetch=fetch, sender=mail)
    assert sorted(item["to"] for item in mail.sent) == ["admin@example.com", "super@example.com"]
    clock[0] += 86401
    await cr.check_catalog_releases(_appdb.SessionLocal, fetch=fetch, sender=mail)
    assert len(mail.sent) == 2


async def test_uncertain_catalog_notice_counts_as_notified_beyond_mail_receipt(client, monkeypatch):
    from unittest.mock import AsyncMock

    import app.db as db
    from app.services import email_budgets
    from app.services.instance_settings import get_setting

    await _seed(db.SessionLocal)
    clock = [1800000000]
    monkeypatch.setattr(email_budgets.time, "time", lambda: clock[0])
    sender = AsyncMock()
    sender.send.side_effect = ConnectionError()

    async def fetch(source, client, **kwargs):
        return cr.Latest("2028" if source == "icd10" else "2026-04-30", None)

    await cr.check_catalog_releases(db.SessionLocal, fetch=fetch, sender=sender)
    async with db.SessionLocal() as session:
        receipt = await get_setting(session, "catalog_mail:icd10")
        assert receipt["complete"] is True
        assert len(receipt["accepted"]) == 2
        assert "stuck" not in receipt
    sender.send.side_effect = None
    clock[0] += 86401
    await cr.check_catalog_releases(db.SessionLocal, fetch=fetch, sender=sender)
    assert sender.send.await_count == 2


async def test_a_failed_check_is_recorded_and_keeps_the_last_known_release(client, mail):
    import app.db as _appdb

    await _seed(_appdb.SessionLocal)

    async def ok(source, client, **_kw):
        return cr.Latest("2028" if source == "icd10" else "2026-04-30", None)

    async def broken(source, client, **_kw):
        raise cr.ReleaseCheckError("no ICD-10-CM release found in the CDC listing")

    await cr.check_catalog_releases(_appdb.SessionLocal, fetch=ok, sender=mail)
    await cr.check_catalog_releases(_appdb.SessionLocal, fetch=broken, sender=mail)
    async with _appdb.SessionLocal() as session:
        icd = await session.get(CodeSourceStatus, "icd10")
    assert icd.latest_release == "2028"
    assert icd.release_check_error == "no ICD-10-CM release found in the CDC listing"
    assert len(mail.sent) == 2  # the failure itself sends nothing


async def test_admin_status_says_when_a_newer_release_is_available(client):
    import app.db as _appdb
    from tests.test_admin_realm import _admin_login, _seed_admin

    await _seed_admin()
    token = await _admin_login(client)
    async with _appdb.SessionLocal() as session:
        session.add(
            CodeSourceStatus(
                source="icd10",
                status="ok",
                imported_release="2027",
                latest_release="2028",
                latest_release_url="https://cms.example/2028.zip",
            )
        )
        await session.commit()

    resp = await client.get("/admin/code-sources", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200, resp.text
    icd = next(s for s in resp.json() if s["source"] == "icd10")
    assert icd["update_available"] is True
    assert icd["latest_release_url"] == "https://cms.example/2028.zip"
    foods = await client.get("/admin/food-sources", headers={"Authorization": f"Bearer {token}"})
    assert all(s["update_available"] is False for s in foods.json())


async def test_an_import_records_the_release_it_loaded(client, monkeypatch):
    import app.db as _appdb
    from app.worker import main as worker

    monkeypatch.setattr(worker, "SessionLocal", _appdb.SessionLocal)
    monkeypatch.setattr(worker, "resolve_lines", lambda ref, system, allow_local: iter(()))

    async def fake_import(session, **_kw):
        return {"seen": 0, "imported": 0, "skipped": 0}

    monkeypatch.setattr(worker, "import_code_dump", fake_import)
    await worker.bulk_code_import_job(
        {}, "icd10", "https://www.cms.gov/files/zip/2027-code-descriptions-tabular-order.zip"
    )
    async with _appdb.SessionLocal() as session:
        icd = await session.get(CodeSourceStatus, "icd10")
    assert icd.imported_release == "2027"


def test_catalog_cli_crashes_exit_two_without_a_report(monkeypatch, capsys):
    from scripts import check_catalog_releases as script

    async def crash():
        raise ValueError("unexpected catalog failure")

    monkeypatch.setattr(script, "main", crash)
    assert script.cli() == 2
    output = capsys.readouterr()
    assert output.out == ""
    assert "ValueError: unexpected catalog failure" in output.err


@pytest.mark.parametrize(
    ("code", "report", "expected"),
    [(0, "current", 0), (1, "new release", 0), (1, "", 1), (2, "partial report", 2)],
)
def test_catalog_workflow_accepts_attention_only_with_a_report(tmp_path, code, report, expected):
    import os
    import subprocess
    from pathlib import Path

    import yaml

    root = Path(__file__).resolve().parents[1]
    workflow = yaml.safe_load((root / ".github/workflows/catalog-releases.yml").read_text())
    script = next(
        step["run"] for step in workflow["jobs"]["check"]["steps"] if step.get("id") == "check"
    )
    output = tmp_path / "output"
    result = subprocess.run(  # noqa: S603 — workflow with the release checker stubbed
        [  # noqa: S607 — CI shell
            "bash",
            "-eo",
            "pipefail",
            "-c",
            'python() { printf "%s" "$REPORT"; return "$CODE"; }\n' + script,
        ],
        cwd=tmp_path,
        env={**os.environ, "CODE": str(code), "REPORT": report, "GITHUB_OUTPUT": str(output)},
        capture_output=True,
        text=True,
    )
    assert result.returncode == expected, result.stderr
    if expected == 0:
        assert output.read_text().strip() == f"attention={'true' if code == 1 else 'false'}"
    else:
        assert not output.exists()


async def test_each_request_is_pinned_to_the_checked_address():
    """The connection goes to the address the public-URL check returned, never to a second
    DNS answer (rebinding)."""
    opener = _client({("GET", cr.USDA_LISTING_URL): httpx.Response(200, text=USDA_PAGE)})
    await cr.fetch_latest("usda", opener)
    assert opener.opened == [(cr.USDA_LISTING_URL, ("93.184.216.34",))]


async def test_a_listing_larger_than_a_page_is_refused():
    big = b"x" * (cr.MAX_LISTING_BYTES + 1)
    async with _client({("GET", cr.USDA_LISTING_URL): httpx.Response(200, content=big)}) as client:
        with pytest.raises(cr.ReleaseCheckError, match="more than a listing page"):
            await cr.fetch_latest("usda", client)


def test_the_production_opener_is_pinned():
    from app.services.pinned_http import PinnedBackend

    opened = cr.pinned_opener("https://fdc.nal.usda.gov/download-datasets", ["93.184.216.34"])
    backend = opened._transport._pool._network_backend
    assert isinstance(backend, PinnedBackend)
    assert (backend.address, backend.host, backend.port) == (
        "93.184.216.34",
        "fdc.nal.usda.gov",
        443,
    )
