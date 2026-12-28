"""The device's half of a scheduled report: its password, and the copy sealed for each run.

The server never holds a schedule's password (ADR-0061). A device sends the material derived from
it, and seals the report before its date; the worker sends only a run that a device prepared.
"""

from __future__ import annotations

import json
import os
import secrets
import uuid
from typing import Any

from app.security import outward_seal as seal

_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
_keys: dict[str, seal.PasswordKeys] = {}


def sealed_keys(password: str) -> tuple[dict[str, str], seal.PasswordKeys]:
    """What the server is told of a password, and the keys that stay on the device."""
    salt = os.urandom(16)
    keys = seal.password_keys(password, salt)
    wrapped = seal.wrap_under_family_key(
        os.urandom(32), slot=seal.SLOT_STANDARD, secret=keys.pw_root, aad=b"test"
    )
    return {
        "kdf_salt": seal.b64u(salt),
        "kdf_params": seal.KDF_PARAMS,
        "auth_verifier": seal.b64u(keys.verifier),
        "wrapped_schedule_key": seal.b64u(wrapped),
    }, keys


async def set_schedule_password(
    client: Any, headers: dict[str, str], family_id: str, schedule_id: str
) -> tuple[str, dict[str, Any]]:
    """Make a password on the device and send its keys: ``(password, schedule)``."""
    password = "".join(secrets.choice(_ALPHABET) for _ in range(12))
    body, keys = sealed_keys(password)
    answer = await client.patch(
        f"/families/{family_id}/report-schedules/{schedule_id}",
        json={"sealed_keys": body},
        headers=headers,
    )
    assert answer.status_code == 200, answer.text
    _keys[schedule_id] = keys
    return password, answer.json()


async def prepare_run(
    client: Any, headers: dict[str, str], family_id: str, schedule_id: str
) -> dict[str, Any]:
    """Seal the next run's report, upload it and mark it ready to send."""
    schedule = f"/families/{family_id}/report-schedules/{schedule_id}"
    prepared = await client.post(f"{schedule}/runs/prepare", headers=headers)
    assert prepared.status_code == 201, prepared.text
    run = prepared.json()
    envelope = seal.seal(
        purpose="schedule",
        blob_id=uuid.UUID(run["blob_id"]),
        plaintext=seal.frame(
            seal.meta_json(
                as_of=run["as_of"],
                content_type="application/json",
                filename=None,
                subject_label=None,
            ),
            json.dumps(run["report"]).encode(),
        ),
        pw_root=_keys[schedule_id].pw_root,
    )
    stored = await client.put(
        f"/families/{family_id}/outward-blobs/{run['blob_id']}",
        content=envelope,
        headers={**headers, "content-type": "application/octet-stream"},
    )
    assert stored.status_code == 204, stored.text
    done = await client.post(f"{schedule}/runs/{run['run_id']}/activate", headers=headers)
    assert done.status_code == 204, done.text
    return run


async def ready_to_send(
    client: Any, headers: dict[str, str], family_id: str, schedule_id: str
) -> dict[str, Any]:
    """The schedule with a password and a prepared run, plus that ``password``."""
    password, schedule = await set_schedule_password(client, headers, family_id, schedule_id)
    await prepare_run(client, headers, family_id, schedule_id)
    return {**schedule, "password": password}


async def sent_report(client: Any, token: str, password: str) -> dict[str, Any] | None:
    """The report a recipient reads with this password; None if it is the wrong one."""
    opened = await client.post("/capabilities/open", json={"purpose": "report", "token": token})
    assert opened.status_code == 200, opened.text
    handle = {"X-Capability-Handle": opened.json()["handle"]}
    meta = (await client.post("/capabilities/report/meta", json={}, headers=handle)).json()
    keys = seal.password_keys(password, seal.b64u_decode(meta["kdf"]["salt"]))
    got = await client.post(
        "/capabilities/report/sealed",
        json={},
        headers={**handle, "X-Share-Auth": seal.b64u(keys.auth)},
    )
    if got.status_code == 401:
        return None
    assert got.status_code == 200, got.text
    _meta, body = seal.unframe(seal.open_envelope(got.content, pw_root=keys.pw_root))
    return json.loads(body)
