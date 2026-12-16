"""sample extension baseline

Revision ID: sample_0001
Revises:
"""

from __future__ import annotations

from alembic import op

revision = "sample_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    from tests.fixtures.sample_extension.models import SampleExtensionNote

    SampleExtensionNote.__table__.create(bind=op.get_bind(), checkfirst=True)


def downgrade() -> None:
    from tests.fixtures.sample_extension.models import SampleExtensionNote

    SampleExtensionNote.__table__.drop(bind=op.get_bind(), checkfirst=True)
