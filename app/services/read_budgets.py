"""Read budgets: the numbers every bounded reader shares.

These are interactive work ceilings, not storage or archive limits: complete copies of
record (CSV export, portable archive, encrypted backup) use their own bounded-batch
collectors and keep every authorized original.
"""

from __future__ import annotations

from app.schemas.read_budgets import RAW_READING_CAP

#: Metadata rows (chunk headers, reminder events, history candidates) read per SQL batch.
METADATA_BATCH_SIZE = 500

#: Decrypted history pages: default and maximum page size.
HISTORY_DEFAULT_LIMIT = 100
HISTORY_MAX_LIMIT = 500
#: Per-page ceilings on retained ciphertext and child rows, checked before any decrypt.
HISTORY_PAGE_BYTE_CAP = 8 * 1024 * 1024
HISTORY_CHILD_CAP = 10_000

#: Direct (non-HTTP) clinical-history readers: hub lab/episode tiles, biological age.
DERIVED_HISTORY_ROW_CAP = 10_000
DERIVED_HISTORY_BYTE_CAP = 8 * 1024 * 1024

#: Reminder metadata rows per batch.
REMINDER_BATCH_SIZE = 500

__all__ = [
    "DERIVED_HISTORY_BYTE_CAP",
    "DERIVED_HISTORY_ROW_CAP",
    "HISTORY_CHILD_CAP",
    "HISTORY_DEFAULT_LIMIT",
    "HISTORY_MAX_LIMIT",
    "HISTORY_PAGE_BYTE_CAP",
    "METADATA_BATCH_SIZE",
    "RAW_READING_CAP",
    "REMINDER_BATCH_SIZE",
]
