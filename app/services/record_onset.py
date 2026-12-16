"""Typed age at onset, kept inside a record's encrypted details.

The age lives under two reserved detail keys, ``onset_age_years`` (a decimal string of
completed years, 0-130) and ``onset_age_precision`` (``years`` or ``approximate``), so it
rides the record's existing ciphertext and AAD: no column, no second envelope. An unknown
onset stores neither key. The typed ``onset_age_years`` / ``onset_age_precision`` request and
response fields are authoritative; a raw duplicate in ``details`` must agree or the write is a
422 ``invalid_onset_age`` that never echoes the submitted values.

Old clients that replace ``details`` wholesale keep the established onset: only a typed
change (or an explicit raw pair) alters it. Missing or malformed stored pairs read as
unknown and are left byte-for-byte until someone deliberately corrects them. Nothing here
infers an age from a date of birth.

Client twins of the display copy: web ``lib/recordOnset.ts``, Android ``ui/RecordOnset.kt``,
iOS ``UI/RecordOnset.swift``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, NoReturn

from fastapi import HTTPException

OnsetPrecision = Literal["years", "approximate", "unknown"]
YEARS_KEY = "onset_age_years"
PRECISION_KEY = "onset_age_precision"
RESERVED_KEYS = (YEARS_KEY, PRECISION_KEY)
MAX_ONSET_AGE = 130
_KNOWN = frozenset({"years", "approximate"})
_DECIMAL = re.compile(r"[0-9]{1,3}")


@dataclass(frozen=True)
class RecordOnset:
    years: int | None
    precision: OnsetPrecision


UNKNOWN = RecordOnset(None, "unknown")


# The refusal never echoes the submitted value.
ONSET_REFUSAL = {
    "code": "invalid_onset_age",
    "message": "Enter an age from 0 to 130, or choose unknown.",
}


def refuse_onset() -> NoReturn:
    raise HTTPException(422, dict(ONSET_REFUSAL))


def _typed_age_ok(value: object) -> bool:
    return (
        type(value) is int  # never bool, float or str
        and 0 <= value <= MAX_ONSET_AGE
    )


def _checked(years: object, precision: object) -> RecordOnset:
    """A typed pair, strictly: known needs a whole age and years|approximate; unknown, null."""
    if precision == "unknown" and years is None:
        return UNKNOWN
    if precision in _KNOWN and _typed_age_ok(years):
        return RecordOnset(years, precision)  # type: ignore[arg-type]
    refuse_onset()


def _raw_pair(details: Mapping[str, object] | None) -> RecordOnset | None:
    """The reserved pair stored in ``details``: an onset, or None when malformed.

    Absent keys (or a lone ``unknown`` precision) are unknown. Stored values are decimal
    strings only; anything partial, out of range or inconsistent is malformed."""
    if not details:
        return UNKNOWN
    years = details.get(YEARS_KEY)
    precision = details.get(PRECISION_KEY)
    if years is None and (precision is None or precision == "unknown"):
        return UNKNOWN
    if (
        precision in _KNOWN
        and isinstance(years, str)
        and _DECIMAL.fullmatch(years)
        and int(years) <= MAX_ONSET_AGE
    ):
        return RecordOnset(int(years), precision)  # type: ignore[arg-type]
    return None


def _has_raw(details: Mapping[str, object] | None) -> bool:
    return bool(details) and any(key in details for key in RESERVED_KEYS)  # type: ignore[operator]


def _stored(onset: RecordOnset) -> dict[str, str]:
    if onset.years is None:
        return {}
    return {YEARS_KEY: str(onset.years), PRECISION_KEY: onset.precision}


def onset_from_details(details: Mapping[str, str] | None) -> RecordOnset:
    """The onset a stored record carries; missing or malformed reads unknown."""
    return _raw_pair(details) or UNKNOWN


def onset_fields(details: Mapping[str, str] | None) -> dict[str, object]:
    """The typed response projection, for every record serializer."""
    onset = onset_from_details(details)
    return {YEARS_KEY: onset.years, PRECISION_KEY: onset.precision}


def onset_from_payload(payload: Mapping[str, object]) -> RecordOnset:
    """The onset of an already-authorised typed payload (a share). Absent or invalid values
    read unknown — never coerced (a string age, a boolean, an inconsistent pair)."""
    years = payload.get(YEARS_KEY)
    precision = payload.get(PRECISION_KEY)
    if precision in _KNOWN and _typed_age_ok(years):
        return RecordOnset(years, precision)  # type: ignore[arg-type]
    return UNKNOWN


def payload_onset_fields(payload: Mapping[str, object]) -> dict[str, object]:
    """The typed projection of a decrypted share payload (incoming share + family history)."""
    onset = onset_from_payload(payload)
    return {YEARS_KEY: onset.years, PRECISION_KEY: onset.precision}


def normalise_record_onset(
    current: Mapping[str, str] | None, changes: Mapping[str, object]
) -> dict[str, str] | None:
    """The details to store after an interactive create/PATCH.

    ``current`` is the stored details (None on create); ``changes`` is presence-preserving
    (``model_dump(exclude_unset=True)``). Ordinary details follow normal replacement when
    ``details`` is supplied (``None`` clears them); the reserved pair changes only through
    typed fields (one supplied field merges with the established pair) or an explicit raw
    pair, which must be valid and agree with any typed value. Otherwise the stored reserved
    bytes are kept exactly, malformed ones included. Refusals raise before anything changes.
    """
    current = current or {}
    if "details" in changes:
        incoming = changes["details"] or {}
        if not isinstance(incoming, Mapping):
            refuse_onset()
        ordinary = {k: v for k, v in incoming.items() if k not in RESERVED_KEYS}
        raw = {k: incoming[k] for k in RESERVED_KEYS if k in incoming}
    else:
        ordinary = {k: v for k, v in current.items() if k not in RESERVED_KEYS}
        raw = {}

    typed = [key for key in RESERVED_KEYS if key in changes]
    if typed:
        established = onset_from_details(current)
        onset = _checked(
            changes.get(YEARS_KEY, established.years),
            changes.get(PRECISION_KEY, established.precision),
        )
        if raw and _raw_pair(raw) != onset:
            refuse_onset()
        reserved = _stored(onset)
    elif raw:
        parsed = _raw_pair(raw)
        if parsed is None:
            refuse_onset()
        reserved = _stored(parsed)
    else:
        reserved = {k: current[k] for k in RESERVED_KEYS if k in current}
    return {**ordinary, **reserved} or None


def normalise_imported_record_onset(payload: Mapping[str, object]) -> dict[str, str] | None:
    """The details to store for one JSON/portable archive record (never interactive).

    One narrow compatibility case: a malformed historical raw pair whose typed projection is
    absent or exactly unknown (what our own exporter emits for it) is preserved byte-for-byte
    and keeps reading unknown. Everything else — a known-pair conflict, a malformed raw pair
    beside a known typed age, an invalid typed value — goes through the strict normaliser and
    refuses. Restored ciphertext never reaches this function."""
    details = payload.get("details")
    if details is not None and not isinstance(details, Mapping):
        refuse_onset()
    typed = {key: payload[key] for key in RESERVED_KEYS if key in payload}
    if _has_raw(details) and _raw_pair(details) is None:
        if typed:
            onset = _checked(typed.get(YEARS_KEY), typed.get(PRECISION_KEY, "unknown"))
            if onset != UNKNOWN:
                refuse_onset()
        return dict(details) or None  # type: ignore[arg-type]
    return normalise_record_onset(None, {"details": details, **typed})
