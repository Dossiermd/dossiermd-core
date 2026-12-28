"""Mirroring locks every destination before the first synchronous rollup refresh."""

import datetime
import uuid

import pytest
from sqlalchemy import event

from app import db
from app.services import measurement as svc
from tests.connector_policy_support import configured_connectors  # noqa: F401
from tests.device_transport import holding_keys
from tests.quota_cases import legacy_create_unit
from tests.test_connector_ingest import put, sample
from tests.test_oauth_sync import _creator_user_id, _make_integration
from tests.test_rollup_coverage import _auth, _ctx
from tests.test_rollup_coverage import rclient as rclient


@pytest.mark.parametrize("operation", ["patch", "delete", "bulk-delete"])
async def test_row_mutations_lock_rollups_before_data_rows(rclient, monkeypatch, operation):
    token, family, member = await _ctx(rclient, f"row-lock-{operation}@example.com")
    response = await rclient.post(
        f"/families/{family}/measurements",
        headers=_auth(token),
        json={"member_id": member, "metric_type": "heart_rate", "unit": "bpm", "value": 61},
    )
    assert response.status_code == 201, response.text
    rid = response.json()["id"]
    locked, mutations = [], []
    original = svc._locked_rollup_state

    async def lock(session, fid):
        result = await original(session, fid)
        locked.append(fid)
        return result

    def before_write(conn, cursor, statement, parameters, context, executemany):
        if statement.upper().startswith(("UPDATE MEASUREMENTS ", "DELETE FROM MEASUREMENTS ")):
            assert locked == [uuid.UUID(family)], "row locks must follow the rollup-state lock"
            mutations.append(statement)

    monkeypatch.setattr(svc, "_locked_rollup_state", lock)
    async with db.SessionLocal() as session:
        engine = session.get_bind()
    event.listen(engine, "before_cursor_execute", before_write)
    try:
        if operation == "patch":
            response = await rclient.patch(
                f"/families/{family}/measurements/{rid}", headers=_auth(token), json={"value": 65}
            )
            assert response.status_code == 200, response.text
        elif operation == "delete":
            response = await rclient.delete(
                f"/families/{family}/measurements/{rid}", headers=_auth(token)
            )
            assert response.status_code == 204, response.text
        else:
            response = await rclient.delete(
                f"/families/{family}/measurements",
                headers=_auth(token),
                params={"member_id": member, "source": "manual"},
            )
            assert response.status_code == 204, response.text
        assert mutations
    finally:
        event.remove(engine, "before_cursor_execute", before_write)


async def test_primary_and_mirror_lock_all_families_before_refresh(rclient, monkeypatch):
    token, family, member = await _ctx(rclient, "rollup-lock-order@example.com")
    other = await legacy_create_unit(
        rclient,
        "/units",
        headers=_auth(token),
        json={"name": "Other", "password": "correct horse battery staple"},
    )
    assert other.status_code == 201, other.text
    families = sorted([uuid.UUID(family), uuid.UUID(other.json()["id"])])
    # Write into the larger id: primary-first acquisition is deliberately the wrong order.
    family = str(families[-1])
    members = (await rclient.get(f"/families/{family}/members", headers=_auth(token))).json()
    member = next(m["id"] for m in members if m["is_self"])
    locked = []
    original_lock, original_refresh = svc._locked_rollup_state, svc._refresh_rollups

    async def record_lock(session, fid):
        result = await original_lock(session, fid)
        locked.append(fid)
        return result

    async def check_refresh(session, **kwargs):
        assert list(dict.fromkeys(locked)) == families
        await original_refresh(session, **kwargs)

    monkeypatch.setattr(svc, "_locked_rollup_state", record_lock)
    monkeypatch.setattr(svc, "_refresh_rollups", check_refresh)

    for preview in (False, True):
        locked.clear()
        date = "2024-03-02" if preview else "2024-03-01"
        response = await rclient.post(
            f"/families/{family}/measurements/import" + ("/preview" if preview else ""),
            headers=_auth(token),
            data={"member_id": member, "format" if preview else "fmt": "csv"},
            files={
                "file": ("a.csv", f"metric,value,unit,date\nheart rate,63,bpm,{date}\n".encode())
            },
        )
        assert response.status_code == 201, response.text
        if preview:
            response = await rclient.post(
                f"/families/{family}/measurements/import/{response.json()['run_id']}/commit",
                headers=_auth(token),
            )
            assert response.status_code == 200, response.text
        assert list(dict.fromkeys(locked)) == families

    locked.clear()
    integration_id = await _make_integration(
        family,
        member,
        {"access_token": "test"},
        "polar",
        connected_by_user_id=await _creator_user_id(family),
    )
    at = datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=1)
    assert (await put(integration_id, [sample(at, 60)])).created == 1
    assert list(dict.fromkeys(locked)) == families
    locked.clear()
    await rclient.get(f"/families/{other.json()['id']}/members", headers=_auth(token))
    with holding_keys(*families):
        assert (await put(integration_id, [sample(at, 65)])).updated == 1
    assert list(dict.fromkeys(locked)) == families
    reading = {"member_id": member, "metric_type": "heart_rate", "unit": "bpm", "value": 61}
    for path, body in [
        ("measurements", reading),
        ("measurements/batch", {"measurements": [reading]}),
        ("profile-sync", None),
    ]:
        locked.clear()
        response = await rclient.post(f"/families/{family}/{path}", headers=_auth(token), json=body)
        assert response.status_code in (200, 201), response.text
        assert list(dict.fromkeys(locked)) == families

    # A delete takes the mirrors with it: their families are locked before any refresh too.
    for bulk in (False, True):
        response = await rclient.post(
            f"/families/{family}/measurements", headers=_auth(token), json=reading
        )
        assert response.status_code == 201, response.text
        locked.clear()
        response = await rclient.delete(
            f"/families/{family}/measurements" + ("" if bulk else f"/{response.json()['id']}"),
            headers=_auth(token),
            params={"member_id": member, "source": "manual"} if bulk else {},
        )
        assert response.status_code == 204, response.text
        assert list(dict.fromkeys(locked)) == families

    # Coverage stays synchronous and complete in the family whose keys the request carries. The
    # copy in the other one is sealed without keys, so its cache waits for that family's own read.
    async with db.SessionLocal() as session:
        assert (await svc.rollup_coverage(session, uuid.UUID(family)))["complete"] is True
