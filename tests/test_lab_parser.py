"""Lab-report parser hardening — value-column selection."""

from __future__ import annotations

from pathlib import Path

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
