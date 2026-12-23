"""Lab-report parser hardening — value-column selection."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from app.services.extract import extract_lab_results
from parser_runner.algorithms import merge_labs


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
        ("Potassium 6.9 CRITICAL", 6.9, None, None, "abnormal", True),
        ("Potassium 6.9 mmol/L H", 6.9, None, None, "high", False),
        ("Sodium 151* mmol/L 135-145", 151, 135, 145, None, False),
        ("Vitamin D 25 OH 45 nmol/L 50-125 L", 45, 50, 125, "low", False),
        # A bound is never the value.
        ("Cholesterol 5.4 < 5.0 mmol/L", 5.4, None, 5.0, None, False),
        ("Cholesterol 5.4 mmol/L less than 5.0", 5.4, None, 5.0, None, False),
        # On the edge: exclusive bounds only when the marker or the comparator says so.
        ("ALT 41 U/L ≤ 41", 41, None, 41, None, False),
        ("ALT 41 U/L < 41", 41, None, 41, "high", False),
        ("eGFR 90 mL/min > 90", 90, 90, None, "low", False),
        ("ALT 41 U/L < 41 *", 41, None, None, None, True),
        ("ALT ↓ 41 U/L < 41", 41, None, None, None, True),
        ("ALT 41 U/L < 41 N", 41, None, None, None, True),
        ("eGFR 90 mL/min > 90 Normal", 90, None, None, None, True),
        ("ALT 41 U/L (<41) OK", 41, None, None, None, True),
        ("ALT ↑↑ 41 U/L < 41", 41, None, None, None, True),
        ("ALT 41 U/L < 41 deficient", 41, None, None, None, True),
        # The same edge on a cut-off is no result of the report's.
        ("HbA1c 6.5 % > 6.5", 6.5, None, None, None, True),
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
        ("Glucose 5.4 mmol/L (97 mg/dL) 3.9-5.6", 5.4, 3.9, 5.6, None, False),
        ("Glucose 5.4 mmol/L (97 mg/dL) 70-100", 5.4, None, None, None, True),
        ("Potassium 5.6 4.1 3.5-5.1", 5.6, None, None, None, True),
        ("Sodium 142 mmol/L 135 145", 142, None, None, None, True),
        ("Sodium 142 mmol/L 145-135", 142, None, None, None, True),
        ("Sodium 135-145 142 mmol/L", 142, None, None, None, True),
        ("Potassium 5.6 mmol/L 3,5-5,1", 5.6, None, None, None, True),
        ("Potassium 5.6 mmol/L 3.5-5.1 Flag: H", 5.6, 3.5, 5.1, "high", False),
        ("Potassium 5.6 mmol/L 3.5-5.1 H Serum", 5.6, 3.5, 5.1, "high", False),
        ("Potassium 5.6 mmol/L 3.5-5.1 H 5 Jun 2025", 5.6, 3.5, 5.1, "high", False),
        ("ALT 52 U/L 10-40 H 48", 52, 10, 40, "high", False),
        # Words after a range can make it a cut-off for something else.
        ("Vitamin D 20 nmol/L <25 deficient", 20, None, None, None, True),
        ("eGFR 55 mL/min/1.73m2 <60 suggests kidney disease", 55, None, None, None, True),
        ("HbA1c 45 mmol/mol >48 diabetes", 45, None, None, None, True),
        ("Vitamin D 72 nmol/L 25-50 insufficient", 72, None, None, None, True),
        ("TSH 2.1 mIU/L 0.4-4.0 Serum", 2.1, 0.4, 4.0, None, False),
        ("CRP 10 mg/L <5 HIGH see comment 3", 10, None, None, None, True),
        ("CRP 4 mg/L <5 HIGH see comment 3", 4, None, None, None, True),
        # A number in the name is not the result, and neither is a previous one.
        ("Vitamin D 25(OH) 45 nmol/L 50-125", 45, 50, 125, None, False),
        ("Vitamin D 25 - OH 45 nmol/L", 45, None, None, None, False),
        ("Vitamin D 25 45 nmol/L", 45, None, None, None, False),
        ("Vitamin D 25 nmol/L 50-125 L", 25, 50, 125, "low", False),
        ("Glucose 2 (h) 7.4 mmol/L", 7.4, None, None, None, False),
        ("Potassium 5.6 (prev 4.1 mmol/L)", 5.6, None, None, None, True),
        ("Glucose 75 g 7.4 mmol/L <7.8", 7.4, None, 7.8, None, False),
        ("GLUCOSE 2H 7.4 mmol/L 3.9-7.8", 7.4, 3.9, 7.8, None, False),
        ("CREATININE 24H 8.2 mmol/L", 8.2, None, None, None, False),
        ("Potassium 5.6 min 3.5 max 5.1", 5.6, None, None, None, True),
        ("Potassium 5.6 prev 4.1 mmol/L", 5.6, None, None, None, True),
        ("Ferritin 12 Decreased 30-300", 12, None, None, None, True),
        ("CRP 24 H 0-5 12", 24, 0, 5, "high", False),
        ("CRP 24 H 5", 24, None, None, None, True),
        ("Sodium 1 142 mmol/L 135-145", 142, None, None, None, True),
        ("eGFR 2021 85 mL/min/1.73m2 >60", 85, None, None, None, True),
        ("Sodium 142 mmol/L 135-145 May 27, 2025", 142, 135, 145, None, False),
        ("Cholesterol < 5.0 5.4 mmol/L", 5.4, None, None, None, True),
        ("TSH 3 2.1 mIU/L 0.4-4.0", 2.1, None, None, None, True),
        # The result again in another unit.
        ("HbA1c 5.4 % (36 mmol/mol) 4.0-5.6", 5.4, 4, 5.6, None, False),
        ("HbA1c 6.2 % (44 mmol/mol)", 6.2, None, None, None, False),
        ("HbA1c 6.2 % (44 mmol/mol) H", 6.2, None, None, "high", False),
        ("HbA1c 5.4 % (36 mmol/mol) 20-42", 5.4, None, None, None, True),
        ("Potassium 7.4 mmol/L 3.5-5.1 CRITICAL 4.1", 7.4, 3.5, 5.1, "critical_high", False),
        # A cut-off on the side where this result has no usual limit.
        ("HbA1c 5.4 % >6.5", 5.4, None, None, None, True),
        ("HDL 1.5 mmol/L <1.0", 1.5, None, None, None, True),
        # Numbers and dashes that belong to the name.
        ("Free T4 - 15.2 pmol/L 9-19", 15.2, 9, 19, None, False),
        ("Vitamin B12 - 300 pmol/L", 300, None, None, None, False),
        ("Glucose 75 g 2 h 7.4 mmol/L", 7.4, None, None, None, False),
        ("Glucose 50 g 1 hour 7.4 mmol/L <7.8", 7.4, None, 7.8, None, False),
        ("Vitamin D 25 OH 2 45 nmol/L", 45, None, None, None, False),
        ("Potassium 5.0 mmol/L high normal", 5.0, None, None, None, True),
        ("Potassium 5.0 mmol/L low normal", 5.0, None, None, None, True),
        ("Glucose 95 mg/dL70-99", 95, 70, 99, None, False),
        ("Sodium 142 mmol/L 135-145 2025-05-27T10:30", 142, 135, 145, None, False),
        ("Sodium 142 mmol/L 135-145 27/05/2025T08:00", 142, 135, 145, None, False),
        ("Sodium 142 mmol/L 135-145 Tue 27 May 2025", 142, 135, 145, None, False),
        ("Sodium 142 mmol/L 135-145 2025/5/7 12:30 PM", 142, 135, 145, None, False),
        # "F" (final) and "N" (normal) beside a range, and a marker after the date.
        ("Sodium 142 mmol/L 135-145 F 27/05/2025", 142, 135, 145, None, False),
        ("Sodium 142 mmol/L N 135-145", 142, 135, 145, None, False),
        ("Haemoglobin 140 g/L F 120-150", 140, None, None, None, True),
        ("Ferritin 2000 ug/L 30-300 27/05/2025 H", 2000, 30, 300, "high", False),
        ("Glucose 01 95 mg/dL 70-99", 95, None, None, None, True),
        ("eGFR 10 85 mL/min/1.73m2 >60", 85, None, None, None, True),
        ("Potassium 5.6 4.1 mmol/L 3.5-5.1", 5.6, None, None, None, True),
        ("HbA1c 42 Jan 12, 2025", 42, None, None, None, False),
        ("Ferritin 20 Mar 12, 2025", 20, None, None, None, False),
        ("Ferritin 40 Mar 2025", 40, None, None, None, True),
        ("Glucose 2H 140", 140, None, None, None, True),
        ("Creatinine 24H 82 60-110", 82, None, None, None, True),
        # A remark about the result, not its usual range.
        ("Potassium 3.0 mmol/L below 3.5", 3.0, None, None, None, True),
        ("Potassium 5.6 mmol/L above 5.1", 5.6, None, None, None, True),
        ("Potassium 5.6 mmol/L below 5.1", 5.6, None, 5.1, None, False),
        ("Sodium 142 mmol/L 135-145 BN", 142, 135, 145, None, False),
        ("Sodium 142 mmol/L 135-145 In range", 142, 135, 145, None, False),
        ("Sodium 142 mmol/L 135-145 not in range", 142, None, None, None, True),
        ("Creatinine 82 umol/L Jaffe 60-110", 82, 60, 110, None, False),
        ("HbA1c 6.0 % 5.7-6.4 DM", 6, None, None, None, True),
        ("eGFR 85 mL/min/1.73 m² >60 mL/min/1.73m2", 85, 60, None, None, False),
        ("Potassium 6.9 mmol/L 3.5-5.1 CH", 6.9, None, None, None, True),
        ("Potassium 5.0 mmol/L High/Abnormal", 5.0, None, None, None, True),
        ("Potassium 5.6 mmol/L 3.5-5.1 N/A", 5.6, 3.5, 5.1, None, False),
        ("Potassium (↑) 5.0 mmol/L", 5.0, None, None, None, True),
        ("Potassium ▲ 5.0 mmol/L 3.5-5.1", 5.0, None, None, None, True),
        # A cut-off at the wrong end of the usual range.
        ("Glucose 8.2 mmol/L >7.0", 8.2, None, None, None, True),
        ("Potassium 5.6 mmol/L >5.1", 5.6, None, None, None, True),
        ("Sodium 128 mmol/L <135", 128, None, None, None, True),
        ("Ferritin 12 ug/L <30", 12, None, None, None, True),
        ("Ferritin 100 ug/L <150", 100, None, 150, None, False),
        ("Vitamin D 60 nmol/L >50", 60, 50, None, None, False),
        # Words after a range the value is clearly outside of.
        ("Potassium 6.9 mmol/L 3.5-5.1 Comment: repeat", 6.9, 3.5, 5.1, None, False),
        ("HbA1c 5.0 % 5.7-6.4 prediabetes", 5, None, None, None, True),
        ("Vitamin D 12 ng/mL <20", 12, None, None, None, True),
        ("Ferritin 20 Mar 2025", 20, None, None, None, True),
        ("CRP 24H 0-5 12 mg/L", 24, 0, 5, "high", False),
        ("CRP 24H 3 mg/L 0-5", 3, None, None, None, True),
        ("Sodium 142 mmol/L 135-145 ISE", 142, 135, 145, None, False),
        ("HbA1c 5.4 % 4.0-5.6 Collected 01/06/2025", 5.4, 4, 5.6, None, False),
        ("Vitamin D 25 Hydroxy 30-100 28 ng/mL", 28, None, None, None, True),
        ("Glucose 2H <7.8 7.4 mmol/L", 7.4, None, None, None, True),
        ("TSH 2.1 mU/L 0.4-4.0 mIU/L", 2.1, 0.4, 4, None, False),
        ("WBC 6.1 x10E3/uL 3.4-10.8 x10^3/uL", 6.1, 3.4, 10.8, None, False),
        ("Platelets 250 x1000/uL 150-400", 250, 150, 400, None, False),
        ("Potassium 7.4 mmol/L 3.5-5.1 HH CRITICAL", 7.4, 3.5, 5.1, "critical_high", False),
        ("Potassium 7.4 mmol/L 3.5-5.1 H ABNORMAL", 7.4, 3.5, 5.1, "high", False),
        ("Potassium 7.4 mmol/L 3.5-5.1 H L", 7.4, None, None, None, True),
        ("Haematocrit 0.38 L/L 0.40-0.50 L", 0.38, 0.4, 0.5, "low", False),
        ("Potassium 4.2 mmol/L 3.5-5.1 Verified", 4.2, 3.5, 5.1, None, False),
        ("Potassium 4.2 mmol/L Biological Ref Interval 3.5-5.1", 4.2, 3.5, 5.1, None, False),
        ("ESR 1H 12 mm/hr 0-20", 12, None, None, None, True),
        ("Triglycerides 12H 1.5 mmol/L <1.7", 1.5, None, None, None, True),
        ("ALT 52 IU/L <41 H", 52, None, 41, "high", False),
        ("Ferritin 50 ng/mL <150", 50, None, 150, None, False),
        ("Platelets 250 10^3/mm3 150-400", 250, 150, 400, None, False),
        ("Platelets 250 x10(9)/L 150-400", 250, 150, 400, None, False),
        ("Platelets 250 10(3)/uL 150-400", 250, 150, 400, None, False),
        ("Glucose 1 95 70-99", 95, None, None, None, True),
        ("Vitamin D 25 45 30-100", 45, None, None, None, True),
        ("Sodium 150 140 135-145", 150, None, None, None, True),
        ("Sodium 150 h 135 145", 150, None, None, None, True),
        ("Glucose 2 h 7.4 mmol/L 3.9-7.8", 7.4, 3.9, 7.8, None, False),
        ("Sodium 150 (h) 135 145", 150, None, None, None, True),
        ("ALT 50 U/LH", 50, None, None, "high", False),
        ("Potassium 5.6 mmol/LH 3.5-5.1", 5.6, 3.5, 5.1, "high", False),
        ("Vitamin D 18 ng/mL >30 L", 18, 30, None, "low", False),
        ("HbA1c 7.0 % >6.5 H", 7, None, None, None, True),
        ("WBC 13.1 K/mcL 4.0-11.0 H", 13.1, 4, 11, "high", False),
        ("Platelets 250 x10E3/mcL 150-400", 250, 150, 400, None, False),
        ("eGFR 98 mL/min/1.73 60-120", 98, 60, 120, None, False),
        ("ESR 12 mm/hour 0-20", 12, 0, 20, None, False),
        # A marker before the value.
        ("Potassium ↑ 5.0 mmol/L", 5.0, None, None, None, True),
        ("Potassium ↓↓ 5.0 mmol/L 3.5-5.1", 5.0, None, None, None, True),
        ("Potassium * 5.6 mmol/L 3.5-5.1", 5.6, 3.5, 5.1, None, False),
        ("eGFR* 85 mL/min/1.73m2 60-120", 85, 60, 120, None, False),
        # Only a number with the unit can take the place of the first one.
        ("Ferritin 3 30 300", 3, None, None, None, True),
        ("CRP 1 12", 1, None, None, None, True),
        ("Ferritin 2000 300", 2000, None, None, None, True),
        ("Vitamin D 25 80", 25, None, None, None, True),
        ("CRP 24H 5", 24, None, None, None, True),
        ("Glucose 2 H 7.4 mmol/L 3.9-7.8", 7.4, None, None, None, True),
        ("Glucose 2H 7.4 mmol/L 3.9-7.8", 7.4, 3.9, 7.8, None, False),
        ("Sodium 142 - 140", 142, None, None, None, True),
        ("Potassium 4.2 to 5.0", 4.2, None, None, None, True),
        ("TSH 0.1 mIU/L -0.4-4.0", 0.1, None, None, None, True),
        ("WBC 6.1 10*9/L 4-11", 6.1, 4, 11, None, False),
        ("WBC 1 10*9/L 4-11", 1, 4, 11, None, False),
        ("Vitamin D 3 45 nmol/L 50-125", 45, 50, 125, None, False),
        # The report's words about the value, with no range to check them against.
        ("Potassium 5.0 mmol/L Out of range", 5.0, None, None, None, True),
        ("Potassium 5.0 mmol/L elevated", 5.0, None, None, None, True),
        ("HbA1c 5.5%H", 5.5, None, None, "high", False),
        ("Potassium 7.4 mmol/L 3.5-5.1 H CRITICAL", 7.4, 3.5, 5.1, "critical_high", False),
        ("Potassium 7.4 mmol/L 3.5-5.1 CRITICAL H", 7.4, 3.5, 5.1, "critical_high", False),
        # A dash or a slash between the result and what follows.
        ("TSH 2.1 - 0.4 - 4.0", 2.1, 0.4, 4.0, None, False),
        ("| TSH | 2.1 | - | 0.4 - 4.0 | mIU/L |", 2.1, 0.4, 4.0, None, False),
        ("ALT 52 - 10 - 40 H", 52, 10, 40, "high", False),
        ("HbA1c 42 - 5 Jun 2025", 42, None, None, None, False),
        ("Sodium 142 / 135-145", 142, 135, 145, None, False),
        ("Cholesterol 5.4 / <5.0", 5.4, None, 5.0, None, False),
        ("Haemoglobin 13.5 g / dL 13-17", 13.5, 13, 17, None, False),
        # The ways a blood count's unit is printed.
        ("WBC 13.1 ×10⁹/L 4.0-11.0 H", 13.1, 4, 11, "high", False),
        ("WBC 6.1 10⁹/L 4.0-11.0", 6.1, 4, 11, None, False),
        ("Platelets 250 ×10^9/L 150-400", 250, 150, 400, None, False),
        ("Platelets 250 10³/µL 150-400", 250, 150, 400, None, False),
        # Words that only look like a marker.
        ("LDL 2.9 mmol/L low risk < 3.0", 2.9, None, None, None, True),
        ("Cholesterol 5.4 mmol/L high risk", 5.4, None, None, None, True),
        # A date is not a range.
        ("Sodium 142 mmol/L 27-05-2025", 142, None, None, None, False),
        ("Sodium 142 mmol/L 135-145 27/05/2025 10:30", 142, 135, 145, None, False),
        ("Sodium 151 mmol/L 27 May 2025", 151, None, None, None, False),
        ("Sodium 151 mmol/L May 27, 2025", 151, None, None, None, False),
        ("Sodium 151 mmol/L 27-May-2025", 151, None, None, None, False),
        ("Sodium 27/05/2025 142 mmol/L 135-145", 142, 135, 145, None, False),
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


def test_a_result_we_cannot_read_is_not_a_number():
    assert extract_lab_results("Potassium 5,6 mmol/L 3,5-5,1") == []


# A result printed only as a limit is text with its range as text: never the number 0.5.
@pytest.mark.parametrize(
    ("line", "value_text", "unit", "ref_text", "flag", "unread"),
    [
        ("CRP < 0.5 mg/L (<5)", "< 0.5", "mg/L", "< 5", None, False),
        ("CRP <0.50 mg/L ≤ 5", "< 0.50", "mg/L", "≤ 5", None, False),
        ("CRP less than 0.5 mg/L 0-5", "< 0.5", "mg/L", "0 - 5", None, False),
        ("eGFR > 90 mL/min/1.73m2", "> 90", "mL/min/1.73m2", None, None, False),
        ("eGFR >= 90 mL/min > 60", "≥ 90", "mL/min", "> 60", None, False),
        ("CRP > 200 mg/L (<5) H", "> 200", "mg/L", "< 5", "high", False),
        ("CRP > 200 mg/L H", "> 200", "mg/L", None, "high", False),
        # Whether a limit is inside its own edge can't be told, and it isn't: no flag is made up.
        ("CRP < 5 mg/L (<5)", "< 5", "mg/L", "< 5", None, False),
        ("CRP ≤ 5 mg/L (<5)", "≤ 5", "mg/L", None, None, True),
        # The marker contradicts the range, or can't be read: the review shows the line.
        ("CRP < 0.5 mg/L 0-5 H", "< 0.5", "mg/L", None, None, True),
        ("TSH <0.01 mIU/L 0.4-4.0 *", "< 0.01", "mIU/L", None, None, True),
        ("CRP > 200 mg/L (<5) !", "> 200", "mg/L", None, None, True),
        ("TSH ↓ <0.01 mIU/L 0.4-4.0", "< 0.01", "mIU/L", None, None, True),
        ("CRP < 0.5 mg/L 0 - 5", "< 0.5", "mg/L", "0 - 5", None, False),
        ("CRP < 0.5 mg/L 0 to 5", "< 0.5", "mg/L", "0 - 5", None, False),
        ("TSH <0.01 mIU/L 0.4 - 4.0 L", "< 0.01", "mIU/L", "0.4 - 4", "low", False),
        ("TSH <0.01 mIU/L *", "< 0.01", "mIU/L", None, None, True),
        ("CRP > 200 mg/L !", "> 200", "mg/L", None, None, True),
        ("TSH <0.4 mIU/L 0.4-4.0", "< 0.4", "mIU/L", "0.4 - 4", None, False),
        ("CRP > 5 mg/L 0-5", "> 5", "mg/L", "0 - 5", None, False),
        # A unit under another name stays as printed.
        ("TSH < 0.01 mU/L 0.4-4.0 L", "< 0.01", "mU/L", "0.4 - 4", "low", False),
        ("Potassium > 10 mEq/L", "> 10", "mEq/L", None, None, False),
        # A unit the line doesn't print is never added to the text.
        ("Glucose < 70", "< 70", "", None, None, False),
    ],
)
def test_a_result_printed_as_a_limit_is_text(line, value_text, unit, ref_text, flag, unread):
    (c,) = extract_lab_results(line)
    assert c.value is None and c.ref_low is None and c.ref_high is None
    assert (c.value_text, c.unit, c.ref_text, c.report_flag, c.range_unread) == (
        value_text,
        unit,
        ref_text,
        flag,
        unread,
    )


@pytest.mark.parametrize(
    "line",
    [
        # A guide or a range without its result.
        "HbA1c < 42 mmol/mol normal",
        "LDL < 2.0 mmol/L optimal",
        "LDL < 2.0 optimal < 3.0 borderline",
        "LDL target < 2.0 mmol/L",
        "CRP below 5 mg/L",
        "CRP up to 5 mg/L",
        "Vitamin D <25 25-50 >50",
        "HbA1c < 5.7 % 5.7-6.4 % > 6.5 %",
        "HbA1c < 5.7 % 5.7-6.4 %",
        # Which of the two is the result can't be told.
        "CRP < 5 mg/L 12",
    ],
)
def test_a_limit_that_may_not_be_the_result_is_left_out(line):
    assert extract_lab_results(line) == []


def test_a_guide_beside_a_measured_number_is_left_out():
    (c,) = extract_lab_results("LDL 2.9 mmol/L\nTreatment aims\nLDL < 2.0 mmol/L")
    assert c.value == 2.9


@pytest.mark.parametrize(
    ("text", "values"),
    [
        ("Potassium > 10.0 mmol/L HH\nPotassium 4.2 mmol/L 3.5-5.1", ["> 10.0", 4.2]),
        ("CRP > 200 mg/L H\nCRP 12 mg/L", ["> 200", 12]),
        ("CRP > 200 mg/L\nH\nCRP 12 mg/L", ["> 200", 12]),
        # The guide's bands under a measured result.
        ("HbA1c 38 mmol/mol\nHbA1c < 42 mmol/mol\n42 - 47\n> 48", [38]),
        ("LDL 2.9 mmol/L\nLDL > 4.9 mmol/L high", [2.9]),
        ("CRP < 0.5 mg/L 01/02/2024\nCRP 12 mg/L 01/03/2024", ["< 0.5", 12]),
        ("CRP <= 5 mg/L (<10) 01/02/2024\nCRP 5 mg/L (<10) 01/03/2024", ["≤ 5", 5]),
        ("eGFR >= 90 mL/min (>60)\neGFR 90 mL/min (>60)", ["≥ 90", 90]),
    ],
)
def test_a_limit_result_and_a_number_are_both_kept(text, values):
    assert [c.value_text or c.value for c in extract_lab_results(text)] == values


def test_a_limit_survives_the_second_reader():
    (c,) = extract_lab_results("CRP < 0.5 mg/L (<5)")
    read = replace(c, value=0.5, value_text=None, ref_text=None, source="llm")
    merged = merge_labs([c], [read])
    assert [(m.value, m.value_text, m.source) for m in merged] == [
        (None, "< 0.5", "regex"),
        (0.5, None, "llm"),
    ]


# (under the line, low, high, flag, unread): a wrapped range is seen, never matched to the result.
@pytest.mark.parametrize(
    ("line", "under", "low", "high", "flag", "unread"),
    [
        ("Potassium 5.6 mmol/L", "3.5 - 5.1", None, None, None, True),
        ("Potassium 5.6 mmol/L", "(3.5 - 5.1) H", None, None, None, True),
        ("Potassium 5.6", "mmol/L 3,5-5,1", None, None, None, True),
        ("Potassium 5.6\nmmol/L", "3.5 - 5.1", None, None, None, True),
        ("ALT 52 U/L", "Ref: < 41", None, None, None, True),
        ("Haemoglobin 140 g/L", "Male: 130 - 170", None, None, None, True),
        ("Potassium 5.6 mmol/L H", "3.5 - 5.1", None, None, "high", True),
        ("Potassium 5.6 mmol/L", "H", None, None, None, True),
        ("Potassium 5.6 mmol/L 3.5-5.1", "H", 3.5, 5.1, None, False),
        ("Potassium 4.6 mmol/L 3.5-5.1", "H", None, None, None, True),
        ("Potassium 5.6 mmol/L 3.5-5.1", "CRITICAL", None, None, None, True),
        ("Potassium 6.9 mmol/L 3.5-5.1 H", "HH", None, None, None, True),
        ("Potassium 6.9 mmol/L 3.5-5.1 HH", "CRITICAL", 3.5, 5.1, "critical_high", False),
        ("ALT 41 U/L < 41", "CRITICAL", None, None, None, True),
        ("ALT 41 U/L < 41", "L", None, None, None, True),
        ("ALT 41 U/L < 41", "N", None, None, None, True),
        ("Haemoglobin 140 g/L 130-170", "120 - 150", None, None, None, True),
        ("Potassium 5.6 mmol/L 3.5-5.1 H", "3.4 - 5.0", 3.5, 5.1, "high", False),
    ],
)
def test_a_range_or_marker_on_the_next_line(line, under, low, high, flag, unread):
    c, sodium = extract_lab_results(f"{line}\n\n{under}\nSodium 142 mmol/L 135-145")
    assert (c.ref_low, c.ref_high, c.report_flag, c.range_unread) == (low, high, flag, unread)
    assert c.context.endswith(under)
    assert (sodium.ref_low, sodium.range_unread) == (135, False)


def test_the_same_range_again_on_the_next_line_keeps_it():
    (c,) = extract_lab_results("Potassium 4.2 mmol/L 3.5-5.1\n3.5 - 5.1")
    assert (c.ref_low, c.ref_high, c.range_unread) == (3.5, 5.1, False)


@pytest.mark.parametrize(
    "under",
    [
        "Page 1 - 2",
        "High cholesterol raises risk",
        "Ferritin",
        "OK",
        "Albumin/Creatinine < 3 mg/mmol",
        "Chol/HDL ratio <5.0",
        "2024-2025",
        "H = High, L = Low",
        "Low / Normal / High",
    ],
)
def test_a_line_about_something_else_changes_nothing(under):
    (c,) = extract_lab_results(f"Potassium 5.6 mmol/L\n{under}")
    assert (c.range_unread, c.context) == (False, "Potassium 5.6 mmol/L")


@pytest.mark.parametrize(
    ("first", "second", "low", "high", "flag", "unread"),
    [
        ("ALT 52 U/L", "ALT 52 U/L < 41 H", None, 41, "high", False),
        ("ALT 52 H", "ALT 52 U/L < 41", None, 41, "high", False),
        ("ALT 52 H", "ALT 52 U/L < 41 H", None, 41, "high", False),
        ("ALT 52 H", "ALT 52 U/L < 60", None, None, None, True),
        ("ALT 52 H", "ALT 52 U/L LL", None, None, None, True),
        ("ALT 52 H", "ALT 52 U/L 10 40", None, None, "high", True),
        ("ALT 52 U/L 7 9", "ALT 52 U/L 10-40", 10, 40, None, False),
        ("ALT 52 U/L 0-60", "ALT 52 U/L 10-40", None, None, None, True),
        ("ALT 52 U/L 10-60\nALT 52 U/L 10-60", "ALT 52 H", None, None, None, True),
        ("Potassium 6.9 CRITICAL", "Potassium 6.9 3.5-5.1 HH", 3.5, 5.1, "critical_high", False),
        (
            "Potassium 6.9 CRITICAL",
            "Potassium 6.9 3.5-5.1 CRITICAL",
            3.5,
            5.1,
            "critical_high",
            False,
        ),
        ("Potassium 6.9 CRITICAL", "Potassium 6.9 3.5-5.1", 3.5, 5.1, "critical_high", False),
        ("ALT 52 U/L 10-60 H", "ALT 52 U/L 10-60", None, None, None, True),
        ("Potassium 5.0 4.1 H", "Potassium 5.0 mmol/L 3.5-5.1", None, None, None, True),
        ("ALT 52 U/L elevated", "ALT 52 U/L 10-60", None, None, None, True),
        ("ALT 52 U/L *", "ALT 52 U/L 10-60", None, None, None, True),
        ("ALT 82 umol/L 60-110", "ALT 82 µmol/L 60-110", 60, 110, None, False),
        ("WBC 6.1 10^9/L 4-11", "WBC 6.1 x10^9/L 4-11", 4, 11, None, False),
        ("Lymphocytes 2.1 10^9/L 1.0-4.0", "Lymphocytes 2.1 %", None, None, None, True),
    ],
)
def test_a_repeated_value_keeps_what_either_line_prints(first, second, low, high, flag, unread):
    for text in (f"{first}\n{second}", f"{second}\n{first}"):
        (c,) = extract_lab_results(text)
        assert (c.ref_low, c.ref_high, c.report_flag, c.range_unread) == (low, high, flag, unread)


def test_a_repeated_value_from_another_visit_changes_nothing():
    (c,) = extract_lab_results("ALT 52 U/L 01/06/2025\nALT 52 U/L 10-60 01/02/2024 H")
    assert (c.ref_low, c.ref_high, c.report_flag, c.range_unread) == (None, None, None, False)
    assert (c.collected_on, c.context) == ("2025-06-01", "ALT 52 U/L 01/06/2025")

    # An undated line is from the document's own date.
    (c,) = extract_lab_results("Collected: 05/06/2025\nALT 52 U/L\nALT 52 U/L < 41 H 01/02/2024")
    assert (c.collected_on, c.ref_high, c.report_flag) == ("2025-06-05", None, None)

    # A date with its month first is a date too.
    (c,) = extract_lab_results("Collected: 05/06/2025\nALT 52 U/L\nALT 52 U/L H Jan 2, 2024")
    assert (c.collected_on, c.report_flag) == ("2025-06-05", None)


def test_a_range_is_not_read_as_a_date():
    text = "Collected: 05/06/2025\nHemoglobin 18.2 g/dL\nHemoglobin 18.2 g/dL 13.5-17.5 H"
    (c,) = extract_lab_results(text)
    assert (c.collected_on, c.ref_low, c.ref_high, c.report_flag) == (
        "2025-06-05",
        13.5,
        17.5,
        "high",
    )


@pytest.mark.parametrize("unit", ["×10⁹/L", "x10⁹/L", "× 10⁹/L", "10^9/L"])
def test_every_spelling_of_a_cell_count_gives_one_unit(unit):
    (c,) = extract_lab_results(f"WBC 6.1 {unit} 4-11")
    assert (c.unit, c.ref_high) == ("10^9/L", 11)


def test_a_range_on_a_line_with_another_date_is_not_silently_lost():
    text = "Reported: 06/06/2025\nALT 52 U/L\nALT 52 U/L < 41 H 05/06/2025"
    (c,) = extract_lab_results(text)
    assert (c.ref_high, c.report_flag, c.range_unread) == (None, None, True)


@pytest.mark.parametrize(
    ("line", "unit"),
    [
        ("Vitamin B12 180 pg/mL", "pg/mL"),
        ("WBC 6100 cells/uL 4000-11000", "cells/uL"),
        ("WBC 6.1 K/uL 4-11", "10^9/L"),
        ("WBC 6.1 Thousand/uL", "10^9/L"),
        ("WBC 6.1 x1000/uL", "10^9/L"),
        ("WBC 6.1 x10^3", "10^9/L"),
        ("WBC 6100 cells/mm3 4000-11000", "cells/mm3"),
        ("WBC 6100 /uL 4000-11000", "/uL"),
        ("Hemoglobin 13.5 g% 12-16", "g%"),
        ("Creatinine 1.2 mg/100mL 0.7-1.3", "mg/100mL"),
        ("Haematocrit 0.38 L/L", "L/L"),
        ("WBC 6.1 x10E3/uL", "10^9/L"),
        ("WBC 6100 10*6/L 4000-11000", "10^6/L"),
        ("ALT 30 Units/L", "U/L"),
        ("Potassium 4.2 mEq/L 3.5-5.1", "mmol/L"),
        ("TSH 2.1 uIU/mL 0.4-4.0", "mIU/L"),
    ],
)
def test_a_unit_that_is_not_the_catalogues_is_kept(line, unit):
    (c,) = extract_lab_results(line)
    assert (c.unit, c.range_unread) == (unit, False)


def test_a_unit_that_cannot_be_read_marks_the_row() -> None:
    # The printed text stays, unless it is too long to save.
    for unit, kept in (("lakh/zzz", "lakh/zzz"), ("x" * 60 + "/L", "10^9/L")):
        (lab,) = extract_lab_results(f"WBC 6 {unit} 4-11")
        assert (lab.unit, lab.ref_low, lab.ref_high) == (kept, None, None)
        assert lab.range_unread


def test_a_second_reader_row_of_another_result_marks_nothing() -> None:
    first, second = extract_lab_results(
        "ALT 30 U/L 01/01/2024\nALT 52 U/L 10-40 H 01/06/2025", day_first=True
    )
    merged = merge_labs([first, second], [replace(second, source="llm")])
    assert [(c.value, c.range_unread, c.conflict) for c in merged] == [
        (30, False, None),
        (52, False, None),
    ]
