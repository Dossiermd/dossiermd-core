"""Person-creation admission.

``PersonCreationDaily`` counts the NEW people one login introduced on one UTC day, across
every family it belongs to. It deliberately has no FK at all: erasing a person, a family or
the login must never refund or rewrite the allowance (deletion is not a reset), and the row
is an opaque id + day + count that the retention sweep removes two complete UTC days after
its day. Short-lived abuse metadata: no PHI, never part of a family backup or archive.
"""

from __future__ import annotations

import datetime
import uuid

from sqlalchemy import CheckConstraint, Date, Integer, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

PERSON_CREATION_DAILY_LIMIT = 20


class PersonCreationDaily(Base):
    __tablename__ = "person_creation_daily"

    actor_user_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    utc_day: Mapped[datetime.date] = mapped_column(Date, primary_key=True)
    created_count: Mapped[int] = mapped_column(Integer, default=0)

    __table_args__ = (
        CheckConstraint(
            f"created_count >= 0 AND created_count <= {PERSON_CREATION_DAILY_LIMIT}",
            name="ck_person_creation_daily_count",
        ),
    )
