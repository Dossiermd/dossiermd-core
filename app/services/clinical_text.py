"""New clinical free text is at most 16 KiB of UTF-8 per field.

Only NEW input is checked: request schemas annotate their fields with ``ClinicalText`` and the
canonical writers call ``validate_new_clinical_fields`` on what was supplied. Output, restore
and import types stay plain ``str``, so an existing oversized legacy value still reads,
exports and restores byte-for-byte and is never rewritten or truncated here.

Twins: web ``web/src/lib/clinicalText.ts`` ↔ Android ``ui/ClinicalText.kt`` ↔ iOS
``UI/ClinicalText.swift`` (``clinicalTextTooLarge`` / ``CLINICAL_TEXT_MESSAGE``).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Any

from pydantic import AfterValidator, Field
from pydantic_core import PydanticCustomError

CLINICAL_TEXT_MAX_BYTES = 16_384
#: Backstop for protocol/taxonomy tokens that had no finite length (their own parsers and
#: allowed sets still decide validity): 4,096 characters is at most 16 KiB of UTF-8.
PROTOCOL_TEXT_MAX = 4_096
CLINICAL_TEXT_CODE = "clinical_text_too_large"
CLINICAL_TEXT_MESSAGE = "This field is too long. Use 16 KiB or less."


def utf8_length(value: str) -> int:
    # surrogatepass: a lone surrogate from a JSON escape is counted, never a 500.
    return len(value.encode("utf-8", "surrogatepass"))


def validate_clinical_text(value: str) -> str:
    """Return ``value`` unchanged, or refuse it. Never normalises or trims."""
    # Characters first (cheap, and every character is at least one byte), then bytes.
    if len(value) > CLINICAL_TEXT_MAX_BYTES or utf8_length(value) > CLINICAL_TEXT_MAX_BYTES:
        raise PydanticCustomError(CLINICAL_TEXT_CODE, CLINICAL_TEXT_MESSAGE)
    return value


#: A request-only clinical text field. ``x-max-utf8-bytes`` documents the byte rule.
ClinicalText = Annotated[
    str,
    # Schema only: the validator enforces the limit so every refusal has ONE error type. No
    # ``maxLength`` here: it would override a field's own, tighter published character limit
    # (journal text is 10,000 characters); the byte rule is advertised by its own key.
    Field(json_schema_extra={"x-max-utf8-bytes": CLINICAL_TEXT_MAX_BYTES}),
    AfterValidator(validate_clinical_text),
]


class ClinicalTextTooLarge(ValueError):
    """A direct (non-HTTP) writer was handed oversized new text. Carries the field name only."""

    code = CLINICAL_TEXT_CODE

    def __init__(self, field: str) -> None:
        super().__init__(CLINICAL_TEXT_MESSAGE)
        self.field = field


def _check(name: str, value: Any) -> None:
    if isinstance(value, str):
        if len(value) > CLINICAL_TEXT_MAX_BYTES or utf8_length(value) > CLINICAL_TEXT_MAX_BYTES:
            raise ClinicalTextTooLarge(name)
    elif isinstance(value, Mapping):
        for key, item in value.items():
            _check(name, key)
            _check(name, item)
    elif isinstance(value, list | tuple):
        for item in value:
            _check(name, item)


def validate_new_clinical_fields(fields: Mapping[str, object]) -> None:
    """Check only the supplied write fields (map keys/values and list items included) before
    encryption or flush. Untouched legacy fields are never passed here."""
    for name, value in fields.items():
        _check(name, value)
