"""Real source-row/family freezes: both orders, HTTP consumers and raw SQL retirement."""

import asyncio
import uuid
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.hub import Hub
from app.models.report import ProfileShareLink
from tests.capability_client import report_content
from tests.capability_helpers import open_handle
from tests.hub_helpers import add_condition, auth, ctx, enable_flag
from tests.report_review_cases import (  # noqa: F401 — enforced_mode is a fixture
    enforced_mode,
    review_token,
)
from tests.test_hub_share import make_hub, mint

# Every mint here is reviewed first, and a review binds an enforced session.
pytestmark = [
    pytest.mark.pg,
    pytest.mark.pg_race,
    pytest.mark.asyncio,
    pytest.mark.usefixtures("enforced_mode", "hub_copies"),
]
_actor = ContextVar("hub_privacy_racer", default=None)


@dataclass
class HubRaceResult:
    blocking_edge_observed: bool
    status: int
    boundary_opens: int
    minted_link_id: str | None
    inherited_private: bool
    record_id: uuid.UUID | None
    revoked: bool
    response_text: str


async def run_hub_privacy_race(pg_race, pg_client, monkeypatch, *, first, operation, mutation):
    token, fid, mid = await ctx(pg_client, f"hub-race-{uuid.uuid4().hex}@example.com")
    await enable_flag("hub_builder")
    standalone = mutation == "raw_hub_private"
    record = None if standalone else await add_condition(pg_client, token, fid, mid, "Asthma")
    hub = await make_hub(pg_client, token, fid, mid, [], record_id=record)
    if operation == "revert":
        virtual = (
            await pg_client.get(f"/families/{fid}/hubs/r:{record}:0", headers=auth(token))
        ).json()
        result = await pg_client.put(
            f"/families/{fid}/hubs/{virtual['id']}",
            json={
                "version": virtual["version"],
                "title": virtual["title"],
                "default_window": virtual["default_window"],
                "tiles": virtual["tiles"],
            },
            headers=auth(token),
        )
        assert result.status_code == 200, result.text
        hub = result.json()
    shared = await mint(pg_client, token, fid, mid, hub["id"], password_protect=False)
    assert shared.status_code == 201, shared.text
    link_token = shared.json()["token"]
    # The public reader holds an opened handle (opened while the link was live);
    # its POST action rechecks the stored source authority inside the race.
    handle = await open_handle(pg_client, "report", link_token)
    # The racing mint carries a receipt reviewed before the race, so only the mint's
    # own transaction meets the mutation (the preview is not part of the race).
    receipt = (
        await review_token(pg_client, fid, mid, {"hub_ref": hub["id"]}, auth(token))
        if operation == "mint"
        else None
    )
    if operation == "unlink":
        # The persisted bit must survive a later public-source unlink/flip race.
        for private in (True, False):
            changed = await pg_client.patch(
                f"/families/{fid}/records/{record}",
                json={"exclude_from_processing": private},
                headers=auth(token),
            )
            assert changed.status_code == 200, changed.text
    release, locked = asyncio.Event(), asyncio.Event()
    started = {name: asyncio.Event() for name in ("operation", "mutation")}
    pids, boundary = {}, []
    originals = {name: getattr(AsyncSession, name) for name in ("scalar", "execute")}

    def traced(name):
        async def call(session, statement, *args, **kwargs):
            actor = _actor.get()
            if actor:
                # Every call: the reviewed mint checks its receipt in a pre-check transaction
                # and resumes on another pooled backend, so the pid is the backend issuing THIS
                # statement — the one that waits or holds below.
                pids[actor] = await originals["scalar"](session, text("SELECT pg_backend_pid()"))
                started[actor].set()
            value = await originals[name](session, statement, *args, **kwargs)
            source_lock = getattr(statement, "_for_update_arg", None) is not None and any(
                getattr(t, "name", None) == ("hubs" if standalone else "medical_records")
                for t in statement.get_final_froms()
            )
            if actor == first and source_lock and not locked.is_set():
                locked.set()
                await release.wait()
            return value

        return call

    for name in originals:
        monkeypatch.setattr(AsyncSession, name, traced(name))
    from app.api import hubs, members
    from app.services import report_share
    from app.services.hubs import resolve

    for module in (hubs, members, report_share, resolve):
        original = module.open_family_cipher

        def tracked(original):
            @asynccontextmanager
            async def opening(*args, **kwargs):
                if _actor.get() == "operation":
                    boundary.append(kwargs.get("reason"))
                async with original(*args, **kwargs) as cipher:
                    yield cipher

            return opening

        monkeypatch.setattr(module, "open_family_cipher", tracked(original))

    async def operate():
        if first != "operation":
            await locked.wait()
        marker = _actor.set("operation")
        try:
            if operation == "mint":
                return await pg_client.post(
                    f"/families/{fid}/members/{mid}/report-links",
                    json={"hub_ref": hub["id"], "password_protect": False, "review_token": receipt},
                    headers=auth(token),
                )
            if operation in ("public_meta", "public_read"):
                return await pg_client.post(
                    "/capabilities/report/" + ("meta" if operation == "public_meta" else "content"),
                    json={},
                    headers={"X-Capability-Handle": handle},
                )
            if operation == "preview":
                return await pg_client.get(
                    f"/families/{fid}/hubs/{hub['id']}/share-preview", headers=auth(token)
                )
            if operation == "print":
                return await pg_client.post(
                    f"/families/{fid}/members/{mid}/hub-data",
                    json={"hub_id": hub["id"], "egress": True},
                    headers=auth(token),
                )
            if operation == "revert":
                return await pg_client.delete(
                    f"/families/{fid}/hubs/{hub['id']}?revert=true", headers=auth(token)
                )
            if operation in {"update", "unlink"}:
                return await pg_client.put(
                    f"/families/{fid}/hubs/{hub['id']}",
                    json={
                        "version": hub["version"],
                        "title": "Clinic view",
                        "tiles": [],
                        "default_window": hub["default_window"],
                        **({"record_id": None} if operation == "unlink" else {}),
                    },
                    headers=auth(token),
                )
            return await pg_client.put(
                f"/families/{fid}/hubs/r:{record}:0",
                json={
                    "version": 0,
                    "title": "Clinic view",
                    "tiles": [],
                    "default_window": {"preset": "90d"},
                },
                headers=auth(token),
            )
        finally:
            _actor.reset(marker)

    async def mutate():
        if first != "mutation":
            await locked.wait()
        marker = _actor.set("mutation")
        try:
            if mutation.startswith("service"):
                if mutation.endswith("delete"):
                    private = await pg_client.patch(
                        f"/families/{fid}/records/{record}",
                        json={"exclude_from_processing": True},
                        headers=auth(token),
                    )
                    assert private.status_code == 200, private.text
                    response = await pg_client.delete(
                        f"/families/{fid}/records/{record}", headers=auth(token)
                    )
                    assert response.status_code == 204, response.text
                else:
                    response = await pg_client.patch(
                        f"/families/{fid}/records/{record}",
                        json={"exclude_from_processing": True},
                        headers=auth(token),
                    )
                    assert response.status_code == 200, response.text
            else:
                from app.models.record import MedicalRecord

                async with pg_race.participant("raw-source") as participant:
                    session = participant.session
                    if standalone:
                        await session.execute(
                            select(Hub.id).where(Hub.id == uuid.UUID(hub["id"])).with_for_update()
                        )
                        await session.execute(
                            text("UPDATE hubs SET inherited_private=true WHERE id=:id"),
                            {"id": uuid.UUID(hub["id"])},
                        )
                        await session.commit()
                        return
                    await session.execute(
                        select(MedicalRecord.id).where(MedicalRecord.id == record).with_for_update()
                    )
                    # Exercise the erasure sweep's actual bulk deletion helper.
                    if mutation.endswith("delete"):
                        await session.execute(
                            text(
                                "UPDATE medical_records SET exclude_from_processing=true WHERE id=:id"
                            ),
                            {"id": record},
                        )
                    if mutation.endswith("delete"):
                        from app.services.erasure.sweep import delete_where

                        await delete_where(
                            session, MedicalRecord.__table__, MedicalRecord.id == record, {}
                        )
                    else:
                        await session.execute(
                            text(
                                "UPDATE medical_records SET exclude_from_processing=true WHERE id=:id"
                            ),
                            {"id": record},
                        )
                    await session.commit()
        finally:
            _actor.reset(marker)

    async def witness():
        await locked.wait()
        other = "mutation" if first == "operation" else "operation"
        await started[other].wait()
        await pg_race.assert_blocked(lambda: pids[other], lambda: pids[first])
        release.set()

    response, _, _ = await pg_race.run(operate, mutate, witness)
    async with pg_race.observer() as observer:
        row = await observer.get(Hub, uuid.UUID(hub["id"]))
        links = list(
            await observer.scalars(
                select(ProfileShareLink).where(ProfileShareLink.family_id == fid)
            )
        )
        assert links and all(link.revoked_at is not None for link in links)
        # Revert may remove a formerly public saved row; its aliases remain retired.
        assert row is None or row.inherited_private
        inherited, source = (True, None) if row is None else (row.inherited_private, row.record_id)
    for again in (
        await report_content(pg_client, link_token),
        await pg_client.post(
            "/capabilities/report/content", json={}, headers={"X-Capability-Handle": handle}
        ),
    ):
        assert (
            again.status_code == 404
            and "Asthma" not in again.text
            and "Clinic view" not in again.text
        )
        assert "no-store" in again.headers["cache-control"]
    if first == "mutation" and operation in (
        "mint",
        "print",
        "preview",
        "public_meta",
        "public_read",
    ):
        assert not boundary
        expected = 404 if operation.startswith("public") else 200 if operation == "preview" else 409
        # The erasure sweep's bulk delete removes the saved hub with its source, so the
        # operation may find no hub at all (404): still a refusal with no PHI opened.
        accepted = {expected, 404} if mutation == "raw_delete" else {expected}
        assert response.status_code in accepted, response.text
        if operation == "preview" and response.status_code == 200:
            assert response.json()["blocked"] is True
    return HubRaceResult(
        True,
        response.status_code,
        len(boundary),
        response.json().get("id") if response.status_code == 201 else None,
        inherited,
        source,
        True,
        response.text,
    )


@pytest.mark.parametrize("first", ["operation", "mutation"])
@pytest.mark.parametrize(
    "operation", ["mint", "public_meta", "public_read", "preview", "print", "materialize", "revert"]
)
@pytest.mark.parametrize(
    "mutation", ["service_private", "service_delete", "raw_private", "raw_delete"]
)
async def test_hub_source_race(
    pg_race, pg_client, monkeypatch, frozen_app_clock, first, operation, mutation
):
    result = await run_hub_privacy_race(
        pg_race, pg_client, monkeypatch, first=first, operation=operation, mutation=mutation
    )
    assert result.blocking_edge_observed and result.inherited_private and result.revoked


@pytest.mark.parametrize("first", ["operation", "mutation"])
async def test_standalone_update_locks_the_hub_row(
    pg_race, pg_client, monkeypatch, frozen_app_clock, first
):
    result = await run_hub_privacy_race(
        pg_race, pg_client, monkeypatch, first=first, operation="update", mutation="raw_hub_private"
    )
    assert result.status == 200 and result.inherited_private and result.record_id is None


@pytest.mark.parametrize("first", ["operation", "mutation"])
async def test_unlink_private_source_preserves_ancestry(
    pg_race, pg_client, monkeypatch, frozen_app_clock, first
):
    result = await run_hub_privacy_race(
        pg_race, pg_client, monkeypatch, first=first, operation="unlink", mutation="raw_private"
    )
    assert result.status == 200 and result.record_id is None
