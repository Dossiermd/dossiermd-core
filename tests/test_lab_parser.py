"""Lab-report parser hardening — value-column selection."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.services.extract import extract_lab_results


def _by_analyte(text: str) -> dict:
    return {c.analyte: c for c in extract_lab_results(text)}


def test_in_name_number_not_mistaken_for_value():
    # "25-OH" is part of the analyte name; the value is 45, followed by the unit.
    rows = _by_analyte("Vitamin D 25-OH 45 nmol/L (50 - 125)")
    assert "vitamin_d" in rows
    assert rows["vitamin_d"].value == 45  # not 25
    assert rows["vitamin_d"].ref_low == 50 and rows["vitamin_d"].ref_high == 125


def test_normal_lines_still_parse():
    rows = _by_analyte(
        "Sodium 142 mmol/L (135 - 145)\n"
        "Free T4 15 pmol/L (12 - 22)\n"
        "HbA1c 6.1 %\n"
        "Glucose 5.2\n"  # no unit — first standalone number is the value
    )
    assert rows["sodium"].value == 142 and rows["sodium"].ref_low == 135
    assert rows["free_t4"].value == 15  # "T4" digit isn't a standalone number
    assert rows["hba1c"].value == 6.1 and rows["hba1c"].unit == "%"
    assert rows["glucose_random"].value == 5.2


def test_blood_report_preserves_reported_values_units_and_ranges():
    text = (Path(__file__).parent / "fixtures/lab_report.txt").read_text()
    rows = _by_analyte(text)
    assert len(rows) == 6
    assert (rows["hba1c"].value, rows["hba1c"].unit) == (42, "mmol/mol")
    assert (rows["hba1c"].ref_low, rows["hba1c"].ref_high) == (20, 41)
    assert rows["creatinine"].value == 82
    assert rows["wbc"].unit == "10^9/L"
    assert all(row.collected_on == "2025-06-05" for row in rows.values())


def test_scan_style_hba1c_keeps_its_unit_when_ocr_drops_spacing():
    from app.services.extract import _ocr_rows

    boxes = [
        [[20, 20], [160, 20], [160, 40], [20, 40]],
        [[200, 21], [330, 21], [330, 41], [200, 41]],
        [[400, 20], [520, 20], [520, 40], [400, 40]],
    ]
    text = _ocr_rows(boxes, ["HbA1c", "42mmol/mol", "20 - 41"])
    rows = _by_analyte(text)
    assert (rows["hba1c"].value, rows["hba1c"].unit) == (42, "mmol/mol")


def test_report_flags_and_one_sided_ranges_are_read():
    """A report's "< 41" and "H" are its own statement about the result: both come through."""
    text = (Path(__file__).parent / "fixtures/lab_report_flags.txt").read_text()
    results = _by_analyte(text)
    assert {
        k: (c.value, c.ref_low, c.ref_high, c.report_flag, c.range_unread)
        for k, c in results.items()
    } == {
        "alt": (52, None, 41, "high", False),
        "egfr": (85, 90, None, "low", False),
        "potassium": (6.9, 3.5, 5.1, "critical_high", False),
        "creatinine": (82, 60, 110, None, False),
        "crp": (3, None, 5, None, False),
        "wbc": (6.1, 4, 11, None, False),
    }
    assert results["wbc"].unit == "10^9/L"


# (line, value, low, high, flag, unread). A wrong range or flag is worse than a blank one, so a
# line that can be read two ways gives the value alone and says so.
@pytest.mark.parametrize(
    ("line", "value", "low", "high", "flag", "unread"),
    [
        # The marker, unit and range in any order.
        ("Potassium 5.6 H 3.5 - 5.1 mmol/L", 5.6, 3.5, 5.1, "high", False),
        ("ALT 52H U/L (<41)", 52, None, 41, "high", False),
        ("| ALT | 52 | U/L | < 41 | H |", 52, None, 41, "high", False),
        ("ALT 52 U/L 0-41 ↑", 52, 0, 41, "high", False),
        ("Potassium 6.9 mmol/L (3.5 - 5.1) HIGH", 6.9, 3.5, 5.1, "high", False),
        ("Potassium 6.9 CRITICAL 3.5-5.1", 6.9, 3.5, 5.1, "critical_high", False),
        ("Potassium 6.9 CRITICAL", 6.9, None, None, "abnormal", False),
        ("Potassium 6.9 mmol/L H", 6.9, None, None, "high", False),
        ("Sodium 151* mmol/L 135-145", 151, 135, 145, None, False),
        ("Vitamin D 25 OH 45 nmol/L 50-125 L", 45, 50, 125, "low", False),
        # A bound is never the value.
        ("Cholesterol 5.4 < 5.0 mmol/L", 5.4, None, 5.0, None, False),
        ("Cholesterol 5.4 mmol/L less than 5.0", 5.4, None, 5.0, None, False),
        # On the edge: exclusive bounds only when the marker or the comparator says so.
        ("ALT 41 U/L ≤ 41", 41, None, 41, None, False),
        ("ALT 41 U/L < 41", 41, None, None, None, True),
        ("eGFR 90 mL/min > 90", 90, None, None, None, True),
        ("Potassium 5.1 H 3.5-5.1", 5.1, 3.5, 5.1, "high", False),
        # The L of a unit is litres.
        ("WBC 6.1 x10^9/L 4.0 - 11.0", 6.1, 4, 11, None, False),
        ("WBC 6.1 L 4-11", 6.1, None, None, None, True),
        ("Haemoglobin 2.5L", 2.5, None, None, None, True),
        # A marker that contradicts the range: one of them is misread.
        ("Potassium 3.0 H 3.5-5.1", 3.0, None, None, None, True),
        ("ALT 52 U/L <41 L", 52, None, None, None, True),
        ("Sodium 142 * mmol/L 135-145", 142, None, None, None, True),
        # More than one range, or a number that could be either.
        (
            "Vitamin D 72 nmol/L deficient <25 insufficient 25-50 sufficient >50",
            72,
            None,
            None,
            None,
            True,
        ),
        ("Haemoglobin 140 g/L M: 130-170 F: 120-150", 140, None, None, None, True),
        ("Glucose 5.4 mmol/L (97 mg/dL) 3.9-5.6", 5.4, None, None, None, True),
        ("Potassium 5.6 4.1 3.5-5.1", 5.6, None, None, None, True),
        ("Sodium 142 mmol/L 135 145", 142, None, None, None, True),
        ("Sodium 142 mmol/L 145-135", 142, None, None, None, True),
        ("Sodium 135-145 142 mmol/L", 142, None, None, None, True),
        ("Potassium 5.6 mmol/L 3,5-5,1", 5.6, None, None, None, True),
        # Words that only look like a marker.
        ("LDL 2.9 mmol/L low risk < 3.0", 2.9, None, None, None, True),
        ("Cholesterol 5.4 mmol/L high risk", 5.4, None, None, None, True),
        # A date is not a range.
        ("Sodium 142 mmol/L 27-05-2025", 142, None, None, None, False),
        ("Sodium 142 mmol/L 135-145 27/05/2025 10:30", 142, 135, 145, None, False),
        # Nothing printed beside the value.
        ("Vitamin D 72 nmol/L", 72, None, None, None, False),
    ],
)
def test_range_and_flag_reading(line, value, low, high, flag, unread):
    (c,) = extract_lab_results(line)
    assert (c.value, c.ref_low, c.ref_high, c.report_flag, c.range_unread) == (
        value,
        low,
        high,
        flag,
        unread,
    )
    assert c.context == line


@pytest.mark.parametrize("line", ["CRP < 0.5 mg/L (<5)", "Potassium 5,6 mmol/L 3,5-5,1"])
def test_a_result_we_cannot_read_is_not_a_number(line):
    assert extract_lab_results(line) == []


def test_a_repeated_value_takes_the_line_that_prints_the_range():
    text = "ALT 52 U/L\nALT 52 U/L < 41 H\n"
    for ordered in (text, "\n".join(reversed(text.splitlines()))):
        (c,) = extract_lab_results(ordered)
        assert (c.ref_high, c.report_flag, c.context) == (41, "high", "ALT 52 U/L < 41 H")
