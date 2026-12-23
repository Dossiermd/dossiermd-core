"""Populate every archived enum column with an explicit non-default value."""

import datetime as dt
import uuid

from sqlalchemy import Enum

from app.backup.archive import BACKUP_TABLES
from app.models.annotation import MeasurementAnnotation
from app.models.document import Document, DocumentCollection
from app.models.dose import DoseLog
from app.models.family import FamilyMember
from app.models.lab import LabPanel
from app.models.measurement import HealthDataSource, Measurement, MeasurementChunk
from app.models.metric_range import MetricRange
from app.models.nutrition import FoodEntry, MealPhoto, MealPreset
from app.models.record import MedicalRecord
from app.models.relationship import MemberRelationship
from app.models.schedule import CalendarEvent, EventType
from app.models.sleep import SleepEntry
from app.services.measurement_codec import ChunkSample, pack_samples
from tests.crypto_write_cases import PRINCIPAL, seed_crypto_family
from tests.device_transport import open_family_cipher


async def seed_all_backup_enums(session):
    seed = await seed_crypto_family(session)
    at = dt.datetime(2026, 1, 15, 12, tzinfo=dt.UTC)
    member = await session.get(FamilyMember, seed.member_id)
    other = FamilyMember(
        id=uuid.uuid4(), family_id=seed.family_id, display_name="Synthetic relative"
    )
    session.add(other)
    await session.flush()
    rows = [member]
    specifications = [
        (MemberRelationship, dict(from_member_id=member.id, to_member_id=other.id)),
        (MedicalRecord, {}),
        (DocumentCollection, dict(name="Synthetic collection")),
        (Document, dict(filename="synthetic.txt", content_type="text/plain", size_bytes=2)),
        (HealthDataSource, dict(label="Synthetic source")),
        (Measurement, dict(measured_at=at)),
        (MeasurementChunk, dict(day=at.date(), start_at=at, end_at=at, count=1)),
        (MetricRange, {}),
        (MeasurementAnnotation, dict(at=at)),
        (DoseLog, dict(taken_at=at)),
        (SleepEntry, dict(night_of=at.date())),
        (CalendarEvent, dict(scheduled_for=at.date())),
        (LabPanel, dict(panel_type="custom", collected_on=at.date())),
        (MealPhoto, dict(logged_on=at.date())),
        (FoodEntry, dict(logged_on=at.date())),
        (MealPreset, dict(name="Synthetic preset")),
    ]
    async with open_family_cipher(session, seed.family_id, PRINCIPAL, reason="enum fixtures") as c:
        for model, fields in specifications:
            values = dict(id=uuid.uuid4(), family_id=seed.family_id, **fields)
            if "member_id" in model.__table__.columns:
                values["member_id"] = member.id
            row = model(**values)
            for column in model.__table__.columns:
                if not column.key.endswith("_ciphertext"):
                    continue
                if model is Measurement and column.key == "value_ciphertext":
                    payload = b'{"value": 70.0, "value2": null}'
                elif model is MeasurementChunk and column.key == "payload_ciphertext":
                    payload = pack_samples([ChunkSample(at, 70.0, None)])
                elif not column.nullable:
                    payload = b"{}"
                else:
                    continue
                setattr(row, column.key, c.encrypt(payload, context=row.aad_context(column.key)))
            rows.append(row)
        for row in rows:
            for column in row.__table__.columns:
                if isinstance(column.type, Enum):
                    choices = list(column.type.enum_class)
                    default = getattr(column.default, "arg", None)
                    value = next(v for v in reversed(choices) if v != default)
                    if column.key == "event_type":
                        value = EventType.fitness_class
                    setattr(row, column.key, value)
            session.add(row)
        await session.flush()
    expected = {
        (row.__tablename__, column.key): (row.id, getattr(row, column.key))
        for row in rows
        for column in row.__table__.columns
        if isinstance(column.type, Enum)
    }
    all_columns = {
        (model.__tablename__, column.key)
        for model, _, _ in BACKUP_TABLES
        for column in model.__table__.columns
        if isinstance(column.type, Enum)
    }
    assert set(expected) == all_columns, "add the new archived enum to this round-trip fixture"
    await session.commit()
    return seed, expected
