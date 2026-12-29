"""Unit tests for the heuristic measurement extractor (no DB)."""

from __future__ import annotations

import datetime

import pytest

from app.services.extract import (
    _ocr_rows,
    extract_lab_results,
    extract_measurements,
    extract_text,
    guess_document_date,
)


def test_guess_document_date_prefers_labelled_header_date():
    text = "Acme Pathology\nCollected: 05/06/2025\nHbA1c 42 mmol/mol\nprinted 30/06/2025"
    # The labelled "Collected" date wins over other dates in the body (day-first default).
    assert guess_document_date(text) == datetime.date(2025, 6, 5)


def test_guess_document_date_falls_back_to_first_header_date():
    text = "Dr Smith\n12 March 2024\nDear patient, your results are enclosed."
    assert guess_document_date(text) == datetime.date(2024, 3, 12)


def test_guess_document_date_ignores_future_and_empty():
    future = (datetime.date.today() + datetime.timedelta(days=400)).strftime("%d/%m/%Y")
    assert guess_document_date(f"Report dated {future}") is None
    assert guess_document_date("") is None
    assert guess_document_date("No dates here at all") is None


_CDA = b"""<?xml version="1.0" encoding="UTF-8"?>
<ClinicalDocument xmlns="urn:hl7-org:v3">
  <title>NHS 111 Report</title>
  <component><structuredBody>
    <component><section>
      <title>Assessment</title>
      <text>Patient reports chest pain for 2 hours. Advised to attend A&amp;E.</text>
    </section></component>
    <component><section>
      <title>Disposition</title>
      <text>Ambulance dispatched.</text>
    </section></component>
  </structuredBody></component>
</ClinicalDocument>
"""


def test_cda_narrative_extracted():
    """A CDA / NHS CDAX document yields its title + each section's title + narrative."""
    text = extract_text("application/x-cdax", "report.cdax", _CDA)
    assert "NHS 111 Report" in text
    assert "Assessment" in text
    assert "chest pain for 2 hours" in text
    assert "Ambulance dispatched." in text


def test_cda_via_xml_extension():
    """A CDA arriving as .xml (content-type downgraded to octet-stream on upload) still
    extracts by extension."""
    text = extract_text("application/octet-stream", "report.xml", _CDA)
    assert "NHS 111 Report" in text


def test_cda_xxe_is_not_expanded():
    """An XXE payload (external entity + DOCTYPE) must NOT be expanded — defusedxml
    refuses it, so we extract nothing rather than leaking /etc/passwd."""
    payload = (
        b'<?xml version="1.0"?>\n'
        b'<!DOCTYPE ClinicalDocument [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>\n'
        b'<ClinicalDocument xmlns="urn:hl7-org:v3"><title>&xxe;</title></ClinicalDocument>'
    )
    text = extract_text("application/x-cdax", "evil.cdax", payload)
    assert "root:" not in text
    assert text == ""


def test_non_cda_xml_yields_nothing():
    text = extract_text("application/x-cdax", "x.cdax", b"<note><body>hi</body></note>")
    assert text == ""


def test_bpm_does_not_misparse_as_blood_pressure():
    """'84 bpm (27/05/25 …' must yield heart_rate 84 only — `bp` must not match inside
    `bpm` and read the date '27/05' as blood pressure (which also duplicated the line)."""
    cands = extract_measurements("Heart Rate Monitored: 84 bpm (27/05/25 10:46:00")
    assert any(c.metric_type == "heart_rate" and c.value == 84 for c in cands)
    assert not any(c.metric_type == "blood_pressure" for c in cands)
    assert len(cands) == 1  # not parsed twice


def test_real_blood_pressure_still_parses():
    for text, sys, dia in [
        ("Blood pressure 128/82 mmHg", 128, 82),
        ("BP: 120/80", 120, 80),
    ]:
        cands = extract_measurements(text)
        bp = next(c for c in cands if c.metric_type == "blood_pressure")
        assert bp.value == sys and bp.value2 == dia


def test_per_reading_datetime_is_captured():
    """A document logging several readings at different times keeps each one's own
    timestamp (not all forced to one date) — incl. identical values at different times."""
    text = (
        "Glucose 5.4 mmol/L on 2025-05-27 08:00\n"
        "Glucose 7.1 mmol/L on 2025-05-27 12:30\n"
        "Glucose 5.4 mmol/L on 2025-05-28 08:00"
    )
    cands = [c for c in extract_measurements(text) if c.metric_type == "blood_glucose"]
    times = sorted(c.measured_at for c in cands)
    assert times == [
        "2025-05-27T08:00:00",
        "2025-05-27T12:30:00",
        "2025-05-28T08:00:00",
    ]  # 3 distinct readings, the two 5.4s both kept


def test_uk_slash_datetime_day_first():
    cands = extract_measurements("Heart Rate Monitored: 84 bpm (27/05/25 10:46:00")
    assert cands[0].measured_at == "2025-05-27T10:46:00"


# --- Sleep-study report false positives (synthetic regression examples) ------


def test_per_hour_indices_are_not_heart_rate():
    """'CnAHI = 0.4/hr' must not read as a 0.4 bpm pulse — '/hr' is a per-hour unit,
    not a heart-rate label, and 0.4 is physiologically impossible anyway."""
    text = "Mixed AHI = 0/hr CnAHI = 0.4/hr\nSpO2 > 3% ODI = 1.8/hr"
    assert not any(c.metric_type == "heart_rate" for c in extract_measurements(text))


def test_thresholds_and_axis_labels_are_not_readings():
    """Comparator lines (ODI definitions, time-in-band, chart axes) are thresholds,
    never data points."""
    text = (
        "SpO2 > 3% ODI = 1.8/hr\n"
        "SpO2 Time < 90 %\n"
        "% SpO2 below 60 %\n"
        "% SpO2 5 1\n"
        "Time spent <90% = 1 %"
    )
    assert extract_measurements(text) == []


def test_implausible_values_dropped():
    for text in ("HR 3 bpm", "SpO2 12%", "Temp 12 C", "Pulse 900"):
        assert extract_measurements(text) == [], text
    # …while real readings still parse.
    assert extract_measurements("HR 72 bpm")[0].value == 72


def test_aggregate_stats_are_flagged_not_point_readings():
    """A sleep study's 'Mean SpO2 was 95%' is a summary statistic: kept for review but
    carrying the qualifier so clients badge it and default the row to excluded."""
    cands = extract_measurements("Mean SpO2 was 95% with an absolute nadir of 91%")
    assert len(cands) == 1
    c = cands[0]
    assert c.metric_type == "oxygen_saturation" and c.value == 95
    assert c.qualifier == "mean"
    # A plain reading carries no qualifier.
    assert extract_measurements("SpO2 97%")[0].qualifier is None


def test_document_date_never_comes_from_date_of_birth():
    """'Date of Birth: 07/03/1987' contains the word 'date' and used to win the
    labelled-date race — a 2024 sleep study filed under 1987."""
    text = (
        "Example Sleep Clinic\n"
        "Clinician: Dr Jamie Example\n"
        "Patient ID: SYNTH-001\n"
        "Patient Data\n"
        "First Name: Casey\n"
        "Last Name: Marshall\n"
        "Date of Birth:\n"
        "07/03/1987\n"
        "Recorded Time\n"
        "17/04/2024 22:30:00\n"
    )
    assert guess_document_date(text) == datetime.date(2024, 4, 17)
    # DOB on the SAME line as the value must be skipped too.
    text2 = "Date of Birth: 07/03/1987\nMeasurement date 17/04/2024"
    assert guess_document_date(text2) == datetime.date(2024, 4, 17)


# --- OCR row reassembly -------------------------------------------------------------
# RapidOCR returns one box per text RUN, so a lab row's analyte, value and reference range
# arrive as three separate detections. Everything downstream matches an analyte to a value on
# the SAME line (and quotes that line back to the reviewer as `context`), so regrouping the
# boxes into physical rows is what makes the better OCR engine usable at all.


def _box(x0: float, y0: float, x1: float, y1: float) -> list[list[float]]:
    """A RapidOCR-shaped quadrilateral: 4 (x, y) corners, clockwise from top-left."""
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


def test_ocr_rows_regroups_split_detections_into_one_line():
    """The regression that matters: three detections on one physical row must come back as
    ONE line, in left-to-right order, or the analyte can never be matched to its value."""
    boxes = [
        _box(40, 30, 300, 64),  # "Haemoglobin"
        _box(420, 31, 560, 65),  # "14.2 g/dL"      (slightly off-baseline, as real OCR is)
        _box(700, 29, 900, 63),  # "(13.0 - 17.0)"
    ]
    txts = ["Haemoglobin", "14.2 g/dL", "(13.0 - 17.0)"]
    assert _ocr_rows(boxes, txts) == "Haemoglobin 14.2 g/dL (13.0 - 17.0)"


def test_ocr_rows_separates_distinct_rows_and_orders_them_top_down():
    # Deliberately supplied out of reading order — detection order is not reading order.
    boxes = [
        _box(420, 130, 560, 164),  # row 2, right
        _box(40, 30, 300, 64),  # row 1, left
        _box(420, 31, 560, 65),  # row 1, right
        _box(40, 129, 300, 163),  # row 2, left
    ]
    txts = ["5.6 mmol/L", "Haemoglobin", "14.2 g/dL", "Glucose"]
    assert _ocr_rows(boxes, txts) == "Haemoglobin 14.2 g/dL\nGlucose 5.6 mmol/L"


def test_ocr_rows_keeps_tightly_stacked_rows_apart():
    """Row spacing close to glyph height must NOT collapse two readings onto one line —
    that would invent a reading by pairing one row's analyte with the next row's value."""
    boxes = [_box(40, 0, 300, 20), _box(40, 24, 300, 44), _box(40, 48, 300, 68)]
    txts = ["Sodium 140", "Potassium 4.1", "Chloride 102"]
    assert _ocr_rows(boxes, txts) == "Sodium 140\nPotassium 4.1\nChloride 102"


def test_ocr_rows_degrades_to_empty_string():
    assert _ocr_rows(None, None) == ""
    assert _ocr_rows([], []) == ""
    # Blank detections are dropped rather than emitting empty lines.
    assert _ocr_rows([_box(0, 0, 10, 10)], ["   "]) == ""


def test_lab_value_survives_missing_space_before_unit():
    """OCR of a scan routinely drops the thin space in "72 nmol/L". The value regex used to
    require whitespace after the number, so the line matched NO value and the analyte was
    dropped silently — a missing reading, which is worse than a wrong one because nothing
    signals it. Both spellings must yield the same candidate."""
    spaced = extract_lab_results("Vitamin D 72 nmol/L (50 - 125)")
    tight = extract_lab_results("Vitamin D 72nmol/L (50-125)")
    assert [(c.analyte, c.value, c.unit) for c in spaced] == [("vitamin_d", 72.0, "nmol/L")]
    assert [(c.analyte, c.value, c.unit) for c in tight] == [("vitamin_d", 72.0, "nmol/L")]
    assert tight[0].ref_low == 50.0 and tight[0].ref_high == 125.0


def test_lab_percent_and_ranges_still_parse():
    """Guard the hardened lookahead against over-reach: normal spacing, percents and
    bracketed ranges must be unchanged."""
    rows = extract_lab_results("Haemoglobin 14.2 g/dL (13.0 - 17.0)\nHbA1c 42 mmol/mol")
    assert ("hemoglobin", 14.2) in [(c.analyte, c.value) for c in rows]


def test_lab_extraction_handles_markdown_tables():
    """The vision-OCR tier returns Markdown with tables preserved, and that text
    replaces the plain OCR text before the regexes run over it. So table rows MUST yield the
    same candidates a flat line does — otherwise the better OCR would silently extract less."""
    md = (
        "| Analyte | Result | Unit | Reference |\n"
        "|---|---|---|---|\n"
        "| Haemoglobin | 14.2 | g/dL | 13.0 - 17.0 |\n"
        "| Vitamin D | 72 | nmol/L | 50 - 125 |\n"
    )
    got = {(c.analyte, c.value, c.unit) for c in extract_lab_results(md)}
    assert ("hemoglobin", 14.2, "g/dL") in got
    assert ("vitamin_d", 72.0, "nmol/L") in got


def test_has_text_layer_distinguishes_digital_from_scanned():
    """Gates the vision-OCR tier. A digital PDF's text layer is EXACT, so a VLM must never be
    allowed to re-read and replace it; an image has no text layer and is fair game."""
    from app.services.extract import has_text_layer

    assert has_text_layer("text/plain", "labs.txt", b"Glucose 5.4 mmol/L") is True
    assert has_text_layer("image/png", "scan.png", b"\x89PNG\r\n") is False
    assert has_text_layer("application/pdf", "broken.pdf", b"not really a pdf") is False


def test_eml_multipart_body_is_extracted():
    from email.message import EmailMessage

    msg = EmailMessage()
    msg["From"] = "lab@example.org"
    msg["Subject"] = "Results"
    msg.set_content("BP 120/80 mmHg")
    msg.add_alternative("<p>BP 120/80 mmHg</p>", subtype="html")
    text = extract_text("message/rfc822", "m.eml", msg.as_bytes())
    assert "Subject: Results" in text
    assert "BP 120/80 mmHg" in text


def test_eml_quoted_printable_body_is_decoded():
    raw = (
        b"From: lab@example.org\r\nSubject: QP\r\nMIME-Version: 1.0\r\n"
        b"Content-Type: text/plain; charset=utf-8\r\n"
        b"Content-Transfer-Encoding: quoted-printable\r\n\r\n"
        b"BP=20120/80 Gr=C3=BC=C3=9Fe\r\n"
    )
    text = extract_text("message/rfc822", "q.eml", raw)
    assert "BP 120/80 Grüße" in text
    assert "=20" not in text


@pytest.mark.security_foundation
def test_cda_depth_refuses_before_narrative_retention():
    from parser_runner.contract import ParserFailure

    data = (
        b"<ClinicalDocument><section><text>"
        + b"<b>" * 62
        + b"x"
        + b"</b>" * 62
        + b"</text></section></ClinicalDocument>"
    )
    with pytest.raises(ParserFailure, match="input_limit_exceeded"):
        extract_text("application/xml", "record.xml", data)


@pytest.mark.security_foundation
def test_imported_html_scanner_preserves_unclosed_span():
    from app.services.extract import _strip_html

    assert _strip_html("a <b>x</b> c <unclosed <<") == "a  x  c <unclosed <<"


def test_pages_past_the_output_budget_keep_the_ones_that_fitted(monkeypatch):
    import os
    import sys
    from types import SimpleNamespace

    from PIL import Image

    from app.services.extract import rasterize_pages

    noise = os.urandom(100 * 100 * 3)  # does not compress: about 30 KB a page
    pages = [Image.frombytes("RGB", (100, 100), noise) for _ in range(3)]
    fake = SimpleNamespace(convert_from_bytes=lambda *a, **k: pages)
    monkeypatch.setitem(sys.modules, "pdf2image", fake)
    out = rasterize_pages("application/pdf", "scan.pdf", b"%PDF", output_bytes=70_000)
    assert len(out) == 2 and all(page.startswith(b"\x89PNG") for page in out)
    assert rasterize_pages("application/pdf", "scan.pdf", b"%PDF", output_bytes=100) == []
