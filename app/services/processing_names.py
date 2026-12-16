"""Opaque format hints for scanner/parser diagnostics, shared by uploads and Email in."""

from __future__ import annotations

import uuid
from pathlib import PurePath

# Fixed format hints only: extract.py also routes CDA/text by .cdax/.md/.log.
# Never propagate an arbitrary filename suffix into scanner or sandbox diagnostics.
_PROCESSING_EXTENSIONS = frozenset(
    {
        ".pdf",
        ".jpg",
        ".jpeg",
        ".png",
        ".gif",
        ".webp",
        ".heic",
        ".tif",
        ".tiff",
        ".bmp",
        ".txt",
        ".csv",
        ".md",
        ".log",
        ".doc",
        ".docx",
        ".xls",
        ".xlsx",
        ".odt",
        ".rtf",
        ".zip",
        ".eml",
        ".ics",
        ".xml",
        ".cdax",
        ".dcm",
    }
)


def processing_name(display_name: str, content_type: str) -> str:
    """Keep only a canonical suffix; never let display metadata reach operator logs.

    MIME routing remains a separate parser argument, so an unknown suffix needs
    only the neutral .bin fallback even when the content type is recognised.
    """
    suffix = PurePath(display_name).suffix.lower()
    return uuid.uuid4().hex + (suffix if suffix in _PROCESSING_EXTENSIONS else ".bin")
