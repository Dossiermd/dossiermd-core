"""A self-keyed (``tno_v3``) family's names and clinical keys never reach SQL in the clear,
and every reader puts the real values back.

The write half watches every statement the database receives: a key blinded only by an UPDATE
after the row's first INSERT has already sent the plaintext to the WAL and statement logs.
The read half covers the readers that used to show blind indexes or blank names: the
physician report, the assistant's context, the readable export and the patient MCP tools.
"""

from __future__ import annotations

import contextlib
import datetime
import time
import uuid
from collections.abc import Iterator
from typing import Any
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import event, select
from sqlalchemy.engine import Engine

import app.db as _appdb
from app.main import app
from app.models.assessment import Assessment
from app.models.family import FamilyMember
from app.models.immunization import Immunization
from app.models.schedule import CalendarEvent
from app.security.grant_context import with_vault_bundle
from app.security.principal import Principal
from app.security.vault_grant import SignedGrantEpoch, VaultKeyBundle, seal_vault_grant
from tests.hub_helpers import enable_flag
from tests.restore_helpers import backup_bytes, unpack_backup
from tests.test_mcp_tokens import McpStore
from tests.test_tno_opaque_auth import _opaque_register_helper

pytestmark = pytest.mark.asyncio

SECRETS = ("hpv9", "phq9", "gad7", "lithium_serum", "Imported Secret Aunt")


class Vault:
    def __init__(self, client: Any, reg: dict[str, Any], epoch: SignedGrantEpoch) -> None:
        self.client, self.reg, self.epoch = client, reg, epoch
        self.fid: uuid.UUID = reg["family_id"]
        self.uid: uuid.UUID = reg["user_id"]
        self.access: str = reg["tokens"]["access_token"]

    def bundle(self) -> VaultKeyBundle:
        return VaultKeyBundle(
            family_id=self.fid,
            key_epoch=1,
            dk_standard=bytearray(self.reg["dk_std"]),
            dk_private=bytearray(self.reg["dk_priv"]),
            priv_vault_seed=bytearray(self.reg["pv_seed"]),
            priv_vault_private_seed=bytearray(self.reg["pvp_seed"]),
        )

    def headers(
        self, method: str, path: str, bundle: VaultKeyBundle | None = None
    ) -> dict[str, str]:
        grant = seal_vault_grant(
            epoch=self.epoch,
            bundle=bundle or self.bundle(),
            bearer_token=self.access,
            method=method,
            path=path,
            timestamp=int(time.time()),
        )
        return {"Authorization": f"Bearer {self.access}", "X-Vault-Grant": grant}

    async def post(self, path: str, body: Any) -> Any:
        reply = await self.client.post(path, headers=self.headers("POST", path), json=body)
        assert reply.status_code in (200, 201), reply.text
        return reply.json()

    async def get(self, path: str) -> Any:
        reply = await self.client.get(path, headers=self.headers("GET", path))
        assert reply.status_code == 200, reply.text
        return reply.json()


async def _vault(client: Any, email: str) -> Vault:
    epoch = SignedGrantEpoch.from_header_dict(
        (await client.get("/auth/vault-epoch")).json()["epoch"]
    )
    reg = await _opaque_register_helper(client, email=email, password="Plaintext-Paths-Zero-99!")
    return Vault(client, reg, epoch)


@contextlib.contextmanager
def _statements() -> Iterator[list[str]]:
    """Every parameter the database receives while open, as text."""
    seen: list[str] = []

    def record(_conn, _cursor, statement, parameters, _context, _executemany):  # type: ignore[no-untyped-def]
        if statement.lstrip().upper().startswith(("INSERT", "UPDATE")):
            seen.append(repr(parameters))

    # Every engine: the test harness binds its own.
    engine = Engine
    event.listen(engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", record)


async def _self_id(v: Vault) -> uuid.UUID:
    async with _appdb.SessionLocal() as db:
        member = await db.scalar(
            select(FamilyMember).where(FamilyMember.family_id == v.fid, FamilyMember.is_self)
        )
        assert member is not None
        return member.id


async def _write_everything(v: Vault, me: uuid.UUID) -> None:
    base = f"/families/{v.fid}"
    await v.post(
        f"{base}/immunizations",
        {"member_id": str(me), "vaccine_code": "hpv9", "given_on": "2026-05-02"},
    )
    await v.post(
        f"{base}/assessments",
        {
            "member_id": str(me),
            "questionnaire_key": "phq9",
            "taken_on": "2026-05-03",
            # Item 9 answered: the flag that escalates severity, whatever the total.
            "answers": {f"q{i}": (2 if i == 9 else 0) for i in range(1, 10)},
        },
    )
    await v.post(
        f"{base}/events",
        {
            "member_id": str(me),
            "event_type": "assessment",
            "scheduled_for": "2026-06-01",
            "title": "Check-in",
            "questionnaire_key": "gad7",
        },
    )
    await v.post(
        f"{base}/events",
        {
            "member_id": str(me),
            "event_type": "measurement",
            "scheduled_for": "2026-06-02",
            "title": "Level",
            "metric_type": "other",
            "custom_metric": "lithium_serum",
        },
    )
    await v.post(
        f"{base}/import",
        {
            "format": "dossiermd.export.v1",
            "members": [{"id": "src-1", "display_name": "Imported Secret Aunt"}],
            "relationships": [],
            "records": [],
        },
    )


async def test_first_insert_of_every_blinded_row_carries_no_plaintext(client):
    v = await _vault(client, "tno-plain-writes@example.com")
    me = await _self_id(v)
    with _statements() as seen:
        await _write_everything(v, me)
    leaked = [s for s in SECRETS for params in seen if s in params]
    assert leaked == []

    async with _appdb.SessionLocal() as db:
        imm = await db.scalar(select(Immunization).where(Immunization.family_id == v.fid))
        asm = await db.scalar(select(Assessment).where(Assessment.family_id == v.fid))
        events = (
            await db.scalars(select(CalendarEvent).where(CalendarEvent.family_id == v.fid))
        ).all()
        aunt = await db.scalar(
            select(FamilyMember).where(
                FamilyMember.family_id == v.fid, FamilyMember.is_self.is_(False)
            )
        )
    assert imm is not None and imm.vaccine_code.startswith("h1:")
    assert asm is not None and asm.questionnaire_key.startswith("h1:")
    assert {e.questionnaire_key for e in events if e.questionnaire_key} == {
        next(e.questionnaire_key for e in events if e.questionnaire_key)
    }
    assert all(
        (e.questionnaire_key or "h1:").startswith("h1:")
        and (e.custom_metric or "h1:").startswith("h1:")
        for e in events
    )
    assert aunt is not None and aunt.display_name == "" and aunt.display_name_ciphertext

    # Every reader still sees the real values.
    members = await v.get(f"/families/{v.fid}/members")
    assert "Imported Secret Aunt" in {m["display_name"] for m in members}
    listed = await v.get(f"/families/{v.fid}/events")
    assert {e.get("questionnaire_key") for e in listed} >= {"gad7"}
    assert {e.get("custom_metric") for e in listed} >= {"lithium_serum"}


async def test_import_refuses_a_malformed_file_with_422(client):
    v = await _vault(client, "tno-import-shape@example.com")
    path = f"/families/{v.fid}/import"
    for body in (
        {"format": "dossiermd.export.v1", "members": [{"id": "x"}]},
        {"format": "dossiermd.export.v1", "members": "nope"},
        {"format": "dossiermd.export.v1", "relationships": [{"from_member_id": "a"}]},
        {
            "format": "dossiermd.export.v1",
            "relationships": [
                {"from_member_id": "a", "to_member_id": "b", "relation_type": "cousin-ish"}
            ],
        },
    ):
        reply = await client.post(path, headers=v.headers("POST", path), json=body)
        assert reply.status_code == 422, (body, reply.text)


async def test_json_export_carries_private_records_and_marks_them(client, monkeypatch):
    from app.export.exporter import export_family

    v = await _vault(client, "tno-export-private@example.com")
    me = await _self_id(v)
    for title, private in (("Shared note", False), ("Private note", True)):
        await v.post(
            f"/families/{v.fid}/records",
            {
                "member_id": str(me),
                "record_type": "note",
                "title": title,
                "exclude_from_processing": private,
            },
        )
    async with _appdb.SessionLocal() as db:
        with with_vault_bundle(v.bundle()):
            exported = await export_family(db, v.fid, Principal.user(str(v.uid)))
    assert {r["title"]: r["excluded_from_processing"] for r in exported["records"]} == {
        "Shared note": False,
        "Private note": True,
    }

    # A download sent without the private key is asked for it, never served with the record missing.
    monkeypatch.setattr("app.api.data.admit_bulk_egress", AsyncMock())
    standard_only = v.bundle()
    standard_only.dk_private = standard_only.priv_vault_private_seed = None
    path = f"/families/{v.fid}/export"
    refused = await client.get(path, headers=v.headers("GET", path, standard_only))
    assert refused.status_code == 428, refused.text
    assert refused.json()["detail"]["code"] == "vault_private_key_required"


async def test_report_export_and_assistant_read_real_codes(client):
    from app.export.exporter import _collect
    from app.rag.structured import _panel_facts
    from app.services.report_share import assemble_report

    v = await _vault(client, "tno-plain-reads@example.com")
    me = await _self_id(v)
    await _write_everything(v, me)
    await v.post(
        f"/families/{v.fid}/lab-panels",
        {
            "member_id": str(me),
            "panel_type": "sti_panel",
            "panel_name": "Confidential Serology",
            "collected_on": "2026-05-01",
            "results": [{"analyte": "hiv_ag_ab", "value_text": "Reactive"}],
        },
    )
    principal = Principal.user(str(v.uid))
    async with _appdb.SessionLocal() as db:
        with with_vault_bundle(v.bundle()):
            report = await assemble_report(
                db,
                family_id=v.fid,
                member_id=me,
                sections=["records", "assessments"],
                principal=principal,
                reason="test report",
                window_days=3650,
            )
            exported = await _collect(db, v.fid, principal)
            from app.models.lab import LabPanel, LabResult
            from app.security.boundary import open_family_cipher

            panel = await db.scalar(select(LabPanel).where(LabPanel.family_id == v.fid))
            results = list(
                (await db.scalars(select(LabResult).where(LabResult.family_id == v.fid))).all()
            )
            assert panel is not None
            async with open_family_cipher(
                db, v.fid, principal, reason="test", for_write=False
            ) as cipher:
                name, facts = _panel_facts(cipher, panel, results)

    assert [i.vaccine_code for i in report.immunizations] == ["hpv9"]
    [taken] = report.assessments
    assert taken.questionnaire_key == "phq9"
    assert "h1:" not in taken.label
    # Item 9 escalates even though the total sits in the lowest band.
    assert taken.severity not in (None, "none", "minimal")

    assert "Imported Secret Aunt" in {m["display_name"] for m in exported["members"]}

    assert name == "Confidential Serology"
    [fact] = facts
    assert "hiv ag ab" in fact.text and "h1:" not in fact.text
    assert fact.in_range is None  # a reactive serology never reads as normal


@pytest.fixture
def mcp_store(monkeypatch):
    cache = McpStore()
    monkeypatch.setattr(app.state, "redis", cache, raising=False)
    yield cache
    monkeypatch.setattr(app.state, "redis", None, raising=False)


async def test_patient_mcp_shows_names_not_blind_indexes(client, mcp_store):
    await enable_flag("mcp_connector")
    v = await _vault(client, "tno-plain-mcp@example.com")
    me = await _self_id(v)
    await _write_everything(v, me)
    await v.post(
        f"/families/{v.fid}/measurements",
        {
            "member_id": str(me),
            "metric_type": "other",
            "custom_metric": "lithium_serum",
            "value": 0.8,
            "unit": "mmol/L",
            "measured_at": datetime.datetime.now(datetime.UTC).isoformat(),
        },
    )
    await v.post(
        f"/families/{v.fid}/lab-panels",
        {
            "member_id": str(me),
            "panel_type": "metabolic",
            "panel_name": "Bloods",
            "collected_on": "2026-05-01",
            "results": [{"analyte": "hba1c", "value": 6.1, "unit": "%"}],
        },
    )
    token = (
        await v.post(
            "/me/mcp/tokens",
            {"family_id": str(v.fid), "name": "Claude Desktop", "scope": "write"},
        )
    )["token"]

    async def call(name: str, **arguments: Any) -> dict[str, Any]:
        reply = await client.post(
            "/api/v1/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        assert reply.status_code == 200, reply.text
        result = reply.json()["result"]
        doc: dict[str, Any] = result["structuredContent"]
        return {**doc, "_is_error": result["isError"]}

    people = await call("list_people")
    text = repr(people)
    assert "Imported Secret Aunt" in text

    listed = await call("list_data", member_id=str(me))
    series = listed["domains"]["measurements"]["series"]
    custom = [s for s in series if s["metric"].startswith("custom:")]
    assert len(custom) == 1 and "lithium_serum" in custom[0]["label"]
    assert bytes.fromhex(custom[0]["metric"].removeprefix("custom:")).decode() == "lithium_serum"

    hits = await call("search", query="hba1c")
    assert [h["id"] for h in hits["results"]] == [f"lab:{me}:hba1c"]

    person = await call("fetch", id=f"person:{me}")
    assert "h1:" not in repr(person)

    # A confirmed custom-series write replayed under its key is the same entry, not a
    # "key used" refusal, although the stored column holds a blind index.
    entry = {
        "member_id": str(me),
        "metric": custom[0]["metric"],
        "value": 0.9,
        "unit": "mmol/L",
        "measured_at": "2026-06-03T09:00:00Z",
        "idempotency_key": "replay-key-0001",
    }
    preview = await call("log_measurement", **entry)
    assert preview["requires_confirmation"] is True, preview
    confirm = {**entry, "confirm": True, "preview_token": preview["preview_token"]}
    first = await call("log_measurement", **confirm)
    again = await call("log_measurement", **confirm)
    assert first.get("written") is True, first
    assert again.get("already_written") is True, again


async def test_lookups_by_plain_key_find_blinded_rows_and_v3_backup_admits(client):
    from app.backup.validation import normalize_backup, restore_descriptor
    from app.services.assessment import satisfied_assessment_days
    from restore_runner.graph import check_graph

    v = await _vault(client, "tno-plain-lookups@example.com")
    me = await _self_id(v)
    await _write_everything(v, me)
    taken = (me, "phq9", datetime.date(2026, 5, 3))
    async with _appdb.SessionLocal() as db:
        with with_vault_bundle(v.bundle()):
            assert await satisfied_assessment_days(db, {taken}, family_id=v.fid) == {taken}
            manifest, blobs = unpack_backup(
                await backup_bytes(db, v.fid, Principal.user(str(v.uid)))
            )

    # Both validators admit the v3 backup.
    assert manifest["format"] == "dossiermd.backup.v3"
    check_graph(manifest, set(blobs), restore_descriptor())
    normalize_backup(manifest, member_names=frozenset(blobs))
