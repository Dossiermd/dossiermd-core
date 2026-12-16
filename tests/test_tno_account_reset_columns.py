"""The two reset-staging columns on ``users``."""

from __future__ import annotations

from app.models import Base

COLUMNS = {"staged_credential", "rekeyed_family_wraps"}


def test_the_model_stores_nothing_as_sql_null():
    """``IS NOT NULL`` finds staged resets only if an empty stage is SQL NULL, not JSON null."""
    for name in COLUMNS:
        column = Base.metadata.tables["users"].c[name]
        assert column.nullable and column.type.none_as_null is True
