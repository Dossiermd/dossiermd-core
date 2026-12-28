from tests.account_acceptance import valid_acceptance
from tests.invitation_helpers import complete_invite_signup
from tests.recent_auth_cases import proof_headers


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str, password: str = "correct horse battery staple") -> dict:
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": password,
            "display_name": email.split("@")[0],
            "family_name": f"{email.split('@')[0]}'s unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _ctx(client, email: str) -> tuple[str, str]:
    token = (await _register(client, email))["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    return token, unit_id


async def _add_member(client, token, unit_id, name, label="Relative") -> dict:
    resp = await client.post(
        f"/families/{unit_id}/members",
        json={"display_name": name, "relationship_label": label},
        headers=_auth(token),
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _add_record(client, token, unit_id, member_id, title, rtype="condition") -> dict:
    resp = await client.post(
        f"/families/{unit_id}/records",
        json={"member_id": member_id, "record_type": rtype, "title": title},
        headers=_auth(token),
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _backup_then_erase(client, email: str) -> tuple[str, bytes, str]:
    """Make a family with a record, download its v2 backup + recovery code, erase it."""
    reg = await _register(client, email)
    token, code = reg["access_token"], reg["recovery_code"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    alice = await _add_member(client, token, unit_id, "Alice")
    await _add_record(client, token, unit_id, alice["id"], "Restorable")
    backup = await client.get(
        f"/families/{unit_id}/backup", headers=await proof_headers(client, _auth(token), unit_id)
    )
    assert backup.status_code == 200, backup.text
    assert backup.headers["content-type"] == "application/zip"
    erase = await client.post(
        f"/families/{unit_id}/erase",
        json={"password": "correct horse battery staple", "confirm": "DELETE"},
        headers=_auth(token),
    )
    assert erase.status_code == 202, erase.text
    return unit_id, backup.content, code


async def _add_co_member(client, owner_token, unit_id, email="co@example.com", *, mail) -> str:
    """Invite + accept a second, `member`-role login on the same family. Returns its
    access token."""
    invite = await client.post(
        f"/units/{unit_id}/invitations",
        json={"email": email, "role": "member"},
        headers=_auth(owner_token),
    )
    assert invite.status_code == 201, invite.text
    resp = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-accept",
        body={
            "acceptance": valid_acceptance(),
            "token": invite.json()["token"],
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["access_token"]


async def committed_rows():
    """Snapshot every installed table, including credentials, effects and encrypted data. Only the
    log of opened family keys is left out: a refused request keeps it."""
    from sqlalchemy import inspect, select

    from app import db
    from app.models import Base
    from app.models.audit import AuditAction, AuditLog

    def rows_of(name):
        rows = select(Base.metadata.tables[name])
        if name == AuditLog.__tablename__:
            rows = rows.where(AuditLog.action != AuditAction.key_unwrap)
        return rows

    async with db.SessionLocal() as session:
        connection = await session.connection()
        names = await connection.run_sync(lambda conn: inspect(conn).get_table_names())
        return {
            name: (await session.execute(rows_of(name))).all()
            for name in sorted(names)
            if name in Base.metadata.tables
        }
