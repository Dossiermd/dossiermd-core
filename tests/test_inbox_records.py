# tests/test_inbox_records.py
"""Email in → records: appointments typed in, insurance claims /
medical expenses and medications filed atomically with the documents."""

from __future__ import annotations

import datetime
import io
import re
import uuid
import zipfile
from email.message import EmailMessage
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError
from sqlalchemy import event, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import ORMExecuteState, Session

import app.db as _db
from app.audit.log import AUDIT_FIXED_REASON
from app.models.audit import AuditAction, AuditLog
from app.models.document import Document
from app.models.feature_flag import FeatureFlag
from app.models.inbound_mail import InboundStatus
from app.models.insurance import InsuranceClaim, MedicalExpense
from app.models.supplement import Supplement, SupplementSpan
from app.schemas.inbound_mail import (
    InboxFileClaim,
    InboxFileExpense,
    InboxFileMedication,
    InboxFileNewAppointment,
    InboxFileRequest,
    InboxFileResult,
)
from app.services.supplement import CurrentPeriodConflict
from tests.inbound_mail_fixtures import forward_with_text_attachment, ics_text
from tests.inbound_mail_helpers import (
    LAB_TEXT,
    add_person,
    auth,
    deliver,
    drain,
    items,
    only_item,
    register,
)
from tests.test_inbox_filing import SENDER, _detail, _documents, _events, _file
from tests.test_inbox_filing import _ready as _filing_ready


def test_record_lists_default_empty():
    req = InboxFileRequest(member_id=uuid.uuid4())
    assert (req.new_appointments, req.claims, req.expenses, req.medications) == ([], [], [], [])
    assert req.has_records() is False
    # A proposal entry (`appointments`) is not a record: a request holding only a skipped one
    # adds none.
    skipped = InboxFileRequest(
        member_id=uuid.uuid4(), appointments=[{"proposal_id": "p1", "action": "skip"}]
    )
    assert skipped.has_records() is False


@pytest.mark.parametrize(
    "field, entry",
    [
        ("new_appointments", {"date": "2026-11-12", "title": "Dentist"}),
        ("claims", {"create": {}}),
        ("expenses", {"create": {"expense_date": "2026-10-01", "amount": 1}}),
        (
            "medications",
            {
                "create": {
                    "member_id": str(uuid.uuid4()),
                    "kind": "medication",
                    "name": "Amoxicillin",
                }
            },
        ),
    ],
)
def test_each_record_list_takes_ten_entries_not_eleven(field, entry):
    req = InboxFileRequest(member_id=uuid.uuid4(), **{field: [entry] * 10})
    assert len(getattr(req, field)) == 10 and req.has_records() is True
    with pytest.raises(ValidationError) as refused:
        InboxFileRequest(member_id=uuid.uuid4(), **{field: [entry] * 11})
    [error] = refused.value.errors()
    assert (error["type"], error["loc"]) == ("too_long", (field,))


def test_entry_needs_exactly_one_of_create_or_update():
    InboxFileClaim(create={})  # a new claim with defaults
    InboxFileClaim(claim_id=uuid.uuid4(), update={"status": "paid"})
    for bad in (
        {},  # neither
        {"create": {}, "update": {}},  # both
        {"claim_id": str(uuid.uuid4()), "create": {}},  # id with a create
        {"update": {"status": "paid"}},  # update without an id
    ):
        with pytest.raises(ValidationError):
            InboxFileClaim(**bad)
    with pytest.raises(ValidationError):
        InboxFileExpense(create={"amount": 1})  # MedicalExpenseCreate needs expense_date
    with pytest.raises(ValidationError):
        InboxFileMedication(supplement_id=uuid.uuid4())


@pytest.mark.parametrize(
    "model, entry",
    [
        (InboxFileClaim, {"create": {}}),
        (InboxFileExpense, {"create": {"expense_date": "2026-10-01", "amount": 1}}),
    ],
)
def test_a_linked_file_can_name_a_deeply_nested_part(model, entry):
    # A part id is a dotted MIME path (up to 32 levels, in up to 3 containers), so a valid one
    # can run long: the API caps `file` at 512, not 64.
    part = ".".join(["1"] * 50) + "0"
    assert len(part) == 100
    assert model(file=part, **entry).file == part
    with pytest.raises(ValidationError):
        model(file="1" * 513, **entry)


def test_new_appointment_time_is_strict():
    InboxFileNewAppointment(date="2026-11-12", time="09:30", title="Dentist")
    with pytest.raises(ValidationError):
        InboxFileNewAppointment(date="2026-11-12", time="25:00", title="Dentist")
    with pytest.raises(ValidationError):
        InboxFileNewAppointment(date="2026-11-12", title="")


def test_result_echo_lists_default_empty():
    out = InboxFileResult(collection_id=None, document_ids=[], event_ids=[])
    assert (out.claim_ids, out.expense_ids, out.supplement_ids) == ([], [], [])


# --- filing applies the records ----------------------------------------------------


async def _part_id(client, ctx, msg) -> str:
    detail = await _detail(client, ctx, msg)
    return next(p["part_id"] for p in detail["parts"] if p["kind"] == "attachment")


async def _rows(model):
    async with _db.SessionLocal() as session:
        return list((await session.execute(select(model))).scalars())


async def _set_flag(key: str, enabled: bool) -> None:
    async with _db.SessionLocal() as session:
        flag = await session.scalar(select(FeatureFlag).where(FeatureFlag.key == key))
        if flag is None:
            flag = FeatureFlag(key=key, description=key)
            session.add(flag)
        flag.default_enabled, flag.rules = enabled, {}
        await session.commit()


async def _flag_off(key: str) -> None:
    await _set_flag(key, False)


async def _ready(client, monkeypatch, email: str, raw: bytes | None = None):
    """test_inbox_filing's `_ready`, with `insurance` switched on first: the target-family policy
    takes a missing flag row at its registered default, and `insurance` ships off, while these
    suites exercise the records."""
    await _set_flag("insurance", True)
    return await _filing_ready(client, monkeypatch, email, raw)


async def _still_ready(ctx) -> None:
    assert (await only_item(ctx.user_id)).status == InboundStatus.ready


async def _created(client, token: str, path: str, body: dict) -> str:
    resp = await client.post(path, json=body, headers=auth(token))
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def _substitute(value, names: dict[str, str]):
    """Swap a parametrized body's placeholder strings for this test's real ids."""
    if isinstance(value, dict):
        return {k: _substitute(v, names) for k, v in value.items()}
    if isinstance(value, list):
        return [_substitute(v, names) for v in value]
    return names.get(value, value) if isinstance(value, str) else value


def _no_blob_writes(monkeypatch) -> None:
    """SQL rollback cannot undo a blob-store write, so a refusal must come before any
    document is stored. The default `db` backend can't show that: a refusal after storing still
    leaves no Document row once the transaction rolls back. This store fails the test on the
    write itself."""
    from app.services import documents
    from app.services.blobstore import BlobStore

    class NoWrites(BlobStore):
        backend = "fs"

        async def put(self, ref, data):
            pytest.fail("a document blob was written before the filing was refused")

        async def get(self, ref):
            pytest.fail("unexpected blob read")

        async def delete(self, ref):
            pytest.fail("unexpected blob delete")

        async def list_refs(self, prefix):
            pytest.fail("unexpected blob listing")

    monkeypatch.setattr(documents, "get_blob_store", NoWrites)


@pytest.mark.asyncio
async def test_can_add_lists_what_the_server_accepts(client, monkeypatch):
    ctx, msg = await _ready(client, monkeypatch, "rec-can-add@example.com")
    assert (await _detail(client, ctx, msg))["can_add"] == [
        "appointment",
        "claim",
        "expense",
        "medication",
    ]
    await _flag_off("insurance")
    assert (await _detail(client, ctx, msg))["can_add"] == ["appointment", "medication"]
    await _flag_off("medications")
    assert (await _detail(client, ctx, msg))["can_add"] == ["appointment"]


@pytest.mark.asyncio
async def test_can_add_is_empty_for_a_private_or_held_item(client, monkeypatch):
    ctx, msg = await _ready(
        client,
        monkeypatch,
        "rec-can-add-private@example.com",
        forward_with_text_attachment(sender=SENDER, subject="#private", text=LAB_TEXT),
    )
    assert msg.is_private
    assert (await _detail(client, ctx, msg))["can_add"] == []
    # The item's own privacy refuses records too, not only the request's `private`.
    resp = await _file(
        client, ctx, msg, new_appointments=[{"date": "2026-11-12", "title": "Dentist"}]
    )
    assert (resp.status_code, resp.json()["detail"]) == (
        422,
        "A private item can't add or change records.",
    )
    await _still_ready(ctx)

    await deliver(forward_with_text_attachment(sender="x@elsewhere.example", text="x"), ctx.address)
    await drain()
    held = (await items(ctx.user_id))[-1]
    assert held.status == InboundStatus.held
    assert (await _detail(client, ctx, held))["can_add"] == []


@pytest.mark.asyncio
async def test_new_claim_links_the_attachment_and_new_expense_links_the_email(client, monkeypatch):
    ctx, msg = await _ready(client, monkeypatch, "rec-new-ins@example.com")
    part = await _part_id(client, ctx, msg)
    resp = await _file(
        client,
        ctx,
        msg,
        claims=[{"file": part, "create": {"provider": "City Hospital", "billed_amount": 240}}],
        expenses=[
            {
                "file": "email",
                "create": {
                    "expense_date": "2026-10-01",
                    "amount": 12.5,
                    "category": "prescription",
                },
            }
        ],
    )
    assert resp.status_code == 200, resp.text
    out = resp.json()
    email_doc, attachment = await _documents(out["document_ids"])
    (claim,) = await _rows(InsuranceClaim)
    (expense,) = await _rows(MedicalExpense)
    assert out["claim_ids"] == [str(claim.id)] and out["expense_ids"] == [str(expense.id)]
    assert claim.document_id == attachment.id and expense.document_id == email_doc.id
    assert str(claim.member_id) == ctx.self_id == str(expense.member_id)
    listed = await client.get(f"/families/{ctx.unit_id}/insurance-claims", headers=auth(ctx.token))
    assert listed.json()[0]["provider"] == "City Hospital"
    assert listed.json()[0]["status"] == "submitted"


@pytest.mark.asyncio
async def test_update_replaces_the_link_and_null_file_keeps_it(client, monkeypatch):
    ctx, msg = await _ready(client, monkeypatch, "rec-upd-claim@example.com")
    claim = (
        await client.post(
            f"/families/{ctx.unit_id}/insurance-claims",
            json={"member_id": ctx.self_id, "provider": "City Hospital"},
            headers=auth(ctx.token),
        )
    ).json()
    part = await _part_id(client, ctx, msg)
    resp = await _file(
        client,
        ctx,
        msg,
        claims=[
            {
                "claim_id": claim["id"],
                "file": part,
                "update": {"status": "paid", "insurer_paid": 200},
            }
        ],
    )
    assert resp.status_code == 200, resp.text
    _email, attachment = await _documents(resp.json()["document_ids"])
    (row,) = await _rows(InsuranceClaim)
    assert (row.status, row.document_id) == ("paid", attachment.id)
    got = (
        await client.get(f"/families/{ctx.unit_id}/insurance-claims", headers=auth(ctx.token))
    ).json()
    assert got[0]["insurer_paid"] == 200 and got[0]["provider"] == "City Hospital"

    # A second email updating the same claim with file=null keeps the attachment link.
    # (A second item for the SAME login: `_ready` would register the account again.)
    await deliver(
        forward_with_text_attachment(sender=SENDER, filename="results.txt", text=LAB_TEXT),
        ctx.address,
    )
    await drain()
    ctx2_msg = (await items(ctx.user_id))[-1]
    resp = await _file(
        client,
        ctx,
        ctx2_msg,
        keep_email=False,
        parts=[{"part_id": await _part_id(client, ctx, ctx2_msg), "include": False}],
        claims=[{"claim_id": claim["id"], "update": {"status": "closed"}}],
    )
    assert resp.status_code == 200, resp.text
    (row,) = await _rows(InsuranceClaim)
    assert (row.status, row.document_id) == ("closed", attachment.id)


@pytest.mark.asyncio
async def test_expense_update_links_the_email(client, monkeypatch):
    ctx, msg = await _ready(client, monkeypatch, "rec-upd-expense@example.com")
    expense = await _created(
        client,
        ctx.token,
        f"/families/{ctx.unit_id}/medical-expenses",
        {
            "member_id": ctx.self_id,
            "expense_date": "2026-10-01",
            "amount": 40,
            "paid_to": "Pharmacy",
        },
    )
    resp = await _file(
        client,
        ctx,
        msg,
        expenses=[{"expense_id": expense, "file": "email", "update": {"reimbursed_amount": 30}}],
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["expense_ids"] == [expense]
    email_doc, _attachment = await _documents(resp.json()["document_ids"])
    (row,) = await _rows(MedicalExpense)
    assert row.document_id == email_doc.id
    [got] = (
        await client.get(f"/families/{ctx.unit_id}/medical-expenses", headers=auth(ctx.token))
    ).json()
    assert (got["reimbursed_amount"], got["amount"], got["paid_to"]) == (30, 40, "Pharmacy")


@pytest.mark.asyncio
async def test_a_zip_part_links_its_first_stored_document(client, monkeypatch):
    raw = EmailMessage()
    raw["From"] = SENDER
    raw["Message-ID"] = "<rec-zip@example.com>"
    raw.set_content("Receipts")
    archive_bytes = io.BytesIO()
    with zipfile.ZipFile(archive_bytes, "w") as archive:
        archive.writestr("receipt-1.txt", "Paid 12.50")
        archive.writestr("receipt-2.txt", "Paid 3.00")
    raw.add_attachment(
        archive_bytes.getvalue(), maintype="application", subtype="zip", filename="receipts.zip"
    )
    ctx, msg = await _ready(client, monkeypatch, "rec-zip@example.com", raw.as_bytes())
    part = await _part_id(client, ctx, msg)
    resp = await _file(
        client,
        ctx,
        msg,
        keep_email=False,
        expenses=[{"file": part, "create": {"expense_date": "2026-10-01", "amount": 12.5}}],
    )
    assert resp.status_code == 200, resp.text
    first, second = await _documents(resp.json()["document_ids"])
    assert (first.filename, second.filename) == ("receipt-1.txt", "receipt-2.txt")
    (expense,) = await _rows(MedicalExpense)
    assert expense.document_id == first.id  # A ZIP part links its FIRST stored document


@pytest.mark.asyncio
async def test_a_linked_part_that_prepares_no_file_is_refused_before_storing(client, monkeypatch):
    from app.services.inbound_mail import filing

    ctx, msg = await _ready(client, monkeypatch, "rec-no-file@example.com")
    part = await _part_id(client, ctx, msg)
    prepare = filing._prepare

    # Today every kept part prepares at least one file (an archive with nothing storable is
    # refused outright), so simulate one that prepares none: the phase-2 recheck.
    async def prepares_none_for_the_linked_part(by_id, chosen, **kwargs):
        return [f for f in await prepare(by_id, chosen, **kwargs) if f[2] != part]

    monkeypatch.setattr(filing, "_prepare", prepares_none_for_the_linked_part)
    _no_blob_writes(monkeypatch)
    resp = await _file(client, ctx, msg, claims=[{"file": part, "create": {}}])
    assert (resp.status_code, resp.json()["detail"]) == (422, "That file isn't being filed.")
    await _still_ready(ctx)
    assert await _rows(Document) == [] and await _rows(InsuranceClaim) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body, status, detail",
    [
        (
            {"private": True, "new_appointments": [{"date": "2026-11-12", "title": "Dentist"}]},
            422,
            "A private item can't add or change records.",
        ),
        ({"claims": [{"create": {"member_id": "OTHER"}}]}, 422, "That record is for someone else."),
        (
            {"claims": [{"create": {"document_id": "DOC"}}]},
            422,
            "Link the file with file, not document_id.",
        ),
        (
            {
                "medications": [
                    {"create": {"member_id": "OTHER", "kind": "medication", "name": "Amoxicillin"}}
                ]
            },
            422,
            "That record is for someone else.",
        ),
        # An update may not carry member_id or document_id at all: under exclude_unset an
        # explicit null would move the record or unlink its file.
        (
            {"claims": [{"claim_id": "CLAIM", "update": {"member_id": "OTHER"}}]},
            422,
            "That record is for someone else.",
        ),
        (
            {"claims": [{"claim_id": "CLAIM", "update": {"member_id": None}}]},
            422,
            "That record is for someone else.",
        ),
        (
            {"claims": [{"claim_id": "CLAIM", "update": {"document_id": "DOC"}}]},
            422,
            "Link the file with file, not document_id.",
        ),
        (
            {"claims": [{"claim_id": "CLAIM", "update": {"document_id": None}}]},
            422,
            "Link the file with file, not document_id.",
        ),
        (
            {"expenses": [{"expense_id": "EXPENSE", "update": {"document_id": "DOC"}}]},
            422,
            "Link the file with file, not document_id.",
        ),
        (
            {"expenses": [{"expense_id": "EXPENSE", "update": {"document_id": None}}]},
            422,
            "Link the file with file, not document_id.",
        ),
        ({"claims": [{"claim_id": "CLAIM", "update": {}}]}, 422, "Nothing to change"),
        (
            {
                "claims": [
                    {"claim_id": "CLAIM", "update": {"status": "paid"}},
                    {"claim_id": "CLAIM", "update": {"status": "denied"}},
                ]
            },
            422,
            "That record is listed twice.",
        ),
        (
            {
                "keep_email": False,
                "expenses": [
                    {"file": "email", "create": {"expense_date": "2026-10-01", "amount": 1}}
                ],
            },
            422,
            "That file isn't being filed.",
        ),
        ({"claims": [{"file": "9.9", "create": {}}]}, 422, "That file isn't being filed."),
        (
            {
                "medications": [
                    {"create": {"member_id": "SELF", "kind": "supplement", "name": "D3"}}
                ]
            },
            422,
            "Only medications can be added here.",
        ),
        (
            {"claims": [{"claim_id": "FOREIGN", "update": {"status": "paid"}}]},
            409,
            "That claim no longer exists",
        ),
        (
            {"claims": [{"create": {"policy_id": "FOREIGN_POLICY"}}]},
            409,
            "That policy no longer exists",
        ),
        # The suite also pins every other row, and another person's / a deleted target
        # .
        (
            {"claims": [{"claim_id": "OTHER_CLAIM", "update": {"status": "paid"}}]},
            409,
            "That claim no longer exists",
        ),
        (
            {"claims": [{"claim_id": "GONE", "update": {"status": "paid"}}]},
            409,
            "That claim no longer exists",
        ),
        (  # Both gone: the target's 409 wins over the reference's.
            {"claims": [{"claim_id": "GONE", "update": {"policy_id": "FOREIGN_POLICY"}}]},
            409,
            "That claim no longer exists",
        ),
        (
            {"expenses": [{"expense_id": "FOREIGN_EXPENSE", "update": {"amount": 5}}]},
            409,
            "That expense no longer exists",
        ),
        (
            {
                "expenses": [
                    {"create": {"expense_date": "2026-10-01", "amount": 1, "claim_id": "FOREIGN"}}
                ]
            },
            409,
            "That claim no longer exists",
        ),
        (
            {"medications": [{"supplement_id": "OTHER_MED", "update": {"dose": 2}}]},
            409,
            "That medication no longer exists",
        ),
        (
            {"medications": [{"supplement_id": "OWN_SUPPLEMENT", "update": {"dose": 2}}]},
            409,
            "That medication no longer exists",
        ),
        # One Keep private per filing: the Inbox never adds or changes a
        # private medication, and an update may not carry the key at all, either way.
        (
            {
                "medications": [
                    {
                        "create": {
                            "member_id": "SELF",
                            "kind": "medication",
                            "name": "PrEP",
                            "exclude_from_processing": True,
                        }
                    }
                ]
            },
            422,
            "A private medication can't be added or changed from the Inbox.",
        ),
        (
            {
                "medications": [
                    {"supplement_id": "MED", "update": {"exclude_from_processing": True}}
                ]
            },
            422,
            "A private medication can't be added or changed from the Inbox.",
        ),
        (
            {
                "medications": [
                    {"supplement_id": "MED", "update": {"exclude_from_processing": False}}
                ]
            },
            422,
            "A private medication can't be added or changed from the Inbox.",
        ),
        (
            {"medications": [{"supplement_id": "PRIVATE_MED", "update": {"dose": 2}}]},
            422,
            "A private medication can't be added or changed from the Inbox.",
        ),
    ],
)
async def test_refusals_write_nothing(client, monkeypatch, body, status, detail):
    ctx, msg = await _ready(client, monkeypatch, "rec-refusals@example.com")
    here = f"/families/{ctx.unit_id}"
    other = await add_person(client, ctx.token, ctx.unit_id, "Robin")
    foreign_token, foreign_unit, _foreign_self, _foreign_user = await register(
        client, "rec-foreign@example.com"
    )
    there = f"/families/{foreign_unit}"
    names = {
        "SELF": ctx.self_id,
        "OTHER": other,
        "DOC": str(uuid.uuid4()),  # the 422 fires before any lookup
        "GONE": str(uuid.uuid4()),  # deleted, or never there: one answer for both
        "CLAIM": await _created(
            client,
            ctx.token,
            f"{here}/insurance-claims",
            {"member_id": ctx.self_id, "provider": "City Hospital"},
        ),
        "OTHER_CLAIM": await _created(
            client, ctx.token, f"{here}/insurance-claims", {"member_id": other, "provider": "GP"}
        ),
        "EXPENSE": await _created(
            client,
            ctx.token,
            f"{here}/medical-expenses",
            {"member_id": ctx.self_id, "expense_date": "2026-10-01", "amount": 4},
        ),
        "OTHER_MED": await _created(
            client,
            ctx.token,
            f"{here}/supplements",
            {"member_id": other, "kind": "medication", "name": "Metformin"},
        ),
        "OWN_SUPPLEMENT": await _created(
            client,
            ctx.token,
            f"{here}/supplements",
            {"member_id": ctx.self_id, "kind": "supplement", "name": "Vitamin D"},
        ),
        "MED": await _created(
            client,
            ctx.token,
            f"{here}/supplements",
            {"member_id": ctx.self_id, "kind": "medication", "name": "Metformin"},
        ),
        "PRIVATE_MED": await _created(
            client,
            ctx.token,
            f"{here}/supplements",
            {
                "member_id": ctx.self_id,
                "kind": "medication",
                "name": "PrEP",
                "exclude_from_processing": True,
            },
        ),
        "FOREIGN": await _created(
            client, foreign_token, f"{there}/insurance-claims", {"provider": "Elsewhere"}
        ),
        "FOREIGN_POLICY": await _created(
            client, foreign_token, f"{there}/insurance-policies", {"insurer": "Elsewhere Mutual"}
        ),
        "FOREIGN_EXPENSE": await _created(
            client,
            foreign_token,
            f"{there}/medical-expenses",
            {"expense_date": "2026-10-01", "amount": 9},
        ),
    }
    models = (Document, InsuranceClaim, MedicalExpense, Supplement)
    before = {model: len(await _rows(model)) for model in models}
    _no_blob_writes(monkeypatch)
    resp = await _file(client, ctx, msg, **_substitute(body, names))
    assert (resp.status_code, resp.json()["detail"]) == (status, detail)
    await _still_ready(ctx)
    assert {model: len(await _rows(model)) for model in models} == before


@pytest.mark.asyncio
async def test_insurance_and_medication_flags_gate_filing(client, monkeypatch):
    ctx, msg = await _ready(client, monkeypatch, "rec-flags@example.com")
    await _flag_off("insurance")
    resp = await _file(client, ctx, msg, claims=[{"create": {}}])
    assert (resp.status_code, resp.json()["detail"]) == (422, "Insurance isn't available.")
    await _flag_off("medications")
    resp = await _file(
        client,
        ctx,
        msg,
        medications=[
            {"create": {"member_id": ctx.self_id, "kind": "medication", "name": "Amoxicillin"}}
        ],
    )
    assert (resp.status_code, resp.json()["detail"]) == (422, "Medications aren't available.")
    await _still_ready(ctx)


@pytest.mark.asyncio
async def test_new_medication_and_dose_change(client, monkeypatch):
    ctx, msg = await _ready(client, monkeypatch, "rec-meds@example.com")
    existing = (
        await client.post(
            f"/families/{ctx.unit_id}/supplements",
            json={
                "member_id": ctx.self_id,
                "kind": "medication",
                "name": "Metformin",
                "dose": 500,
                "dose_unit": "mg",
            },
            headers=auth(ctx.token),
        )
    ).json()
    resp = await _file(
        client,
        ctx,
        msg,
        keep_email=False,
        medications=[
            {
                "create": {
                    "member_id": ctx.self_id,
                    "kind": "medication",
                    "name": "Amoxicillin",
                    "dose": 500,
                    "dose_unit": "mg",
                    "frequency": "thrice_daily",
                }
            },
            {"supplement_id": existing["id"], "update": {"dose": 1000}},
        ],
    )
    assert resp.status_code == 200, resp.text
    assert len(resp.json()["supplement_ids"]) == 2
    meds = (
        await client.get(
            f"/families/{ctx.unit_id}/supplements?member_id={ctx.self_id}&kind=medication",
            headers=auth(ctx.token),
        )
    ).json()
    by_name = {m["name"]: m for m in meds}
    assert by_name["Metformin"]["dose"] == 1000
    assert by_name["Amoxicillin"]["frequency"] == "thrice_daily"


@pytest.mark.asyncio
async def test_new_medication_starts_on_the_account_day(client, monkeypatch):
    ctx, msg = await _ready(client, monkeypatch, "rec-med-day@example.com")
    # A zone whose date differs from UTC's right now, whatever the time of day.
    now = datetime.datetime.now(datetime.UTC)
    zone, day = next(
        (z, d)
        for z in ("Pacific/Kiritimati", "Etc/GMT+12")
        if (d := now.astimezone(ZoneInfo(z)).date()) != now.date()
    )
    r = await client.patch("/me", headers=auth(ctx.token), json={"timezone": zone})
    assert r.status_code == 200, r.text
    med = {"member_id": ctx.self_id, "kind": "medication", "name": "Amoxicillin"}
    resp = await _file(client, ctx, msg, keep_email=False, medications=[{"create": med}])
    assert resp.status_code == 200, resp.text
    (stored,) = (
        await client.get(
            f"/families/{ctx.unit_id}/supplements?member_id={ctx.self_id}&kind=medication",
            headers=auth(ctx.token),
        )
    ).json()
    assert stored["started_on"] == day.isoformat()


@pytest.mark.asyncio
@pytest.mark.parametrize("sent", [{"exclude_from_processing": False}, {}], ids=["false", "omitted"])
async def test_a_medication_the_inbox_adds_is_not_private(client, monkeypatch, sent):
    # Only an explicit `true` is refused; false or omitted adds it as before.
    ctx, msg = await _ready(client, monkeypatch, "rec-med-not-private@example.com")
    create = {"member_id": ctx.self_id, "kind": "medication", "name": "Amoxicillin", **sent}
    resp = await _file(client, ctx, msg, medications=[{"create": create}])
    assert resp.status_code == 200, resp.text
    (stored,) = await _rows(Supplement)
    assert stored.exclude_from_processing is False


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["create", "update"])
async def test_filing_never_carries_supply(client, monkeypatch, action):
    # Supply tracking starts with the person's own count, never from an email.
    ctx, msg = await _ready(client, monkeypatch, f"rec-med-supply-{action}@example.com")
    supply = {"unit": "tablet", "per_dose": 1, "on_hand": 30}
    if action == "create":
        med = {
            "create": {
                "member_id": ctx.self_id,
                "kind": "medication",
                "name": "Amoxicillin",
                "supply": supply,
            }
        }
    else:
        existing = await _created(
            client,
            ctx.token,
            f"/families/{ctx.unit_id}/supplements",
            {"member_id": ctx.self_id, "kind": "medication", "name": "Metformin"},
        )
        med = {"supplement_id": existing, "update": {"supply": supply}}
    resp = await _file(client, ctx, msg, medications=[med])
    assert resp.status_code == 422, resp.text
    await _still_ready(ctx)
    assert all(not row.tracks_supply for row in await _rows(Supplement))
    assert await _rows(Document) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["create", "update"])
async def test_filing_refuses_a_medication_that_ends_before_it_starts(client, monkeypatch, action):
    ctx, msg = await _ready(client, monkeypatch, f"rec-med-reversed-{action}@example.com")
    med = {
        "member_id": ctx.self_id,
        "kind": "medication",
        "name": "Amoxicillin",
        "is_course": True,
        "started_on": "2026-10-10",
    }
    if action == "create":
        sent = {"create": {**med, "ended_on": "2026-10-09"}}
    else:
        path = f"/families/{ctx.unit_id}/supplements"
        existing = await _created(client, ctx.token, path, {**med, "ended_on": "2026-10-16"})
        sent = {"supplement_id": existing, "update": {"ended_on": "2026-10-09"}}
    resp = await _file(client, ctx, msg, medications=[sent])
    assert resp.status_code == 422, resp.text
    assert resp.json()["detail"] == "The end date can't be before the start date."
    await _still_ready(ctx)
    stored = [row.ended_on for row in await _rows(Supplement)]
    assert stored == ([] if action == "create" else [datetime.date(2026, 10, 16)])
    assert await _rows(Document) == []


@pytest.mark.asyncio
async def test_a_refused_medication_stores_no_document(client, monkeypatch):
    ctx, msg = await _ready(client, monkeypatch, "rec-med-refused@example.com")
    _no_blob_writes(monkeypatch)
    resp = await _file(
        client,
        ctx,
        msg,
        medications=[
            {
                "create": {
                    "member_id": ctx.self_id,
                    "kind": "medication",
                    "name": "Amoxicillin",
                    "frequency": "daily",
                    "reminder_times": ["25:00"],
                }
            }
        ],
    )
    assert resp.status_code == 422, resp.text
    # A string is filing's own mapping of the service's refusal (phase 3); request validation
    # answers a list before filing starts, which would leave this test proving nothing.
    assert isinstance(resp.json()["detail"], str)
    await _still_ready(ctx)
    async with _db.SessionLocal() as session:
        assert (await session.execute(select(Document))).scalars().all() == []


@pytest.mark.asyncio
async def test_a_medication_change_no_period_can_take_is_409(client, monkeypatch):
    # update_supplement refuses a date edit it can't pin to one period (CurrentPeriodConflict);
    # filing answers 409 with the service's own sentence, before any document is stored.
    ctx, msg = await _ready(client, monkeypatch, "rec-med-period@example.com")
    med = await _created(
        client,
        ctx.token,
        f"/families/{ctx.unit_id}/supplements",
        {
            "member_id": ctx.self_id,
            "kind": "medication",
            "name": "Metformin",
            "started_on": "2026-09-01",
        },
    )
    async with _db.SessionLocal() as session:  # a second open period: which one is current?
        session.add(
            SupplementSpan(
                family_id=uuid.UUID(ctx.unit_id),
                supplement_id=uuid.UUID(med),
                member_id=uuid.UUID(ctx.self_id),
                started_on=datetime.date(2026, 9, 15),
            )
        )
        await session.commit()
    _no_blob_writes(monkeypatch)
    resp = await _file(
        client,
        ctx,
        msg,
        medications=[{"supplement_id": med, "update": {"started_on": "2026-08-01"}}],
    )
    assert (resp.status_code, resp.json()["detail"]) == (409, str(CurrentPeriodConflict()))
    await _still_ready(ctx)
    assert await _rows(Document) == []
    (stored,) = await _rows(Supplement)
    assert stored.started_on == datetime.date(2026, 9, 1)


@pytest.mark.asyncio
async def test_a_new_claim_with_no_file_links_nothing(client, monkeypatch):
    ctx, msg = await _ready(client, monkeypatch, "rec-claim-no-file@example.com")
    resp = await _file(client, ctx, msg, claims=[{"file": None, "create": {"provider": "GP"}}])
    assert resp.status_code == 200, resp.text
    assert len(resp.json()["document_ids"]) == 2  # the email and its attachment, unlinked
    (claim,) = await _rows(InsuranceClaim)
    assert claim.document_id is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "entries, table",
    [
        ({"claims": [{"create": {"policy_id": "POLICY"}}]}, "insurance_policies"),
        (
            {
                "expenses": [
                    {"create": {"expense_date": "2026-10-01", "amount": 1, "claim_id": "CLAIM"}}
                ]
            },
            "insurance_claims",
        ),
    ],
)
async def test_filing_holds_a_referenced_policy_or_claim_for_key_share(
    client, monkeypatch, entries, table
):
    # A policy/claim reference is checked before anything is stored and held FOR KEY SHARE,
    # so a concurrent DELETE waits for the filing's commit instead of turning its INSERT into an
    # FK violation (a 500 after the blob writes). SQLite has no row locks, so this pins the
    # statement Postgres runs; tests/test_inbound_pg.py races the real lock.
    ctx, msg = await _ready(client, monkeypatch, "rec-key-share@example.com")
    here = f"/families/{ctx.unit_id}"
    names = {
        "POLICY": await _created(client, ctx.token, f"{here}/insurance-policies", {"insurer": "M"}),
        "CLAIM": await _created(client, ctx.token, f"{here}/insurance-claims", {"provider": "GP"}),
    }
    statements: list[str] = []

    def capture(state: ORMExecuteState) -> None:
        if state.is_select and any(m.local_table.name == table for m in state.all_mappers):
            statements.append(str(state.statement.compile(dialect=postgresql.dialect())))

    event.listen(Session, "do_orm_execute", capture)
    try:
        resp = await _file(client, ctx, msg, **_substitute(entries, names))
    finally:
        event.remove(Session, "do_orm_execute", capture)
    assert resp.status_code == 200, resp.text
    [sql] = statements
    assert sql.endswith("FOR KEY SHARE") and f"{table}.family_id = " in sql


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "entries, locked",
    [
        # An update re-sending its target's own policy (a claim's or an expense's) or claim
        # (an expense's), as an editor's whole form does, holds nothing...
        (
            {
                "claims": [
                    {
                        "claim_id": "CLAIM",
                        "file": "email",
                        "update": {"policy_id": "POLICY", "status": "paid", "insurer_paid": 200},
                    }
                ]
            },
            [],
        ),
        (
            {
                "expenses": [
                    {
                        "expense_id": "EXPENSE",
                        "file": "email",
                        "update": {"policy_id": "POLICY", "claim_id": "CLAIM", "amount": 5},
                    }
                ]
            },
            [],
        ),
        # ...while one it changes is held as a create's is.
        ({"claims": [{"claim_id": "CLAIM", "update": {"policy_id": "POLICY_2"}}]}, ["POLICY_2"]),
        (
            {
                "expenses": [
                    {
                        "expense_id": "EXPENSE",
                        "update": {"policy_id": "POLICY_2", "claim_id": "CLAIM"},
                    }
                ]
            },
            ["POLICY_2"],
        ),
        (
            {
                "expenses": [
                    {
                        "expense_id": "EXPENSE",
                        "update": {"policy_id": "POLICY", "claim_id": "CLAIM_2"},
                    }
                ]
            },
            ["CLAIM_2"],
        ),
    ],
)
async def test_an_update_holds_only_the_references_it_changes(client, monkeypatch, entries, locked):
    # A KEY SHARE taken after the target's row lock can deadlock with a DELETE of that
    # policy/claim, whose ON DELETE SET NULL waits on the target (tests/test_inbound_pg.py races
    # it). PostgreSQL skips the FK check of an unchanged key on a row's FIRST update in a
    # transaction, so a re-sent reference is not looked up — and the target is written once,
    # since a second UPDATE re-checks every key and takes that same lock.
    ctx, msg = await _ready(client, monkeypatch, "rec-own-reference@example.com")
    here = f"/families/{ctx.unit_id}"
    policy = await _created(client, ctx.token, f"{here}/insurance-policies", {"insurer": "M"})
    claim = await _created(
        client, ctx.token, f"{here}/insurance-claims", {"provider": "GP", "policy_id": policy}
    )
    names = {
        "POLICY": policy,
        "CLAIM": claim,
        "EXPENSE": await _created(
            client,
            ctx.token,
            f"{here}/medical-expenses",
            {"expense_date": "2026-10-01", "amount": 4, "policy_id": policy, "claim_id": claim},
        ),
        "POLICY_2": await _created(
            client, ctx.token, f"{here}/insurance-policies", {"insurer": "N"}
        ),
        "CLAIM_2": await _created(
            client, ctx.token, f"{here}/insurance-claims", {"provider": "Lab"}
        ),
    }
    held: list[str] = []
    writes: list[str] = []
    table_update = "update insurance_claims " if "claims" in entries else "update medical_expenses "
    engine = _db.SessionLocal.kw["bind"].sync_engine

    def capture(state: ORMExecuteState) -> None:
        if state.is_select and any(
            m.local_table.name in {"insurance_policies", "insurance_claims"}
            for m in state.all_mappers
        ):
            sql = state.statement.compile(dialect=postgresql.dialect())
            if str(sql).endswith("FOR KEY SHARE"):
                bound = {str(value) for value in sql.params.values()}
                held.extend(name for name, row_id in names.items() if row_id in bound)

    def count(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().lower().startswith(table_update):
            writes.append(statement)

    event.listen(Session, "do_orm_execute", capture)
    event.listen(engine, "before_cursor_execute", count)
    try:
        resp = await _file(client, ctx, msg, **_substitute(entries, names))
    finally:
        event.remove(engine, "before_cursor_execute", count)
        event.remove(Session, "do_orm_execute", capture)
    assert resp.status_code == 200, resp.text
    assert held == locked
    assert len(writes) == 1, writes


@pytest.mark.asyncio
async def test_update_targets_are_locked_for_no_key_update(client, monkeypatch):
    # A target held FOR UPDATE blocks the KEY SHARE an FK check takes, so a
    # dose log of the medication being changed, or a new expense naming the claim being updated,
    # waited on the filing while holding KEY SHARE on the family row the filing's storage quota
    # then locks FOR UPDATE: a deadlock. FOR NO KEY UPDATE is the lock PostgreSQL's own UPDATE of
    # a non-key column takes (edits and deletes still wait). SQLite has no row locks, so this pins
    # the statement Postgres runs; tests/test_inbound_pg.py races the real lock.
    ctx, msg = await _ready(client, monkeypatch, "rec-no-key-update@example.com")
    here = f"/families/{ctx.unit_id}"
    claim = await _created(client, ctx.token, f"{here}/insurance-claims", {"provider": "GP"})
    expense = await _created(
        client, ctx.token, f"{here}/medical-expenses", {"expense_date": "2026-10-01", "amount": 4}
    )
    medication = await _created(
        client,
        ctx.token,
        f"{here}/supplements",
        {"member_id": ctx.self_id, "kind": "medication", "name": "Metformin"},
    )
    tables = {"insurance_claims", "medical_expenses", "supplements"}
    locks: dict[str, list[str]] = {}

    def capture(state: ORMExecuteState) -> None:
        if not state.is_select:
            return
        sql = str(state.statement.compile(dialect=postgresql.dialect()))
        mode = re.search(r"FOR (NO KEY UPDATE|UPDATE|KEY SHARE|SHARE)$", sql)
        for mapper in state.all_mappers:
            if mode and mapper.local_table.name in tables:
                locks.setdefault(mapper.local_table.name, []).append(mode.group(0))

    event.listen(Session, "do_orm_execute", capture)
    try:
        resp = await _file(
            client,
            ctx,
            msg,
            claims=[{"claim_id": claim, "update": {"status": "paid"}}],
            expenses=[{"expense_id": expense, "update": {"amount": 5}}],
            medications=[{"supplement_id": medication, "update": {"dose": 2, "dose_unit": "mg"}}],
        )
    finally:
        event.remove(Session, "do_orm_execute", capture)
    assert resp.status_code == 200, resp.text
    assert locks == {table: ["FOR NO KEY UPDATE"] for table in tables}


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["claim", "expense"])
async def test_an_update_resending_a_reference_deleted_since_is_409(client, monkeypatch, kind):
    # The DELETE's ON DELETE SET NULL has already cleared the target's link, so the re-sent id
    # is a change: filing looks it up, as for any other, and finds nothing.
    ctx, msg = await _ready(client, monkeypatch, "rec-gone-reference@example.com")
    here = f"/families/{ctx.unit_id}"
    if kind == "claim":  # a claim re-sending its policy
        ref = await _created(client, ctx.token, f"{here}/insurance-policies", {"insurer": "M"})
        target = await _created(client, ctx.token, f"{here}/insurance-claims", {"policy_id": ref})
        gone, detail = f"{here}/insurance-policies/{ref}", "That policy no longer exists"
        entries = {"claims": [{"claim_id": target, "update": {"policy_id": ref, "status": "paid"}}]}
    else:  # an expense re-sending its claim
        ref = await _created(client, ctx.token, f"{here}/insurance-claims", {"provider": "GP"})
        target = await _created(
            client,
            ctx.token,
            f"{here}/medical-expenses",
            {"expense_date": "2026-10-01", "amount": 4, "claim_id": ref},
        )
        gone, detail = f"{here}/insurance-claims/{ref}", "That claim no longer exists"
        entries = {"expenses": [{"expense_id": target, "update": {"claim_id": ref, "amount": 5}}]}
    assert (await client.delete(gone, headers=auth(ctx.token))).status_code == 204
    _no_blob_writes(monkeypatch)
    resp = await _file(client, ctx, msg, **entries)
    assert (resp.status_code, resp.json()["detail"]) == (409, detail)
    await _still_ready(ctx)
    assert await _rows(Document) == []


# --- one key unwrap for every write of the final step ------------------------------


async def _every_write(client, monkeypatch, email: str):
    """A ready item and a filing that makes every kind of phase-3 write: the email and an
    attachment stored, one proposal moving an existing event and another added, a new
    appointment, a new claim and a claim update, a new expense and an expense update, a new
    medication with a reminder, and a medication renamed (which retitles its reminder)."""
    raw = EmailMessage()
    raw["From"] = SENDER
    raw["Message-ID"] = f"<{email}>"
    raw["Subject"] = "Your bill and appointment"
    raw.set_content("The bill and the appointment are attached.")
    raw.add_attachment(LAB_TEXT.encode(), maintype="text", subtype="plain", filename="bill.txt")
    invite = ics_text(method="REQUEST", uid=email, dtstart="20261014T093000", tzid="Europe/London")
    raw.add_attachment(invite, maintype="text", subtype="calendar", filename="invite.ics")
    flu = ics_text(
        method="REQUEST",
        uid=f"flu-{email}",
        dtstart="20261020T110000",
        tzid="Europe/London",
        summary="Flu jab",
    )
    raw.add_attachment(flu, maintype="text", subtype="calendar", filename="flu.ics")
    ctx, msg = await _ready(client, monkeypatch, email, raw.as_bytes())
    here = f"/families/{ctx.unit_id}"
    claim = await _created(
        client, ctx.token, f"{here}/insurance-claims", {"member_id": ctx.self_id, "provider": "GP"}
    )
    expense = await _created(
        client,
        ctx.token,
        f"{here}/medical-expenses",
        {"member_id": ctx.self_id, "expense_date": "2026-10-01", "amount": 40},
    )
    medication = await _created(
        client,
        ctx.token,
        f"{here}/supplements",
        {
            "member_id": ctx.self_id,
            "kind": "medication",
            "name": "Metformin",
            "reminder_times": ["09:00"],
        },
    )
    event = await _created(
        client,
        ctx.token,
        f"{here}/events",
        {"member_id": ctx.self_id, "scheduled_for": "2026-10-01", "title": "Review"},
    )
    detail = await _detail(client, ctx, msg)
    part = next(p["part_id"] for p in detail["parts"] if p["kind"] == "attachment")
    proposals = {p["title"]: p["proposal_id"] for p in detail["proposals"]}
    assert set(proposals) == {"Asthma review", "Flu jab"}
    return (
        ctx,
        msg,
        {
            "appointments": [
                {"proposal_id": proposals["Asthma review"], "action": "update", "event_id": event},
                {"proposal_id": proposals["Flu jab"], "action": "add"},
            ],
            "new_appointments": [{"date": "2026-11-12", "title": "Dentist"}],
            "claims": [
                {"file": part, "create": {"provider": "City Hospital"}},
                {"claim_id": claim, "file": "email", "update": {"status": "paid"}},
            ],
            "expenses": [
                {"file": "email", "create": {"expense_date": "2026-10-01", "amount": 12.5}},
                {"expense_id": expense, "update": {"amount": 5}},
            ],
            "medications": [
                {
                    "create": {
                        "member_id": ctx.self_id,
                        "kind": "medication",
                        "name": "Amoxicillin",
                        "reminder_times": ["08:00"],
                    }
                },
                {"supplement_id": medication, "update": {"name": "Metformin XR"}},
            ],
        },
    )


def _watch_unwraps(monkeypatch, tmp_path, *, outage_once_stored: bool):
    """The filing's timeline of key unwraps, blob writes and malware scans (the last scan ends
    phase 2), on a real fs blob store and the real KMS — which, with `outage_once_stored`,
    refuses every unwrap once a blob has been written (a transient outage)."""
    from app.security import kms as kms_mod
    from app.services import documents
    from app.services.blobstore import FsBlobStore
    from app.services.inbound_mail import filing

    timeline: list[str] = []
    store = FsBlobStore(str(tmp_path))
    put = store.put

    async def recorded_put(ref, data):
        timeline.append("put")
        await put(ref, data)

    monkeypatch.setattr(store, "put", recorded_put)
    monkeypatch.setattr(documents, "get_blob_store", lambda: store)
    monkeypatch.setattr(documents, "blob_store_for", lambda backend: store)
    kms = kms_mod.get_kms()
    outage = {"on": outage_once_stored}

    class Kms:
        def __getattr__(self, name):
            return getattr(kms, name)

        async def unwrap_async(self, wrapped, *, aad, owner_id=None):
            timeline.append("unwrap")
            if outage["on"] and "put" in timeline:
                raise RuntimeError("KMS unavailable")
            return await kms.unwrap_async(wrapped, aad=aad)

    monkeypatch.setattr(kms_mod, "_kms", Kms())
    scan = filing._scan

    async def scanned(*args):
        await scan(*args)
        timeline.append("scanned")

    monkeypatch.setattr(filing, "_scan", scanned)
    return timeline, outage


async def _assert_every_write_landed(client, ctx) -> None:
    here = f"/families/{ctx.unit_id}"

    async def listed(path: str) -> list[dict]:
        resp = await client.get(f"{here}/{path}", headers=auth(ctx.token))
        assert resp.status_code == 200, resp.text
        return resp.json()

    claims = {(c["provider"], c["status"]) for c in await listed("insurance-claims")}
    assert claims == {("City Hospital", "submitted"), ("GP", "paid")}
    assert sorted(e["amount"] for e in await listed("medical-expenses")) == [5, 12.5]
    medications = await listed(f"supplements?member_id={ctx.self_id}&kind=medication")
    assert {m["name"] for m in medications} == {"Amoxicillin", "Metformin XR"}
    titles = {e["title"] for e in await _events(client, ctx)}
    expected = {"Asthma review", "Flu jab", "Dentist", "Take Amoxicillin", "Take Metformin XR"}
    assert expected <= titles


@pytest.mark.asyncio
async def test_filing_never_asks_the_key_service_for_a_family_key(client, monkeypatch, tmp_path):
    # An unwrap that failed after a blob was stored would orphan it (SQL rollback cannot undo a
    # blob-store write). The request brings the family's keys, so filing asks for none.
    from app.deps import get_dispatcher
    from app.main import app
    from app.tasks import ArqDispatcher
    from tests.test_inbound_foundation import FakeRedis

    ctx, msg, body = await _every_write(client, monkeypatch, "rec-one-unwrap@example.com")
    app.dependency_overrides[get_dispatcher] = lambda: ArqDispatcher(FakeRedis())  # parse queued
    timeline, _outage = _watch_unwraps(monkeypatch, tmp_path, outage_once_stored=False)
    resp = await _file(client, ctx, msg, **body)
    assert resp.status_code == 200, resp.text
    phase3 = timeline[len(timeline) - timeline[::-1].index("scanned") :]
    assert phase3 == ["put", "put"]  # the email and the attachment
    assert "unwrap" not in timeline
    await _assert_every_write_landed(client, ctx)


@pytest.mark.asyncio
@pytest.mark.parametrize("parse", ["queued", "inline"])
async def test_a_kms_outage_once_a_blob_is_stored_cannot_fail_the_filing(
    client, monkeypatch, tmp_path, parse
):
    # Neither the filing nor, with Redis down, the inline parse after it asks the KMS for a key.
    from app.deps import get_dispatcher
    from app.main import app
    from app.models.document import ParseStatus
    from app.tasks import ArqDispatcher, InlineDispatcher
    from tests.test_inbound_foundation import FakeRedis

    ctx, msg, body = await _every_write(client, monkeypatch, f"rec-kms-down-{parse}@example.com")
    app.dependency_overrides[get_dispatcher] = (
        (lambda: ArqDispatcher(FakeRedis())) if parse == "queued" else InlineDispatcher
    )
    _timeline, outage = _watch_unwraps(monkeypatch, tmp_path, outage_once_stored=True)
    resp = await _file(client, ctx, msg, **body)
    outage["on"] = False
    assert resp.status_code == 200, resp.text
    await _assert_every_write_landed(client, ctx)
    assert [d.parse_status for d in await _documents(resp.json()["document_ids"])] == [
        ParseStatus.pending if parse == "queued" else ParseStatus.parsed
    ] * 2


@pytest.mark.asyncio
async def test_manual_appointment_links_the_email(client, monkeypatch):
    ctx, msg = await _ready(client, monkeypatch, "rec-appt@example.com")
    zone = await client.patch("/me", json={"timezone": "America/New_York"}, headers=auth(ctx.token))
    assert zone.status_code == 200, zone.text
    resp = await _file(
        client,
        ctx,
        msg,
        new_appointments=[
            {"date": "2026-11-12", "time": "10:30", "title": "Dentist", "location": "High St"}
        ],
    )
    assert resp.status_code == 200, resp.text
    email_doc, _att = await _documents(resp.json()["document_ids"])
    (event,) = [e for e in await _events(client, ctx) if e["id"] in resp.json()["event_ids"]]
    assert (event["title"], event["scheduled_for"], event["scheduled_time"]) == (
        "Dentist",
        "2026-11-12",
        "10:30",
    )
    assert event["event_type"] == "appointment" and event["reminder_days_before"] == 7
    assert event["document_id"] == str(email_doc.id)
    assert event["timezone"] == "America/New_York"  # the zone of the person who typed the time


@pytest.mark.asyncio
async def test_records_only_filing_and_family_wide_claim_target(client, monkeypatch):
    ctx, msg = await _ready(client, monkeypatch, "rec-only@example.com")
    family_claim = (
        await client.post(
            f"/families/{ctx.unit_id}/insurance-claims",
            json={"provider": "Family plan"},
            headers=auth(ctx.token),
        )
    ).json()
    part = await _part_id(client, ctx, msg)
    resp = await _file(
        client,
        ctx,
        msg,
        keep_email=False,
        parts=[{"part_id": part, "include": False}],
        claims=[{"claim_id": family_claim["id"], "update": {"status": "in_review"}}],
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["document_ids"] == []
    (row,) = await _rows(InsuranceClaim)
    assert row.member_id is None and row.status == "in_review"


@pytest.mark.asyncio
async def test_one_filed_audit_with_record_counts_and_realtime(client, monkeypatch):
    published: list[str] = []
    import app.api.inbox_filing as route

    async def capture(_redis, _family_id, resource):
        published.append(resource)

    monkeypatch.setattr(route, "publish_change", capture)
    ctx, msg = await _ready(client, monkeypatch, "rec-audit@example.com")
    resp = await _file(
        client,
        ctx,
        msg,
        claims=[{"create": {}}],
        expenses=[{"create": {"expense_date": "2026-10-01", "amount": 3}}],
        medications=[
            {"create": {"member_id": ctx.self_id, "kind": "medication", "name": "Amoxicillin"}}
        ],
    )
    assert resp.status_code == 200, resp.text
    async with _db.SessionLocal() as session:
        rows = (
            (
                await session.execute(
                    select(AuditLog).where(AuditLog.action == AuditAction.inbound_filed)
                )
            )
            .scalars()
            .all()
        )
    assert len(rows) == 1
    # Audit reasons are fixed text: the counts are no longer written into the row.
    assert rows[0].reason == AUDIT_FIXED_REASON
    assert {"insurance-claims", "medical-expenses", "supplements"} <= set(published)


# --- filing and the canonical routes share one mapping / one wording -----------------------


@pytest.mark.asyncio
async def test_filing_stores_a_new_claim_and_expense_as_the_insurance_api_does(client, monkeypatch):
    # create_claim_from / create_expense_from are the one mapping of each create body, so a
    # field the Insurance POST stores, filing stores alike. The coverage asserts make a field
    # added to InsuranceClaimCreate / MedicalExpenseCreate extend this test, not slip past it.
    from app.schemas import InsuranceClaimCreate, MedicalExpenseCreate

    ctx, msg = await _ready(client, monkeypatch, "rec-same-as-api@example.com")
    here = f"/families/{ctx.unit_id}"
    policy = await _created(client, ctx.token, f"{here}/insurance-policies", {"insurer": "Mutual"})
    family_claim = await _created(client, ctx.token, f"{here}/insurance-claims", {"provider": "GP"})
    claim = {
        "policy_id": policy,
        "service_date": "2026-09-30",
        "status": "in_review",
        "provider": "City Hospital",
        "description": "MRI",
        "claim_number": "CLM-1",
        "billed_amount": 240.5,
        "allowed_amount": 200,
        "insurer_paid": 150,
        "patient_owes": 50.5,
        "currency": "GBP",
        "notes": "Second visit",
    }
    expense = {
        "policy_id": policy,
        "claim_id": family_claim,
        "expense_date": "2026-10-01",
        "category": "prescription",
        "reimbursable": True,
        "amount": 12.5,
        "currency": "GBP",
        "paid_to": "Pharmacy",
        "description": "Antibiotics",
        "notes": "Repeat",
        "reimbursed_amount": 10,
    }
    # The person and the link are each caller's own: filing gives the filing person + `file`.
    assert {*claim, "member_id", "document_id"} == set(InsuranceClaimCreate.model_fields)
    assert {*expense, "member_id", "document_id"} == set(MedicalExpenseCreate.model_fields)
    posted_claim = await _created(
        client, ctx.token, f"{here}/insurance-claims", {"member_id": ctx.self_id, **claim}
    )
    posted_expense = await _created(
        client, ctx.token, f"{here}/medical-expenses", {"member_id": ctx.self_id, **expense}
    )
    resp = await _file(client, ctx, msg, claims=[{"create": claim}], expenses=[{"create": expense}])
    assert resp.status_code == 200, resp.text
    [filed_claim], [filed_expense] = resp.json()["claim_ids"], resp.json()["expense_ids"]

    async def stored(path: str) -> dict[str, dict]:  # each row as read back, minus its identity
        listed = await client.get(f"{here}/{path}", headers=auth(ctx.token))
        assert listed.status_code == 200, listed.text
        return {
            row["id"]: {k: v for k, v in row.items() if k not in {"id", "created_at"}}
            for row in listed.json()
        }

    claims = await stored("insurance-claims")
    assert claims[filed_claim] == claims[posted_claim]
    assert (claims[filed_claim]["provider"], claims[filed_claim]["member_id"]) == (
        "City Hospital",
        ctx.self_id,
    )
    expenses = await stored("medical-expenses")
    assert expenses[filed_expense] == expenses[posted_expense]
    assert (expenses[filed_expense]["claim_id"], expenses[filed_expense]["reimbursable"]) == (
        family_claim,
        True,
    )


@pytest.mark.asyncio
async def test_a_possible_duplicate_is_reviewed_and_then_filed(client, monkeypatch):
    ctx, msg = await _ready(client, monkeypatch, "rec-med-review@example.com")
    here = f"/families/{ctx.unit_id}"
    med = {"member_id": ctx.self_id, "kind": "medication"}
    amoxicillin = {**med, "name": "Amoxicillin", "dose": 250, "dose_unit": "mg"}
    existing = await _created(client, ctx.token, f"{here}/supplements", amoxicillin)
    # Two new strengths in one email, after an unrelated medication.
    stronger = {**amoxicillin, "dose": 500}
    creates = [{**med, "name": "Ibuprofen"}, stronger, {**amoxicillin, "dose": 750}]

    async def file(*confirmed):
        return await _file(
            client,
            ctx,
            msg,
            medications=[
                {"create": {**c, **extra}} for c, extra in zip(creates, confirmed, strict=True)
            ],
        )

    def review(resp, position):
        assert resp.status_code == 409, resp.text
        detail = resp.json()["detail"]
        assert detail["code"] == "regimen_duplicate_review_required"
        assert (detail["medication"], detail["member_id"]) == (position, ctx.self_id)
        # Only what the person had before: never the other entry of this same email.
        assert [(c["id"], c["dose"]) for c in detail["candidates"]] == [(existing, 250)]
        return {"confirm_duplicate": True, "review_version": detail["review_version"]}

    # A change to the entry they have, in the same email, does not hide it from the review.
    both = [{"supplement_id": existing, "update": {"notes": "With food"}}, {"create": stronger}]
    asked = review(await _file(client, ctx, msg, medications=both), 1)
    both[1] = {"create": {**stronger, **asked}}
    review(await _file(client, ctx, msg, medications=[both[0], {"create": stronger}]), 1)

    # Nor from the review of a stopped entry that the same email restarts.
    aspirin = {**med, "name": "Aspirin"}
    stopped = await _created(client, ctx.token, f"{here}/supplements", aspirin)
    stop = await client.patch(
        f"{here}/supplements/{stopped}", json={"active": False}, headers=auth(ctx.token)
    )
    assert stop.status_code == 200, stop.text
    kept = await _created(client, ctx.token, f"{here}/supplements", aspirin)
    both = [
        {"supplement_id": kept, "update": {"notes": "With food"}},
        {"supplement_id": stopped, "update": {"active": True}},
    ]
    refused = await _file(client, ctx, msg, medications=both)
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["medication"] == 1
    assert [c["id"] for c in refused.json()["detail"]["candidates"]] == [kept]

    first = review(await file({}, {}, {}), 1)
    second = review(await file({}, first, {}), 2)
    await _still_ready(ctx)
    assert len(await _rows(Supplement)) == 3
    filed = await file({}, first, second)
    assert filed.status_code == 200, filed.text
    assert len(filed.json()["supplement_ids"]) == 3
    assert len(await _rows(Supplement)) == 6


@pytest.mark.asyncio
async def test_a_refused_medication_reads_as_the_supplements_api_refusal(client, monkeypatch):
    # schedule_rejected is the one wording of a schedule refusal: messages only, no input echo.
    ctx, msg = await _ready(client, monkeypatch, "rec-med-same-as-api@example.com")
    create = {
        "member_id": ctx.self_id,
        "kind": "medication",
        "name": "Amoxicillin",
        "frequency": "daily",
        "reminder_times": ["25:00"],
    }
    api = await client.post(
        f"/families/{ctx.unit_id}/supplements", json=create, headers=auth(ctx.token)
    )
    filed = await _file(client, ctx, msg, medications=[{"create": create}])
    assert (api.status_code, filed.status_code) == (422, 422), filed.text
    detail = api.json()["detail"]
    assert isinstance(detail, str) and detail and "25:00" not in detail
    assert filed.json()["detail"] == detail
    await _still_ready(ctx)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case, status_code, code",
    [
        ("duplicate", 409, "regimen_duplicate_review_required"),
        ("class", 422, "regimen_class_invalid"),
        ("dose", 422, "regimen_dose_invalid"),
        ("schedule", 422, "schedule_label_time_conflict"),
    ],
)
async def test_a_medication_refused_by_the_regimen_rules_answers_as_the_supplements_api(
    client, monkeypatch, case, status_code, code
):
    # The audit's typed regimen refusals (duplicate review, class, dose, label/time) are
    # mapped exactly as app/api/supplement.py does — never a 500 — and write nothing.
    ctx, msg = await _ready(client, monkeypatch, f"rec-med-{case}@example.com")
    here = f"/families/{ctx.unit_id}"
    create = {"member_id": ctx.self_id, "kind": "medication", "name": "Amoxicillin"}
    if case == "duplicate":
        await _created(client, ctx.token, f"{here}/supplements", dict(create))
    elif case == "class":
        create["supplement_class"] = "not-a-class"
    elif case == "dose":
        create["dose"] = 500  # an amount with no unit
    else:
        create["schedule"] = {
            "pattern": "daily",
            "slots": [{"time": "08:00", "label": "bedtime"}],
            "remind": True,
        }
    before = len(await _rows(Supplement))
    _no_blob_writes(monkeypatch)
    filed = await _file(client, ctx, msg, medications=[{"create": create}])
    assert filed.status_code == status_code, filed.text
    detail = filed.json()["detail"]
    assert (detail if isinstance(detail, str) else detail["code"]) == code
    await _still_ready(ctx)
    assert len(await _rows(Supplement)) == before
    async with _db.SessionLocal() as session:
        assert (await session.execute(select(Document))).scalars().all() == []
