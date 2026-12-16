import uuid

from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class SampleExtensionNote(Base):
    __tablename__ = "sample_extension_notes"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
