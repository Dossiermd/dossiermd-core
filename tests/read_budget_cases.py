"""Shared read-budget fixtures (test-only)."""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.exercise import ExerciseCatalogItem
from app.models.family import Family
from app.models.nutrition import FoodCatalogItem
from app.models.supplement import SupplementCatalogItem

CATALOGUE_KINDS = ("food", "supplement", "exercise")

#: Names every adapter seeds in each provenance group, so a literal search has a real hit.
SPECIAL_NAMES = ("100% juice", "a_b drink", "a\\b mix", "a%b bar", "mi", "é水 tea", "İİ pill")


@contextlib.contextmanager
def capture_sql(session: AsyncSession) -> Iterator[list[str]]:
    """Record every statement the session's engine actually sends."""
    statements: list[str] = []
    engine = session.get_bind()

    def hook(conn, cursor, statement, parameters, context, executemany):  # noqa: ANN001
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", hook)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", hook)


@dataclass
class CatalogueAnswer:
    result_names: list[str]
    result_ids: set[uuid.UUID]
    scope_header: str
    statements: list[str]
    imported_ids: set[uuid.UUID] = field(default_factory=set)
    other_family_ids: list[uuid.UUID] = field(default_factory=list)

    @property
    def every_like_has_escape(self) -> bool:
        likes = [s for s in self.statements if " LIKE " in s.upper()]
        return bool(likes) and all(
            s.upper().count(" LIKE ") == s.upper().count(" ESCAPE ") for s in likes
        )

    @property
    def rank_input_has_sql_limits(self) -> bool:
        main = [s for s in self.statements if "catalog_items" in s]
        # The two candidate subqueries each carry their own LIMIT, plus the outer one.
        return bool(main) and all(s.upper().count("LIMIT") >= 3 for s in main)


class CatalogueCase:
    """One adapter over the real ``search_catalog`` of a catalogue."""

    def __init__(self, session: AsyncSession, kind: str) -> None:
        self.session = session
        self.kind = kind
        self.family_id = uuid.uuid4()
        self.other_family_id = uuid.uuid4()
        self.imported: set[uuid.UUID] = set()
        self.other: set[uuid.UUID] = set()

    def _model(self):  # noqa: ANN202
        return {
            "food": FoodCatalogItem,
            "supplement": SupplementCatalogItem,
            "exercise": ExerciseCatalogItem,
        }[self.kind]

    def _item(self, name: str, *, family_id: uuid.UUID | None, source: str):  # noqa: ANN202
        model = self._model()
        kw: dict = {"id": uuid.uuid4(), "name": name, "family_id": family_id, "source": source}
        if self.kind == "food":
            kw.update(serving_qty=100, serving_unit="g")
        return model(**kw)

    async def seed(self, *, own: int = 300, curated: int = 300, imported: int = 1_001) -> None:
        self.session.add_all(
            [Family(id=self.family_id, name="A"), Family(id=self.other_family_id, name="B")]
        )
        await self.session.flush()
        import_source = {"food": "off", "supplement": "dsld", "exercise": "free_exercise_db"}
        rows = []
        for i in range(own):
            rows.append(self._item(f"own milk {i:04d}", family_id=self.family_id, source="custom"))
        for i in range(curated):
            rows.append(self._item(f"curated milk {i:04d}", family_id=None, source="seed"))
        for i in range(imported):
            item = self._item(
                f"imported milk {i:04d}", family_id=None, source=import_source[self.kind]
            )
            self.imported.add(item.id)
            rows.append(item)
        for name in SPECIAL_NAMES:
            rows.append(self._item(f"own {name}", family_id=self.family_id, source="custom"))
            rows.append(self._item(f"curated {name}", family_id=None, source="seed"))
            item = self._item(f"imported {name}", family_id=None, source=import_source[self.kind])
            self.imported.add(item.id)
            rows.append(item)
        for i in range(20):
            item = self._item(f"other milk {i}", family_id=self.other_family_id, source="custom")
            self.other.add(item.id)
            rows.append(item)
        self.session.add_all(rows)
        await self.session.flush()

    async def search(self, query: str) -> CatalogueAnswer:
        from app.services import exercise, nutrition, supplement
        from app.services.catalogue_budget import catalogue_scope

        fn = {"food": nutrition, "supplement": supplement, "exercise": exercise}[self.kind]
        with capture_sql(self.session) as statements:
            rows = await fn.search_catalog(self.session, self.family_id, query)
        ids = {item.id for item, _ in rows}
        return CatalogueAnswer(
            result_names=[item.name for item, _ in rows],
            result_ids=ids,
            scope_header=catalogue_scope(query),
            statements=statements,
            imported_ids=ids & self.imported,
            other_family_ids=sorted(ids & self.other),
        )


# --- Measurement read budgets ------------------------------------------------------

#: Fixed clock for the oracles (never date.today()).
D2_NOW = __import__("datetime").datetime(2026, 10, 16, 12, 0, tzinfo=__import__("datetime").UTC)


async def seed_junk_rows(
    family_id, member_id, n: int, *, start=None, step_seconds: int = 60, metric=None
) -> None:
    """Insert ``n`` heart-rate rows whose ciphertext is NOT decryptable: a read that decrypts
    even one of them fails, so a passing refusal proves zero row decrypts."""
    import datetime

    from sqlalchemy import insert

    import app.db as db
    from app.models.measurement import Measurement, MetricType, ObservationSource

    start = start or (D2_NOW - datetime.timedelta(days=200))
    async with db.SessionLocal() as session:
        for lo in range(0, n, 10_000):
            await session.execute(
                insert(Measurement),
                [
                    {
                        "id": uuid.uuid4(),
                        "family_id": family_id,
                        "member_id": member_id,
                        "metric_type": metric or MetricType.heart_rate,
                        "unit": "bpm",
                        "measured_at": start + datetime.timedelta(seconds=i * step_seconds),
                        "source": ObservationSource.device,
                        "value_ciphertext": b"not-a-ciphertext",
                    }
                    for i in range(lo, min(n, lo + 10_000))
                ],
            )
        await session.commit()


async def seed_chunk(
    family_id, member_id, n: int, *, start, real: bool = True, count: int | None = None
) -> uuid.UUID:
    """One heart-rate chunk of ``n`` samples a second apart. ``real=False`` stores junk
    ciphertext (any decrypt fails); ``count`` forges the Tier-0 count."""
    import datetime

    import app.db as db
    from app.models.measurement import MeasurementChunk, MetricType, ObservationSource
    from app.security.principal import Principal
    from app.services.measurement_codec import ChunkSample, pack_samples
    from tests.device_transport import open_family_cipher

    end = start + datetime.timedelta(seconds=max(n - 1, 0))
    chunk = MeasurementChunk(
        id=uuid.uuid4(),
        family_id=family_id,
        member_id=member_id,
        metric_type=MetricType.heart_rate,
        day=start.date(),
        start_at=start,
        end_at=end,
        count=n if count is None else count,
        source=ObservationSource.device,
        unit="bpm",
    )
    async with db.SessionLocal() as session:
        if real:
            samples = [
                ChunkSample(start + datetime.timedelta(seconds=i), 60.0 + i % 40, None)
                for i in range(n)
            ]
            async with open_family_cipher(
                session, family_id, Principal.worker("d2-seed"), reason="seed"
            ) as cipher:
                chunk.payload_ciphertext = cipher.encrypt(
                    pack_samples(samples), context=chunk.aad_context("payload_ciphertext")
                )
        else:
            chunk.payload_ciphertext = b"not-a-ciphertext"
        session.add(chunk)
        await session.commit()
    return chunk.id


# --- History pages -----------------------------------------------------------------


async def seed_newborn_logs(
    family_id, member_id, n: int, *, at=None, junk_ids: frozenset[int] = frozenset(), size: int = 0
) -> list[uuid.UUID]:
    """``n`` newborn logs; every log at the same instant when ``at`` is given (tied dates).
    Indices in ``junk_ids`` get undecryptable ciphertext; ``size`` pads it to that many bytes."""
    import datetime
    import json

    import app.db as db
    from app.models.newborn import NewbornLog
    from app.security.principal import Principal
    from tests.device_transport import open_family_cipher

    base = at or (D2_NOW - datetime.timedelta(days=10))
    ids: list[uuid.UUID] = []
    async with db.SessionLocal() as session:
        async with open_family_cipher(
            session, family_id, Principal.worker("d2-seed"), reason="seed"
        ) as cipher:
            for i in range(n):
                log = NewbornLog(
                    id=uuid.uuid4(),
                    family_id=family_id,
                    member_id=member_id,
                    kind="feed",
                    started_at=base if at is not None else base + datetime.timedelta(minutes=i),
                )
                if i in junk_ids:
                    log.payload_ciphertext = b"x" * max(size, 16)
                else:
                    log.payload_ciphertext = cipher.encrypt_str(
                        json.dumps({"notes": f"n{i}"}),
                        context=log.aad_context("payload_ciphertext"),
                    )
                ids.append(log.id)
                session.add(log)
        await session.commit()
    return ids


async def walk_history(
    client, path: str, headers: dict, *, limit: int = 100, **params
) -> list[str]:
    """Follow X-Next-Cursor to the end, refusing repeats and non-200 answers."""
    seen: list[str] = []
    tokens: set[str] = set()
    cursor = None
    while True:
        query = {**params, "limit": limit}
        if cursor:
            query["cursor"] = cursor
        answer = await client.get(path, params=query, headers=headers)
        assert answer.status_code == 200, answer.text[:300]
        seen.extend(row["id"] for row in answer.json())
        cursor = answer.headers.get("x-next-cursor")
        if cursor is None:
            return seen
        assert cursor not in tokens, "repeated cursor"
        tokens.add(cursor)


# --- Reminder batches --------------------------------------------------------------

D2_TODAY = D2_NOW.date()


def reminder_event(family_id, member_id, *, event_id=None, **fields):
    """A calendar event with UNDECRYPTABLE title ciphertext: automatic roll/generation must
    never select or decrypt it."""
    from app.models.schedule import CalendarEvent, EventType, RecurrenceUnit

    defaults = {
        "event_type": EventType.measurement,
        "scheduled_for": D2_TODAY,
        "reminder_days_before": 0,
        "recurrence_interval": 1,
        "recurrence_unit": RecurrenceUnit.day,
    }
    defaults.update(fields)
    return CalendarEvent(
        id=event_id or uuid.uuid4(),
        family_id=family_id,
        member_id=member_id,
        title_ciphertext=b"not-a-ciphertext",
        **defaults,
    )


async def reminder_family(session, *, deceased: bool = False):
    from app.models.family import Family, FamilyMember

    family = Family(id=uuid.uuid4(), name="R")
    session.add(family)
    await session.flush()
    living = FamilyMember(id=uuid.uuid4(), family_id=family.id, display_name="A")
    dead = FamilyMember(id=uuid.uuid4(), family_id=family.id, display_name="B", is_deceased=True)
    session.add_all([living, dead])
    await session.flush()
    return family.id, living.id, dead.id


async def drain_reminders(session, family_id, *, phase: str, passes: int = 20):
    """Run batches (committing each, like the worker) until a pass wraps with nothing new."""
    from app.security.principal import Principal
    from app.services.schedule import process_reminder_batch

    batches = []
    for _ in range(passes):
        batch = await process_reminder_batch(
            session,
            family_id,
            D2_TODAY,
            Principal.worker("reminders"),
            now=D2_NOW,
            phase=phase,
        )
        await session.commit()
        batches.append(batch)
        if not batch.may_have_more and not batch.generated_ids and not batch.advanced:
            break
    return batches


# --- Direct (non-paginated) clinical readers ---------------------------------------


async def seed_lab_results(family_id, member_id, analyte: str, n: int, *, size: int = 32):
    """``n`` results of ``analyte`` (one panel) with JUNK ciphertext of ``size`` bytes: a
    reader that refuses before decrypting passes; one that decrypts any of them fails."""
    import datetime

    import app.db as db
    from app.models.lab import LabPanel, LabResult

    day = D2_TODAY - datetime.timedelta(days=5)
    async with db.SessionLocal() as session:
        panel = LabPanel(
            id=uuid.uuid4(),
            family_id=family_id,
            member_id=member_id,
            panel_type="custom",
            collected_on=day,
            panel_name_ciphertext=b"junk",
        )
        session.add(panel)
        await session.flush()
        session.add_all(
            LabResult(
                id=uuid.uuid4(),
                panel_id=panel.id,
                family_id=family_id,
                member_id=member_id,
                analyte=analyte,
                collected_on=day,
                data_ciphertext=b"j" * size,
            )
            for _ in range(n)
        )
        await session.commit()


async def seed_junk_episodes(family_id, member_id, n: int, *, size: int = 32):
    import datetime

    import app.db as db
    from app.models.episode import Episode

    async with db.SessionLocal() as session:
        session.add_all(
            Episode(
                id=uuid.uuid4(),
                family_id=family_id,
                member_id=member_id,
                started_at=D2_NOW - datetime.timedelta(days=2, minutes=i),
                payload_ciphertext=b"j" * size,
            )
            for i in range(n)
        )
        await session.commit()
