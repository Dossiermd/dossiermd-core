"""Native-enum name/value drift guard.

SQLAlchemy persists Python enum member NAMES for native (PG) ``Enum`` columns, while
our additive enum migrations write ``ALTER TYPE … ADD VALUE '<literal>'``. When a
member's name differs from its value it is ambiguous WHICH string the migration must
add — an earlier migration added the value ('class') while the ORM sends the name
('fitness_class'), breaking class-event inserts on PostgreSQL only (SQLite stores a
varchar, so the suite stayed green). An earlier migration fixed the type; this test makes
the class of bug impossible to reintroduce: every member of an enum used natively
must have name == value. High-churn enums deliberately stored ``native_enum=False``
(varchar) are exempt by construction — only natively-mapped enums are checked.
"""

import enum

import pytest
from sqlalchemy import Enum as SAEnum

from app.models.base import Base

# name != value pairs that predate the guard and are already covered by an explicit
# ADD VALUE migration for the NAME. Never grow this list — pick name == value.
_GRANDFATHERED = {("EventType", "fitness_class")}


def _native_enum_types() -> set[type[enum.Enum]]:
    found: set[type[enum.Enum]] = set()
    for table in Base.metadata.tables.values():
        for col in table.columns:
            t = col.type
            if isinstance(t, SAEnum) and t.native_enum and t.enum_class is not None:
                found.add(t.enum_class)
    return found


def test_native_enum_members_have_name_equal_value() -> None:
    natives = _native_enum_types()
    assert natives, "expected at least one natively-mapped enum (EventType)"
    drifted = [
        (e.__name__, m.name, m.value)
        for e in sorted(natives, key=lambda c: c.__name__)
        for m in e
        if m.name != m.value and (e.__name__, m.name) not in _GRANDFATHERED
    ]
    if drifted:
        pytest.fail(
            "Native-enum members whose name != value (ambiguous vs ADD VALUE "
            f"migrations — see tests/test_enum_drift.py docstring): {drifted}"
        )
