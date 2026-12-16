"""Swift source tripwires for large-text decimal hint grouping, not rendered UI tests.

Like test_ios_import_formats_drift.py, these run without XCTest. The real-form
DecimalMeasurementFormsTests / DecimalWorkoutFormsTests check spoken descriptions,
which alone cannot detect per-field visible hints returning or a group disappearing.
Android's DecimalWorkoutFormsTest / MeasurementRangeRetryTest cover rendered geometry;
the Swift layouts still need Dynamic Type and VoiceOver acceptance on a Mac/device.
"""

from pathlib import Path

import pytest

from scripts.check_decimal_inputs import groups, normalize, symbols, tokens_for

ROOT = Path(__file__).resolve().parents[1]
UI = "ios/DossierMD/UI/DecimalField.swift"
RANGE = "ios/DossierMD/Screens/MeasurementsScreen.swift"
WORKOUT = "ios/DossierMD/Screens/WorkoutEditor.swift"


def _symbol(path, name):
    tokens = tokens_for((ROOT / path).read_text(), Path(path))
    matches = [
        (start, end) for symbol, start, end in symbols(tokens, groups(tokens)) if symbol == name
    ]
    assert len(matches) == 1, (path, name, matches)
    start, end = matches[0]
    return tokens[start : end + 1]


@pytest.mark.parametrize(
    "path,form,field",
    [(RANGE, "EditRangeDialog", "rangeField"), (WORKOUT, "SetRow", "CompactNumField")],
)
def test_swift_compact_forms_keep_one_group_hint_outside_the_field_rows(path, form, field):
    tokens = _symbol(path, form)
    hints = [i for i, token in enumerate(tokens) if token.value == "DecimalGroupHint"]
    assert len(hints) == 1, f"{form} must render exactly one shared decimal hint"
    pairs = groups(tokens)
    rows = [i for i, token in enumerate(tokens) if token.value == "HStack"]
    assert rows, f"{form}: no field rows found"
    for row in rows:
        opening = next(i for i in range(row, len(tokens)) if tokens[i].value == "{")
        assert not opening < hints[0] < pairs[opening], f"{form}: hint is inside a narrow row"

    field_tokens = _symbol(path, field)
    calls = [i for i, token in enumerate(field_tokens) if token.value == "DecimalField"]
    assert len(calls) == 1, f"{field} must use the canonical decimal control"
    opening = calls[0] + 1
    assert field_tokens[opening].value == "("
    args = normalize(field_tokens[opening : groups(field_tokens)[opening] + 1])
    assert "showHint : false" in args, f"{field} must suppress the per-field visible hint"
    assert "error :" in args, f"{field} must retain its own validation error"


def test_swift_group_hint_keeps_visible_full_width_wrapping_without_duplicate_voiceover():
    hint = normalize(_symbol(UI, "DecimalGroupHint"))
    assert hint.count("Text ( DECIMAL_HINT )") == 1
    assert ". frame ( maxWidth : . infinity , alignment : . leading )" in hint
    assert ". accessibilityHidden ( true )" in hint
    for clipped_or_hidden in [
        ". lineLimit (",
        ". frame ( width :",
        ". frame ( height :",
        ". hidden (",
        ". opacity (",
    ]:
        assert clipped_or_hidden not in hint
