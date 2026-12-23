"""The manifest an import accepts, for tests that build a small portable archive by hand."""

import uuid

from app.export import portable


def archive_manifest(family: object = None, **extra) -> dict:
    return {
        "format": portable.ARCHIVE_FORMAT,
        "schema_version": portable.SCHEMA_VERSION,
        "event_source_privacy": portable._EVENT_SOURCE_PRIVACY_VERSION,
        "family": {"id": str(family or uuid.uuid4())},
        **extra,
    }
