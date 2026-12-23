"""Structured explanations preserve canonical values and reject before decryption."""

from datetime import date
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

import app.db as db
from app.models.feature_flag import FeatureFlag
from app.models.lab import LabResult
from app.models.record import RecordType
from app.models.supplement import Supplement, SupplementSpan
from app.schemas.record_explanations import SourceRef
from app.security.principal import Principal
from tests.test_labs import _auth, _ctx


async def _create(client, ctx, source_kind="record", **changes):
    token, family, member = ctx
    if source_kind == "record":
        path = "records"
        payload = dict(
            member_id=member,
            record_type="note",
            title="Original title",
            body="Exact body",
            occurred_on="2020-01-02",
            occurred_on_approximate=True,
            ended_on="2020-02-03",
            code_system="icd10",
            code="TEST",
            code_display="Test concept",
            details={"dose": "0", "dose_unit": "mg", "reaction": "Original reaction"},
        )
    elif source_kind == "lab_panel":
        path = "lab-panels"
        payload = dict(
            member_id=member,
            panel_type="custom",
            panel_name="Exact panel",
            lab_name="Exact lab",
            collected_on="2020-01-02",
            fasting=True,
            notes="Panel note",
            results=[
                dict(analyte="zero", value=0, unit="mg/L", ref_low=0, ref_high=2),
                dict(analyte="hep_c_ab", value_text="Reactive", ref_text="Non-reactive"),
                dict(analyte="missing"),
                dict(analyte="potassium", value=6.8, unit="mmol/L", flag="normal"),
            ],
        )
    else:
        path = "supplements"
        payload = dict(
            member_id=member,
            name="Exact regimen",
            dose=1,
            dose_unit="mg",
            brand="Brand",
            form="tablet",
            timing="morning",
            intake_timing="with_food",
            route="oral",
            prescriber="Clinician",
            source_url="https://example.com/item",
            notes="Regimen note",
            storage="Cool",
            nutrients={"vitamin_c_mg": 0},
            unii_code="TESTCODE",
            unii_display="Exact substance",
            frequency="weekly",
            is_course=True,
            started_on="2020-01-02",
            ended_on="2020-02-03",
        )
    payload.update(changes)
    response = await client.post(f"/families/{family}/{path}", json=payload, headers=_auth(token))
    assert response.status_code == 201, response.text
    return response.json()


async def _load(client, ctx, kind, source_id):
    # Import after setup: RED must fail on the absent adapter, not fixture construction.
    from app.services.record_explanations.sources import load_source

    token, family, _ = ctx
    me = (await client.get("/me", headers=_auth(token))).json()
    async with db.SessionLocal() as session:
        return await load_source(
            session,
            UUID(family),
            SourceRef(kind=kind, id=source_id),
            Principal.user(me["id"]),
            user_id=UUID(me["id"]),
        )


@pytest.mark.parametrize("record_type", list(RecordType))
async def test_every_record_type_preserves_canonical_record(client, record_type):
    ctx = await _ctx(client, "record@example.com")
    original = await _create(client, ctx, record_type=record_type.value)
    snapshot = await _load(client, ctx, "record", original["id"])
    assert snapshot.canonical == original
    assert snapshot.record_type == record_type
    assert snapshot.coverage.completeness == "complete"
    assert snapshot.occurred_on == date(2020, 1, 2)
    assert snapshot.canonical["occurred_on_approximate"] is True
    assert all(b.id.startswith(f"record:{original['id']}/") for b in snapshot.blocks)
    assert '"dose": "0"' in "\n".join(b.text for b in snapshot.blocks)
    response = await client.get(
        f"/families/{ctx[1]}/records/{original['id']}", headers=_auth(ctx[0])
    )
    assert response.json() == snapshot.canonical


async def test_lab_values_are_canonical_and_children_change_revision(client):
    ctx = await _ctx(client, "labs@example.com")
    original = await _create(client, ctx, "lab_panel")
    snapshot = await _load(client, ctx, "lab_panel", original["id"])
    by = {r["analyte"]: r for r in snapshot.canonical["results"]}
    assert by["zero"]["value"] == 0 and by["zero"]["ref_low"] == 0
    assert by["hep_c_ab"]["value_text"] == "Reactive" and by["hep_c_ab"]["flag"] == "abnormal"
    assert by["missing"]["value"] is None and by["missing"]["flag"] == "indeterminate"
    assert by["potassium"]["flag"] == "normal"
    for result in original["results"]:
        # Unset range source / report flag are left out of the canonical dump, so an older
        # panel's revision did not change when those keys were added.
        unset = {k for k in ("ref_source", "report_flag") if result[k] is None}
        assert by[result["analyte"]] == {k: v for k, v in result.items() if k not in unset}
    assert snapshot.revision == (await _load(client, ctx, "lab_panel", original["id"])).revision
    from app.services.lab import decrypt_result
    from tests.device_transport import open_family_cipher

    async with db.SessionLocal() as session:
        row = (
            await session.execute(
                select(LabResult).where(
                    LabResult.panel_id == UUID(original["id"]), LabResult.analyte == "zero"
                )
            )
        ).scalar_one()
        async with open_family_cipher(
            session, UUID(ctx[1]), Principal.worker("test"), reason="synthetic test edit"
        ) as cipher:
            import json

            payload = decrypt_result(cipher, row)
            payload["unit"] = "g/L"
            row.data_ciphertext = cipher.encrypt_str(
                json.dumps(payload), context=row.aad_context("data_ciphertext")
            )
        await session.commit()
    changed = await _load(client, ctx, "lab_panel", original["id"])
    assert changed.revision != snapshot.revision


@pytest.mark.parametrize("kind", ["medication", "supplement"])
async def test_regimen_fields_spans_and_child_revision_without_intakes(client, kind):
    import json

    from app.services.supplement import decrypt_payload
    from tests.device_transport import open_family_cipher

    ctx = await _ctx(client, "regimen@example.com")
    original = await _create(client, ctx, "supplement", kind=kind, name="Vitamin D")
    # New writes require a positive dose; historical zero values must still survive reads.
    async with db.SessionLocal() as session:
        row = await session.get(Supplement, UUID(original["id"]))
        async with open_family_cipher(
            session, UUID(ctx[1]), Principal.worker("test"), reason="legacy regimen fixture"
        ) as cipher:
            payload = decrypt_payload(cipher, row)
            payload["dose"] = 0
            row.payload_ciphertext = cipher.encrypt_str(
                json.dumps(payload), context=row.aad_context("payload_ciphertext")
            )
        await session.commit()
    original["dose"] = 0
    snapshot = await _load(client, ctx, "supplement", original["id"])
    keys = {
        "id",
        "member_id",
        "kind",
        "active",
        "frequency",
        "schedule",
        "is_course",
        "started_on",
        "ended_on",
        "spans",
        "name",
        "brand",
        "dose",
        "dose_unit",
        "form",
        "timing",
        "intake_timing",
        "route",
        "prescriber",
        "source_url",
        "notes",
        "storage",
        "nutrients",
        "supplement_class",
        "code_system",
        "unii_code",
        "unii_display",
        "exclude_from_processing",
    }
    assert snapshot.canonical == {k: original[k] for k in keys}
    assert snapshot.canonical["supplement_class"] == (
        "other" if kind == "medication" else "vitamin"
    )
    assert snapshot.canonical["dose"] == 0
    assert snapshot.canonical["spans"] == [{"started_on": "2020-01-02", "ended_on": "2020-02-03"}]
    async with db.SessionLocal() as session:
        span = (
            await session.execute(
                select(SupplementSpan).where(SupplementSpan.supplement_id == UUID(original["id"]))
            )
        ).scalar_one()
        span.ended_on = date(2020, 2, 2)
        await session.commit()
    assert snapshot.revision != (await _load(client, ctx, "supplement", original["id"])).revision


async def test_supply_settings_never_change_a_regimen_revision(client):
    """Supply is not explanation evidence (the canonical fields carry none), so starting,
    changing or stopping supply tracking must not mark the medication's explanation stale."""
    ctx = await _ctx(client, "regimen-supply@example.com")
    token, family, _ = ctx
    original = await _create(client, ctx, "supplement", kind="medication", name="Metformin")
    before = await _load(client, ctx, "supplement", original["id"])
    path = f"/families/{family}/supplements/{original['id']}"
    for supply in (
        {"unit": "tablet", "per_dose": 1, "on_hand": 30},
        {"unit": "tablet", "per_dose": 2, "warn_days": 3},
        None,
    ):
        changed = await client.patch(path, json={"supply": supply}, headers=_auth(token))
        assert changed.status_code == 200, changed.text
        assert (await _load(client, ctx, "supplement", original["id"])).revision == before.revision
    noted = await client.patch(path, json={"notes": "Take with food"}, headers=_auth(token))
    assert noted.status_code == 200, noted.text
    assert (await _load(client, ctx, "supplement", original["id"])).revision != before.revision


@pytest.mark.parametrize(
    "kind,module",
    [("record", "record_source"), ("lab_panel", "lab_source"), ("supplement", "regimen_source")],
)
async def test_private_and_cross_family_rejected_before_boundary(client, monkeypatch, kind, module):
    ctx = await _ctx(client, "private@example.com")
    other = await _ctx(client, "other@example.com")
    original = await _create(client, ctx, kind, exclude_from_processing=True)
    from app.services.record_explanations.sources import ExplanationUnavailable

    boundary = Mock(side_effect=AssertionError("must not open boundary"))
    monkeypatch.setattr(f"app.services.record_explanations.{module}.open_family_cipher", boundary)
    with pytest.raises(ExplanationUnavailable, match="excluded_from_processing"):
        await _load(client, ctx, kind, original["id"])
    with pytest.raises(ExplanationUnavailable, match="source_not_found"):
        await _load(client, other, kind, original["id"])
    boundary.assert_not_called()


@pytest.mark.parametrize(
    "kind,changes,flag",
    [
        ("lab_panel", {}, "labs"),
        ("supplement", {}, "supplements"),
        ("supplement", {"kind": "medication"}, "medications"),
        ("record", {"record_type": "medication"}, "medications"),
        ("record", {"record_type": "immunization"}, "immunizations"),
        ("record", {"record_type": "lab_result"}, "labs"),
        ("record", {"record_type": "family_history"}, "family_history"),
    ],
)
async def test_domain_flag_blocks_source_before_decryption(
    client, monkeypatch, kind, changes, flag
):
    ctx = await _ctx(client, "flags@example.com")
    original = await _create(client, ctx, kind, **changes)
    from app.services.record_explanations.sources import ExplanationUnavailable

    async with db.SessionLocal() as session:
        session.add(FeatureFlag(key=flag, default_enabled=False))
        await session.commit()
    boundary = Mock(side_effect=AssertionError("must not open boundary"))
    module = {"record": "record_source", "lab_panel": "lab_source", "supplement": "regimen_source"}[
        kind
    ]
    monkeypatch.setattr(f"app.services.record_explanations.{module}.open_family_cipher", boundary)
    with pytest.raises(ExplanationUnavailable, match="source_not_found"):
        await _load(client, ctx, kind, original["id"])
    boundary.assert_not_called()


async def test_metadata_changes_revision_and_selection_is_strict(client):
    ctx = await _ctx(client, "selection@example.com")
    first = await _create(client, ctx)
    second = await _create(client, ctx)
    one = await _load(client, ctx, "record", first["id"])
    two = await _load(client, ctx, "record", second["id"])
    from app.services.record_explanations.sources import ExplanationUnavailable, prepare_evidence

    assert set(b.id for b in one.blocks).isdisjoint(b.id for b in two.blocks)
    assert prepare_evidence([one, two], None) == one.blocks + two.blocks
    for selected in [[], [one.blocks[0].id] * 2, ["unknown"]]:
        with pytest.raises(ExplanationUnavailable):
            prepare_evidence([one], selected)
    assert prepare_evidence([one], [one.blocks[-1].id]) == [one.blocks[-1]]
    with pytest.raises(ExplanationUnavailable, match="source_not_found"):
        prepare_evidence([one, two.model_copy(update={"member_id": uuid4()})], None)
    with pytest.raises(ExplanationUnavailable, match="source_not_found"):
        prepare_evidence([one, two.model_copy(update={"family_id": uuid4()})], None)
    big = one.model_copy(
        update={"blocks": [one.blocks[0].model_copy(update={"text": "a" * 24000}), one.blocks[1]]}
    )
    with pytest.raises(ExplanationUnavailable, match="selection_required"):
        prepare_evidence([big], None)
    assert len(prepare_evidence([big], [big.blocks[0].id])[0].text) == 24000
    response = await client.patch(
        f"/families/{ctx[1]}/records/{first['id']}",
        json={"occurred_on_approximate": False},
        headers=_auth(ctx[0]),
    )
    assert response.status_code == 200
    assert (await _load(client, ctx, "record", first["id"])).revision != one.revision


@pytest.mark.parametrize(
    "kind,module",
    [("record", "record_source"), ("lab_panel", "lab_source"), ("supplement", "regimen_source")],
)
async def test_related_member_and_nonmember_denial_precede_decryption(
    client, monkeypatch, kind, module
):
    ctx = await _ctx(client, "related@example.com")
    outsider = await _ctx(client, "outsider@example.com")
    response = await client.post(
        f"/families/{ctx[1]}/members", json={"display_name": "Other person"}, headers=_auth(ctx[0])
    )
    assert response.status_code == 201, response.text
    original = await _create(client, ctx, kind, member_id=response.json()["id"])
    from app.services.record_explanations.sources import ExplanationUnavailable, load_source

    boundary = Mock(side_effect=AssertionError("must not open boundary"))
    monkeypatch.setattr(f"app.services.record_explanations.{module}.open_family_cipher", boundary)
    me = (await client.get("/me", headers=_auth(ctx[0]))).json()
    async with db.SessionLocal() as session:
        with pytest.raises(ExplanationUnavailable, match="source_not_found"):
            await load_source(
                session,
                UUID(ctx[1]),
                SourceRef(kind=kind, id=original["id"]),
                Principal.user(me["id"]),
                user_id=UUID(me["id"]),
                expected_member_id=UUID(ctx[2]),
            )
    with pytest.raises(ExplanationUnavailable, match="source_not_found"):
        await _load(client, (outsider[0], ctx[1], ctx[2]), kind, original["id"])
    with pytest.raises(ExplanationUnavailable, match="source_not_found"):
        await _load(client, ctx, kind, str(uuid4()))
    boundary.assert_not_called()


async def test_long_record_is_lossless_and_requires_explicit_selection(client):
    from app.models.record import RecordType
    from app.services.record_explanations.sources import ExplanationUnavailable, prepare_evidence
    from app.services.records import create_record

    ctx = await _ctx(client, "long@example.com")
    _, family, member = ctx
    body = 'Literal text "\\\n' * 3000
    # A legacy record above today's 16 KiB request limit (ClinicalText): written
    # through the service, so the "oversized history stays readable and lossless" coverage
    # remains while new HTTP writes refuse such a body.
    async with db.SessionLocal() as session:
        row = await create_record(
            session,
            family_id=UUID(family),
            member_id=UUID(member),
            record_type=RecordType.note,
            title="Original title",
            body=body,
            principal=Principal.worker("legacy-seed"),
        )
        await session.commit()
        record_id = row.id
    snapshot = await _load(client, ctx, "record", record_id)
    parts = [b for b in snapshot.blocks if b.field_path == "/body"]
    assert "".join(b.text for b in parts) == "body: " + body
    assert snapshot.canonical["body"] == body
    with pytest.raises(ExplanationUnavailable, match="selection_required"):
        prepare_evidence([snapshot], None)
    assert prepare_evidence([snapshot], [parts[-1].id]) == [parts[-1]]


def test_manifest_limit_is_distinct_from_explicit_selection_limit():
    from app.services.record_explanations.sources import (
        ExplanationUnavailable,
        prepare_evidence,
        structured_snapshot,
    )

    snapshot = structured_snapshot(
        source=SourceRef(kind="record", id=uuid4()),
        family_id=uuid4(),
        member_id=uuid4(),
        title="Full manifest",
        occurred_on=None,
        canonical={"results": list(range(257))},
    )
    assert len(snapshot.blocks) == 257
    assert len(prepare_evidence([snapshot], None)) == 257
    with pytest.raises(ExplanationUnavailable, match="invalid_selection"):
        prepare_evidence([snapshot], [b.id for b in snapshot.blocks])
    with pytest.raises(ExplanationUnavailable, match="invalid_selection"):
        prepare_evidence([snapshot, snapshot], None)


async def test_legacy_regimen_food_and_lab_flags_match_live_reads(client):
    import json

    from app.models.supplement import Supplement
    from app.services.lab import decrypt_result
    from app.services.supplement import decrypt_payload
    from tests.device_transport import open_family_cipher

    ctx = await _ctx(client, "legacy@example.com")
    regimen = await _create(client, ctx, "supplement")
    panel = await _create(client, ctx, "lab_panel")
    async with db.SessionLocal() as session:
        supp = await session.get(Supplement, UUID(regimen["id"]))
        result = (
            await session.execute(
                select(LabResult).where(
                    LabResult.panel_id == UUID(panel["id"]), LabResult.analyte == "hep_c_ab"
                )
            )
        ).scalar_one()
        async with open_family_cipher(
            session, UUID(ctx[1]), Principal.worker("test"), reason="synthetic legacy fixture"
        ) as cipher:
            payload = decrypt_payload(cipher, supp)
            payload.pop("intake_timing")
            payload["with_food"] = True
            supp.payload_ciphertext = cipher.encrypt_str(
                json.dumps(payload), context=supp.aad_context("payload_ciphertext")
            )
            data = decrypt_result(cipher, result)
            data.pop("flag_source")
            data["flag"] = "normal"
            result.data_ciphertext = cipher.encrypt_str(
                json.dumps(data), context=result.aad_context("data_ciphertext")
            )
        await session.commit()
    snapshot = await _load(client, ctx, "supplement", regimen["id"])
    assert snapshot.canonical["intake_timing"] == "with_food"
    listed = (
        await client.get(
            f"/families/{ctx[1]}/supplements?include_inactive=true", headers=_auth(ctx[0])
        )
    ).json()
    assert listed[0]["intake_timing"] == snapshot.canonical["intake_timing"]
    labs = await _load(client, ctx, "lab_panel", panel["id"])
    assert (
        next(r for r in labs.canonical["results"] if r["analyte"] == "hep_c_ab")["flag"]
        == "abnormal"
    )
