"""The one builder of an encrypted field's context (ADR-0067).

Every Tier-1/2 field encrypted under a family key is bound to three things: the table's AAD
label, the row id and the column name. The cipher prefixes the family id (and, for v2.1/v3,
the envelope header), so the full AAD of a field is::

    [header "|"] family_id "|" label ":" row_id "|" column

Binding the column means a party who can write the database cannot swap two encrypted
columns of one row (a record's title for its body, a measurement's value for its notes):
the moved blob fails its GCM tag under the other column's context. The same builder is a
twin on every client that reads a field (web ``fieldContext`` in ``lib/tnoCrypto.ts``,
Android ``TnoCrypto.fieldContext``, iOS ``TnoCrypto.fieldContext``), pinned by the
``field_context`` vectors in ``tests/fixtures/tno_crypto_vectors_v1.json``.
"""

from __future__ import annotations

import re
import uuid

_LABEL = re.compile(r"^[a-z][a-z0-9_-]*$")
_COLUMN = re.compile(r"^[a-z][a-z0-9_]*$")


def field_context_str(label: str, row_id: uuid.UUID | str | int, column: str) -> str:
    """``label:row_id|column``. Label and column are fixed identifiers from the code, never
    user input; a malformed one is a programming error and refused outright."""
    if not _LABEL.fullmatch(label):
        raise ValueError(f"invalid AAD label: {label!r}")
    if not _COLUMN.fullmatch(column):
        raise ValueError(f"invalid AAD column: {column!r}")
    rid = str(row_id)
    if not rid or "|" in rid:
        raise ValueError("invalid AAD row id")
    return f"{label}:{rid}|{column}"


def field_aad(label: str, row_id: uuid.UUID | str | int, column: str) -> bytes:
    """The context bytes for one encrypted column of one row (see the module docstring)."""
    return field_context_str(label, row_id, column).encode("utf-8")
