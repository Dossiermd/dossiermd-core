"""``measurements.written_by_user_id`` is indexed, for the SET NULL on login deletion."""

from __future__ import annotations

from app.models.measurement import Measurement

INDEX = "ix_measurements_written_by_user_id"


def test_the_model_indexes_the_writer_under_the_migration_s_name():
    column = Measurement.__table__.c.written_by_user_id
    assert column.index is True
    names = {i.name for i in Measurement.__table__.indexes if "written_by_user_id" in i.c}
    assert names == {INDEX}
