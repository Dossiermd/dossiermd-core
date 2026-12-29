"""Condition-scoped physician report links: only the chosen conditions + their docs."""

from __future__ import annotations

import datetime
import io
import json
import uuid
import zipfile
from pathlib import Path

import pytest
from sqlalchemy import select, update

from app import db
from app.models.document import Document, DocumentCollection
from app.models.record import MedicalRecord
from app.models.report import ProfileShareLink
from app.models.user import User
from app.security.principal import Principal
from app.services.episode import create_episode
from app.services.report_share import _is_scan_image
from tests.account_acceptance import valid_acceptance
from tests.capability_client import report_content
from tests.capability_helpers import link_token
from tests.recent_auth_cases import proof_headers
from tests.report_review_cases import (  # noqa: F401 — enforced_mode is a fixture
    enforced_mode,
    mint_report_link,
)

FIXTURES = Path(__file__).parent / "fixtures"

pytestmark = pytest.mark.usefixtures("enforced_mode")


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _ctx(client, email: str):
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    token = resp.json()["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


async def _record(client, token, unit_id, self_id, title):
    r = await client.post(
        f"/families/{unit_id}/records",
        json={
            "member_id": self_id,
            "record_type": "condition",
            "title": title,
            "occurred_on": "2024-01-01",
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _upload(client, token, unit_id, self_id, name):
    r = await client.post(
        f"/families/{unit_id}/documents",
        files={"file": (name, b"%PDF-1.4 doc", "application/pdf")},
        data={"member_id": self_id, "document_type": "lab_report"},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    return r.json()[0]["id"]


def _token(url: str) -> str:
    return link_token(url)


@pytest.mark.asyncio
@pytest.mark.parametrize("zone", ["Asia/Kathmandu", None, "", "Mars/Olympus_Mons"])
async def test_a_shared_report_uses_its_creators_zone_then_utc(client, monkeypatch, zone):
    token, family, member = await _ctx(client, "window-public@example.com")
    # An invalid stored zone (written before validation, or by an older build) must fall back to
    # UTC like a blank one, never a 500.
    async with db.SessionLocal() as session:
        await session.execute(
            update(User).where(User.email == "window-public@example.com").values(timezone=zone)
        )
        await session.commit()
    as_of = datetime.datetime(2026, 10, 16, 10, tzinfo=datetime.UTC)
    monkeypatch.setattr("app.services.report_share._now", lambda: as_of)
    scope = {"sections": ["measurements"], "window_days": 7}
    member_path = f"/families/{family}/members/{member}"
    preview = await client.post(f"{member_path}/report-preview", json=scope, headers=_auth(token))
    assert preview.status_code == 200, preview.text
    # The report as a device seals it for the link.
    prepared = await client.post(
        f"{member_path}/report-links/prepare",
        json={**scope, "password": False, "review_token": preview.json()["review_token"]},
        headers=_auth(token),
    )
    assert prepared.status_code == 201, prepared.text
    window = prepared.json()["report"]["measurement_window"]
    stored = zone == "Asia/Kathmandu"
    assert window["tz"] == ("Asia/Kathmandu" if stored else "UTC")
    assert window["assumed_utc"] is not stored
    expected_start = "2026-10-09T18:15:00Z" if stored else "2026-10-10T00:00:00Z"
    assert datetime.datetime.fromisoformat(window["start"]) == datetime.datetime.fromisoformat(
        expected_start
    )
    assert datetime.datetime.fromisoformat(window["end_exclusive"]) == as_of


@pytest.mark.asyncio
async def test_a_link_without_its_creator_is_never_served(client):
    token, family, member = await _ctx(client, "window-no-creator@example.com")
    created = await mint_report_link(
        client,
        family,
        member,
        {"sections": ["measurements"], "window_days": 7, "password_protect": False},
        _auth(token),
    )
    assert created.status_code == 201, created.text
    async with db.SessionLocal() as session:
        saved = await session.get(ProfileShareLink, uuid.UUID(created.json()["id"]))
        saved.created_by_user_id = None
        await session.commit()
    assert (await report_content(client, _token(created.json()["url"]))).status_code == 404


@pytest.mark.asyncio
async def test_condition_scoped_report_only_includes_that_condition(client):
    token, unit_id, self_id = await _ctx(client, "report@example.com")
    cond_a = await _record(client, token, unit_id, self_id, "Asthma")
    cond_b = await _record(client, token, unit_id, self_id, "Eczema")
    doc_a = await _upload(client, token, unit_id, self_id, "asthma-spiro.pdf")
    doc_b = await _upload(client, token, unit_id, self_id, "eczema-photo.pdf")
    # Link each doc to its condition.
    for doc, cond in [(doc_a, cond_a), (doc_b, cond_b)]:
        lr = await client.post(
            f"/families/{unit_id}/documents/{doc}/links",
            json={"record_id": cond},
            headers=_auth(token),
        )
        assert lr.status_code in (200, 201), lr.text

    # Report scoped to condition A only.
    link = (
        await mint_report_link(
            client,
            unit_id,
            self_id,
            {
                "sections": ["records", "documents"],
                "condition_ids": [cond_a],
                "password_protect": False,
            },
            _auth(token),
        )
    ).json()
    report = (await report_content(client, _token(link["url"]))).json()

    titles = {r["title"] for r in report["records"]}
    assert titles == {"Asthma"}  # only the scoped condition
    filenames = {d["filename"] for d in report["documents"]}
    assert filenames == {"asthma-spiro.pdf"}  # only its linked document


@pytest.mark.parametrize(
    ("content_type", "filename", "scan"),
    [
        ("application/dicom", "a.dcm", True),
        ("image/png", "a.png", True),
        ("application/octet-stream", "IM0001", True),
        ("application/octet-stream", "1.2.840.113", True),
        ("application/octet-stream", "IM0001.MR", True),
        ("application/octet-stream", "CT.0001.IMA", True),
        ("application/octet-stream", "slice001.img", True),
        ("application/octet-stream", "a.dcm", True),
        ("application/octet-stream", "report.doc", False),
        ("application/octet-stream", "report.html", False),
        ("application/octet-stream", "loop.mp4", False),
        ("application/pdf", "IM0001", False),
    ],
)
def test_a_scan_image_is_known_by_its_type_or_name(content_type, filename, scan):
    """The same vectors as viewer/src/data/report.test.ts."""
    assert _is_scan_image(content_type, filename) is scan


_DICOM = b"\0" * 128 + b"DICM slice"


async def _folder(client, token, unit_id, self_id, name, document_type, extra=()):
    scan = document_type == "imaging"
    page = ("dcm", _DICOM, "application/dicom") if scan else ("pdf", b"%PDF-1.4", "application/pdf")
    made = await client.post(
        f"/families/{unit_id}/collections",
        files=[
            *(("files", (f"{name}-{i}.{page[0]}", *page[1:])) for i in range(3)),
            *(("files", (name, *body)) for name, *body in extra),
        ],
        data={"member_id": self_id, "name": name, "document_type": document_type},
        headers=_auth(token),
    )
    assert made.status_code == 201, made.text
    return made.json()["documents"]


async def _shared_documents(client, token, unit_id, self_id, **scope):
    link = await mint_report_link(
        client,
        unit_id,
        self_id,
        {"sections": ["documents"], "password_protect": False, **scope},
        _auth(token),
    )
    content = await report_content(client, _token(link.json()["url"]))
    assert content.status_code == 200, content.text
    return content.json()["documents"]


@pytest.mark.asyncio
async def test_report_lists_a_scan_study_once_not_per_slice(client):
    token, unit_id, self_id = await _ctx(client, "report-study@example.com")
    slices = await _folder(
        client,
        token,
        unit_id,
        self_id,
        "Knee MRI",
        "imaging",
        extra=[
            ("radiology.pdf", b"%PDF-1.4", "application/pdf"),
            ("IM0004", _DICOM, "application/octet-stream"),  # a CD slice with no extension
        ],
    )
    # The radiologist's written report filed with the scan is a document of its own.
    slices = [d for d in slices if d["filename"] != "radiology.pdf"]
    # So is an image the person named and dated themselves.
    named = slices.pop(0)
    renamed = await client.patch(
        f"/families/{unit_id}/documents/{named['id']}",
        json={"display_name": "Best view", "document_date": "2025-02-03"},
        headers=_auth(token),
    )
    assert renamed.status_code == 200, renamed.text
    # Only a scan is one item: the files of any other folder are separate documents.
    await _folder(client, token, unit_id, self_id, "Letters", "letter")

    documents = await _shared_documents(client, token, unit_id, self_id)
    assert sorted(d["display_name"] or d["filename"] for d in documents) == [
        "Best view",
        "Knee MRI (3 files)",
        "Letters-0.pdf",
        "Letters-1.pdf",
        "Letters-2.pdf",
        "radiology.pdf",
    ]
    study = next(d for d in documents if d["display_name"] == "Knee MRI (3 files)")
    assert study["document_type"] == "imaging"
    assert documents[0]["display_name"] == "Best view"
    assert documents[0]["document_date"] == "2025-02-03"
    assert study["size_bytes"] == sum(d["size_bytes"] for d in slices)


@pytest.mark.asyncio
async def test_report_lists_same_day_documents_in_a_fixed_order(client):
    """The review digest covers the list, so its order can't depend on how rows are stored."""
    token, unit_id, self_id = await _ctx(client, "report-order@example.com")
    pages = await _folder(client, token, unit_id, self_id, "Letters", "letter")
    async with db.SessionLocal() as session:
        for day, page in enumerate(reversed(pages), start=1):
            row = await session.get(Document, uuid.UUID(page["id"]))
            row.created_at = datetime.datetime(2026, 1, day, tzinfo=datetime.UTC)
        await session.commit()

    documents = await _shared_documents(client, token, unit_id, self_id)
    assert [d["filename"] for d in documents] == [p["filename"] for p in reversed(pages)]


@pytest.mark.asyncio
async def test_a_study_line_never_shows_another_images_date(client):
    token, unit_id, self_id = await _ctx(client, "report-study-dates@example.com")
    slices = await _folder(client, token, unit_id, self_id, "Knee MRI", "imaging")
    dated = await client.patch(
        f"/families/{unit_id}/documents/{slices[0]['id']}",
        json={"document_date": "2025-02-03"},
        headers=_auth(token),
    )
    assert dated.status_code == 200, dated.text

    documents = await _shared_documents(client, token, unit_id, self_id)
    size = slices[0]["size_bytes"]
    assert [(d["display_name"], d["document_date"], d["size_bytes"]) for d in documents] == [
        ("Knee MRI", "2025-02-03", size),
        ("Knee MRI (2 files)", None, 2 * size),
    ]


@pytest.mark.asyncio
async def test_a_condition_report_names_the_linked_slice_not_its_study(client):
    token, unit_id, self_id = await _ctx(client, "report-condition-study@example.com")
    knee = await _record(client, token, unit_id, self_id, "Knee pain")
    slices = await _folder(client, token, unit_id, self_id, "Oncology follow-up", "imaging")
    async with db.SessionLocal() as session:
        linked_slice = await session.get(Document, uuid.UUID(slices[0]["id"]))
        linked_slice.filename, linked_slice.filename_ciphertext = "knee.pdf", None
        await session.commit()
    linked = await client.post(
        f"/families/{unit_id}/documents/{slices[0]['id']}/links",
        json={"record_id": knee},
        headers=_auth(token),
    )
    assert linked.status_code in (200, 201), linked.text

    documents = await _shared_documents(client, token, unit_id, self_id, condition_ids=[knee])
    assert [(d["filename"], d["display_name"]) for d in documents] == [("knee.pdf", None)]


@pytest.mark.asyncio
async def test_report_never_names_a_study_that_holds_a_private_file(client):
    token, unit_id, self_id = await _ctx(client, "report-private-study@example.com")
    slices = await _folder(client, token, unit_id, self_id, "Scan", "imaging")
    async with db.SessionLocal() as session:
        (await session.get(Document, uuid.UUID(slices[0]["id"]))).exclude_from_processing = True
        await session.commit()

    documents = await _shared_documents(client, token, unit_id, self_id)
    assert sorted(d["filename"] for d in documents) == ["Scan-1.dcm", "Scan-2.dcm"]
    assert all(d["display_name"] is None for d in documents)


@pytest.mark.parametrize("case", ["marked", "unmarked archive", "damaged private file", "whole"])
@pytest.mark.asyncio
async def test_an_imported_study_missing_a_private_file_keeps_its_name_out(client, case):
    """An export without the private key marks the study. The marker survives an import, an archive
    without one reads as marked, and so does a study whose private file the import has to skip."""

    async def export(token, unit_id):
        res = await client.get(
            f"/families/{unit_id}/archive",
            headers=await proof_headers(client, _auth(token), unit_id),
        )
        assert res.status_code == 200, res.text
        return res.content

    token, unit_id, self_id = await _ctx(client, "report-partial-src@example.com")
    await _folder(client, token, unit_id, self_id, "Scan", "imaging")
    marked = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(await export(token, unit_id))) as src,
        zipfile.ZipFile(marked, "w") as dst,
    ):
        for name in src.namelist():
            body = src.read(name)
            rows = json.loads(body) if name.startswith("data/") else []
            if name == "data/collections.json" and case == "marked":
                rows[0]["files_left_out"] = True
                body = json.dumps(rows)
            elif name == "data/collections.json" and case == "unmarked archive":
                del rows[0]["files_left_out"]
                body = json.dumps(rows)
            elif name == "data/documents.json" and case == "damaged private file":
                rows[0] |= {"exclude_from_processing": True, "file_path": None}
                body = json.dumps(rows)
            dst.writestr(name, body)

    token, unit_id, _ = await _ctx(client, "report-partial-dst@example.com")
    res = await client.post(
        f"/families/{unit_id}/archive/import",
        files={"file": ("archive.zip", marked.getvalue(), "application/zip")},
        headers=_auth(token),
    )
    assert res.status_code == 200, res.text
    async with db.SessionLocal() as session:
        study = await session.scalar(
            select(DocumentCollection).where(DocumentCollection.family_id == uuid.UUID(unit_id))
        )
    documents = await _shared_documents(client, token, unit_id, str(study.member_id))
    share = await client.post(
        f"/families/{unit_id}/collections/{study.id}/share-links",
        json={"password_protect": False},
        headers=_auth(token),
    )
    with zipfile.ZipFile(io.BytesIO(await export(token, unit_id))) as again:
        (row,) = json.loads(again.read("data/collections.json"))
    if case == "whole":
        assert [d["display_name"] for d in documents] == ["Scan (3 files)"]
        assert share.status_code == 201, share.text
        assert row["files_left_out"] is False
    else:
        assert len(documents) == (2 if case == "damaged private file" else 3)
        assert all(d["display_name"] is None for d in documents)
        assert share.status_code in (404, 409), share.text
        assert row["files_left_out"] is True


@pytest.mark.asyncio
async def test_report_hereditary_drops_relative_name_but_owner_keeps_it(client):
    """The physician report drops the relative's name (third-party data minimisation)
    while keeping the relationship + condition; the authenticated owner view keeps it."""
    token, unit_id, self_id = await _ctx(client, "hered@example.com")
    # A blood relative (mother) with a hereditary condition.
    mom = await client.post(
        f"/families/{unit_id}/members",
        json={"display_name": "Maria Smith", "relationship_label": "Mother", "sex": "female"},
        headers=_auth(token),
    )
    mom_id = mom.json()["id"]
    await client.post(
        f"/families/{unit_id}/relationships",
        json={"from_member_id": mom_id, "to_member_id": self_id, "relation_type": "parent"},
        headers=_auth(token),
    )
    await client.post(
        f"/families/{unit_id}/records",
        json={
            "member_id": mom_id,
            "record_type": "condition",
            "title": "Breast cancer",
            "code_system": "icd10",
            "code": "C50",
            "is_hereditary": True,
        },
        headers=_auth(token),
    )

    # Authenticated owner view: name present.
    owner = (
        await client.get(
            f"/families/{unit_id}/members/{self_id}/hereditary-risk", headers=_auth(token)
        )
    ).json()
    assert any(i["relative_name"] == "Maria Smith" for i in owner)
    # The code lets the clients count one condition under two titles once.
    assert [(i["code_system"], i["code"]) for i in owner] == [("icd10", "C50")]

    # Physician report: relationship + condition kept, name dropped.
    link = (
        await mint_report_link(
            client,
            unit_id,
            self_id,
            {"sections": ["hereditary"], "password_protect": False},
            _auth(token),
        )
    ).json()
    report = (await report_content(client, _token(link["url"]))).json()
    items = report["hereditary"]
    assert items, "expected a hereditary item in the report"
    item = next(i for i in items if i["title"] == "Breast cancer")
    assert item["relative_name"] is None  # name dropped on egress
    assert item["code_system"] is None and item["code"] is None
    assert item["relation"]  # relationship retained (clinically useful)

    # A stored system outside the taxonomy reads as uncoded, as the records list reads it.
    async with db.SessionLocal() as session:
        await session.execute(
            update(MedicalRecord)
            .where(MedicalRecord.member_id == uuid.UUID(mom_id))
            .values(code_system="made-up")
        )
        await session.commit()
    path = f"/families/{unit_id}/members/{self_id}/hereditary-risk"
    (row,) = (await client.get(path, headers=_auth(token))).json()
    assert row["code_system"] is None and row["code"] is None
    # No relative name leaks anywhere in the section.
    assert all(i["relative_name"] is None for i in items)


@pytest.mark.asyncio
async def test_report_lists_the_shared_familys_hereditary_conditions(client):
    """The offline viewer builds the same section from an archive: `hereditaryRisk` in
    viewer/src/data/tree.ts reads the same example."""
    example = json.loads((FIXTURES / "hereditary_report_v1.json").read_text())
    token, unit_id, self_id = await _ctx(client, "hered-shared@example.com")
    ids = {example["subject"]: self_id}

    async def add(path: str, body: dict) -> str:
        made = await client.post(f"/families/{unit_id}/{path}", json=body, headers=_auth(token))
        assert made.status_code == 201, made.text
        return made.json()["id"]

    for m in example["members"]:
        if m["key"] not in ids:
            ids[m["key"]] = await add("members", {"display_name": m["key"], "sex": m["sex"]})
    for r in example["relationships"]:
        await add(
            "relationships",
            {
                "from_member_id": ids[r["from"]],
                "to_member_id": ids[r["to"]],
                "relation_type": r["type"],
                "half": r.get("half", False),
                "biological": r.get("biological", True),
                "link_shared_parents": False,
            },
        )
    for r in example["records"]:
        fields = {k: v for k, v in r.items() if k != "member"}
        body = {"record_type": "condition", "is_hereditary": True, **fields}
        await add("records", {"member_id": ids[r["member"]], **body})

    sections = {"sections": ["hereditary"], "password_protect": False}
    link = await mint_report_link(client, unit_id, self_id, sections, _auth(token))
    items = (await report_content(client, _token(link.json()["url"]))).json()["hereditary"]
    assert [{k: i[k] for k in example["expected"][0]} for i in items] == example["expected"]
    assert all(i["relative_name"] is None for i in items)


@pytest.mark.asyncio
async def test_unscoped_report_includes_all(client):
    token, unit_id, self_id = await _ctx(client, "reportall@example.com")
    await _record(client, token, unit_id, self_id, "Asthma")
    await _record(client, token, unit_id, self_id, "Eczema")
    link = (
        await mint_report_link(
            client,
            unit_id,
            self_id,
            {"sections": ["records"], "password_protect": False},
            _auth(token),
        )
    ).json()
    report = (await report_content(client, _token(link["url"]))).json()
    assert {"Asthma", "Eczema"} <= {r["title"] for r in report["records"]}


@pytest.mark.asyncio
async def test_report_triggers_section_surfaces_matching_pack(client):
    """The report's trigger/pattern-finder section includes the packs whose attack kinds the
    person actually logs — locked packs included so the clinician sees unlock progress — while
    a condition-scoped link (records/documents only) excludes it."""
    token, unit_id, self_id = await _ctx(client, "reporttrig@example.com")
    cond = await _record(client, token, unit_id, self_id, "Migraine")
    # A few migraine episodes — fewer than the pack's min_attacks (10) → the pack is "locked".
    now = datetime.datetime.now(tz=datetime.UTC)
    async with db.SessionLocal() as s:
        for i in range(3):
            await create_episode(
                s,
                family_id=uuid.UUID(unit_id),
                member_id=uuid.UUID(self_id),
                started_at=now - datetime.timedelta(days=i * 5),
                ended_at=None,
                kind="migraine",
                severity=6,
                principal=Principal.worker("test"),
            )
        await s.commit()

    link = (
        await mint_report_link(
            client,
            unit_id,
            self_id,
            {"sections": ["triggers"], "password_protect": False},
            _auth(token),
        )
    ).json()
    report = (await report_content(client, _token(link["url"]))).json()
    packs = report["triggers"]
    assert len(packs) == 1
    pack = packs[0]
    assert pack["pack"] == "migraine"
    assert pack["status"] == "locked"  # 3 < min_attacks (10)
    assert pack["attacks_logged"] == 3
    assert pack["attacks_needed"] == 10
    assert pack["disclaimer"]  # association-not-causation footnote carried through
    assert pack["findings"] == []  # no per-trigger results before the gate

    # A condition-scoped link is restricted to records/documents, so a triggers-only scope
    # has nothing left and is refused, never minted as an empty link.
    scoped = await mint_report_link(
        client,
        unit_id,
        self_id,
        {"sections": ["triggers"], "condition_ids": [cond], "password_protect": False},
        _auth(token),
    )
    assert scoped.status_code == 422, scoped.text
    assert scoped.json()["detail"]["code"] == "report_sections_empty"


@pytest.mark.asyncio
async def test_report_renders_med_change_before_after(client):
    """The interrupted-time-series (med-change) pack renders in the report as before/after,
    not odds ratios — a titration snapshot for the prescriber."""
    import json as _json

    from app.models.measurement import Measurement, MetricType
    from app.security.boundary import open_family_cipher

    token, unit_id, self_id = await _ctx(client, "reportmed@example.com")
    fid, mid = uuid.UUID(unit_id), uuid.UUID(self_id)
    change_day = datetime.datetime.now(tz=datetime.UTC).date() - datetime.timedelta(days=40)
    async with db.SessionLocal() as s:
        await create_episode(
            s,
            family_id=fid,
            member_id=mid,
            started_at=datetime.datetime.combine(change_day, datetime.time(9), tzinfo=datetime.UTC),
            ended_at=None,
            kind="dose_change",
            notes="Sertraline 50→100 mg",
            principal=Principal.worker("test"),
        )
        async with open_family_cipher(s, fid, Principal.worker("test"), reason="seed") as cipher:
            for off in range(-25, 26):
                if off == 0:
                    continue
                d = change_day + datetime.timedelta(days=off)
                m = Measurement(
                    family_id=fid,
                    member_id=mid,
                    metric_type=MetricType.other,
                    custom_metric="mood",
                    unit="",
                    measured_at=datetime.datetime.combine(
                        d, datetime.time(20), tzinfo=datetime.UTC
                    ),
                    value_ciphertext=b"",
                )
                s.add(m)
                await s.flush()
                m.value_ciphertext = cipher.encrypt_str(
                    _json.dumps({"value": 3.0 if off < 0 else 5.0, "value2": None}),
                    context=m.aad_context("value_ciphertext"),
                )
        await s.commit()

    link = (
        await mint_report_link(
            client,
            unit_id,
            self_id,
            {"sections": ["triggers"], "password_protect": False},
            _auth(token),
        )
    ).json()
    report = (await report_content(client, _token(link["url"]))).json()
    med = next(p for p in report["triggers"] if p["pack"] == "med_change")
    assert med["mode"] == "interrupted_time_series"
    assert med["change_label"] == "Sertraline 50→100 mg"
    mood = next(f for f in med["findings"] if f["feature"] == "mood")
    assert mood["before"] == 3.0 and mood["after"] == 5.0 and mood["delta"] == 2.0


@pytest.mark.asyncio
async def test_report_enriches_allergy_details_and_medication_kind(client):
    """The report decrypts allergy reaction/severity and tags real medications (kind +
    route + prescriber) distinctly from supplements."""
    token, unit_id, self_id = await _ctx(client, "reportrich@example.com")
    ra = await client.post(
        f"/families/{unit_id}/records",
        json={
            "member_id": self_id,
            "record_type": "allergy",
            "title": "Penicillin",
            "occurred_on": "2020-01-01",
            "details": {"reaction": "Rash", "severity": "severe"},
        },
        headers=_auth(token),
    )
    assert ra.status_code == 201, ra.text
    rm = await client.post(
        f"/families/{unit_id}/supplements",
        json={
            "member_id": self_id,
            "kind": "medication",
            "name": "Amoxicillin",
            "frequency": "daily",
            "route": "oral",
            "prescriber": "Dr Smith",
        },
        headers=_auth(token),
    )
    assert rm.status_code == 201, rm.text
    link = (
        await mint_report_link(
            client,
            unit_id,
            self_id,
            {"expires_in_days": 7, "password_protect": False},
            _auth(token),
        )
    ).json()
    report = (await report_content(client, _token(link["url"]))).json()

    allergy = next(x for x in report["records"] if x["record_type"] == "allergy")
    assert allergy["details"]["reaction"] == "Rash"
    assert allergy["details"]["severity"] == "severe"

    med = next(x for x in report["supplements"] if x["kind"] == "medication")
    assert med["name"] == "Amoxicillin"
    assert med["route"] == "oral"
    assert med["prescriber"] == "Dr Smith"
