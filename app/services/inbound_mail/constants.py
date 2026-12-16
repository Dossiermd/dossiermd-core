# app/services/inbound_mail/constants.py
"""Email in — limits and names shared by every module (and the sandbox child).

STDLIB-ONLY at import time on purpose: ``mime_split`` imports this inside the sandbox child,
which must never load app.config / app.db / app.security / app.models. ``INBOUND_PRINCIPAL``
therefore resolves lazily (PEP 562 module ``__getattr__``); ``from … import INBOUND_PRINCIPAL``
works as usual in parent-process code.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.security.principal import Principal

KIND_INBOUND_MAIL = "inbound_mail"  # AI-queue job kind

TOKEN_ALPHABET = "abcdefghijkmnpqrstuvwxyz23456789"  # noqa: S105 - 32 symbols, no l/o/0/1
TOKEN_LENGTH = 12  # ≈60 bits
SLUG_MAX = 12

MESSAGES_PER_ADDRESS_PER_DAY = 50
PENDING_CAP_PER_FAMILY = 200
# One forwarding address may hold at most this share of the family's open items, so whoever
# learns one login's address cannot fill the cap for every login in the family.
PENDING_CAP_PER_ADDRESS = 100
EXPIRY_DAYS = 30
TOMBSTONE_DAYS = 30

MAX_TRUSTED_SENDERS = 20
CONFIRM_EMAILS_PER_DAY = 5
CONFIRM_TTL_HOURS = 24

MAX_NESTING = 3
MAX_ATTACHMENTS = 20
# MIME leaves one email may record (kept or dropped). Past this the walk stops and records one
# more leaf as a ``too_many_parts`` marker, so a summary holds at most MAX_MIME_PARTS + 1.
MAX_MIME_PARTS = 200
SCAN_MAX_FILE_BYTES = 50 * 1024 * 1024  # pinned to both clamd MaxFileSize overrides
SCAN_MAX_TOTAL_BYTES = 100 * 1024 * 1024  # pinned to both clamd MaxScanSize overrides
BODY_TEXT_MAX = 20_000
AI_TEXT_MAX = 24_000
MAX_PROPOSALS = 10
# A calendar invite larger than this is filed as an attachment without being parsed.
ICS_MAX_BYTES = 1024 * 1024
# Records filed from one email: appointments typed in, claims, expenses,
# medications — each list capped here.
MAX_FILED_RECORDS = 10
INLINE_LOGO_MAX_BYTES = 50 * 1024
PIXEL_MAX_BYTES = 2 * 1024
PIXEL_MAX_DIM = 4
PRIVATE_TAG = "#private"
DKIM_DNS_ATTEMPTS = 3  # first try + 2 retries
MATCH_WINDOW_DAYS = 60


def __getattr__(name: str) -> Principal:
    if name == "INBOUND_PRINCIPAL":
        from app.security.principal import Principal

        return Principal.worker("inbound-mail")
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
