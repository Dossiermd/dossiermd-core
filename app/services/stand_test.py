"""Active-stand test writes + the orthostatic summary (POTS evidence pack).

The delta helpers are pure (unit-tested); the summary decrypts a person's tests through an
already-open cipher (like ``hereditary``) so the caller owns the boundary + audit. This
organises the person's own measurements for a clinician — it is explicitly NOT a diagnosis.
"""

from __future__ import annotations

import datetime
import json
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.models.audit import AuditAction
from app.models.stand_test import StandTest
from app.security.boundary import open_family_cipher
from app.security.envelope import FamilyCipher
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal

# Adult criterion: a sustained HR rise ≥30 bpm on standing (≥40 for adolescents). Used only to
# COUNT how many tests meet it — never to assert a diagnosis.
POTS_THRESHOLD_BPM = 30

PAYLOAD_FIELDS = ("supine_hr", "readings", "symptoms", "salt", "fluids", "notes")


def _serialise(payload: dict) -> str:
    return json.dumps({k: payload.get(k) for k in PAYLOAD_FIELDS})


def orthostatic_deltas(payload: dict) -> dict | None:
    """Peak + sustained orthostatic delta (standing HR − supine HR) from a test's payload, or
    None if it lacks a supine HR / any standing reading. Pure."""
    supine = payload.get("supine_hr")
    readings = payload.get("readings") or []
    hrs = [r.get("hr") for r in readings if isinstance(r.get("hr"), int | float)]
    if not isinstance(supine, int | float) or not hrs:
        return None
    peak = max(hrs) - supine
    # "Sustained" ≈ the reading at/after 10 minutes standing, else the last reading.
    late = [
        r["hr"]
        for r in readings
        if isinstance(r.get("hr"), int | float) and (r.get("minute") or 0) >= 10
    ]
    sustained_hr = late[-1] if late else hrs[-1]
    return {"peak": peak, "sustained": sustained_hr - supine}


async def create_stand_test(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    taken_at: datetime.datetime,
    payload: dict,
    principal: Principal,
) -> StandTest:
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    test = StandTest(
        family_id=family_id, member_id=member_id, taken_at=taken_at, payload_ciphertext=b""
    )
    session.add(test)
    await session.flush()
    async with open_family_cipher(
        session, family_id, principal, reason="record stand test"
    ) as cipher:
        test.payload_ciphertext = cipher.encrypt_str(
            _serialise(payload), context=test.aad_context("payload_ciphertext")
        )
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.stand_test_create,
        family_id=family_id,
        resource=str(test.id),
    )
    return test


def decrypt_stand_test(cipher: FamilyCipher, test: StandTest) -> dict:
    if not test.payload_ciphertext:
        return {}
    return json.loads(
        cipher.decrypt_str(test.payload_ciphertext, context=test.aad_context("payload_ciphertext"))
    )


def orthostatic_summary(cipher: FamilyCipher, tests: list[StandTest]) -> dict:
    """Clinician-facing summary over a person's decrypted stand tests: count, average/max/latest
    peak delta, the fraction meeting the ≥30 bpm rise, and a per-test trend for charting. A
    monitoring snapshot — the HR values leave only as these derived stats."""
    entries: list[tuple[datetime.date, float, float | None]] = []
    for t in sorted(tests, key=lambda x: x.taken_at):
        d = orthostatic_deltas(decrypt_stand_test(cipher, t))
        if d is not None:
            entries.append((t.taken_at.date(), d["peak"], d["sustained"]))
    n = len(entries)
    if n == 0:
        return {"count": 0, "threshold": POTS_THRESHOLD_BPM, "trend": []}
    peaks = [e[1] for e in entries]
    meeting = sum(1 for p in peaks if p >= POTS_THRESHOLD_BPM)
    return {
        "count": n,
        "avg_peak_delta": round(sum(peaks) / n, 1),
        "max_peak_delta": round(max(peaks), 1),
        "latest_peak_delta": round(entries[-1][1], 1),
        "pct_meeting_threshold": round(100.0 * meeting / n, 1),
        "threshold": POTS_THRESHOLD_BPM,
        "trend": [{"date": d.isoformat(), "peak_delta": round(p, 1)} for d, p, _ in entries],
    }
