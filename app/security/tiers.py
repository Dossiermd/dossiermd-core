"""Data sensitivity tiers.

Every stored field is classified into exactly one tier. The tier determines how
it is stored and whether background agents (RAG indexer, cron jobs) may read it.

    OPERATIONAL  (0)  Plaintext-at-rest is acceptable. Low-sensitivity metadata
                      used for queries/indexing (record type, dates, member id).
    MEDICAL      (1)  Envelope-encrypted with the family DEK. Background workers
                      MAY decrypt it under an audited grant (this is what RAG and
                      cron operate on).
    PRIVATE      (2)  Envelope-encrypted AND excluded from all automated
                      processing. Never enters the vector store. The user's
                      "do not let the AI read this" escape hatch.
"""

from __future__ import annotations

from enum import IntEnum


class Tier(IntEnum):
    OPERATIONAL = 0
    MEDICAL = 1
    PRIVATE = 2

    @property
    def is_encrypted(self) -> bool:
        return self >= Tier.MEDICAL

    @property
    def is_processable(self) -> bool:
        """Whether background agents are permitted to read this tier."""
        return self == Tier.MEDICAL
