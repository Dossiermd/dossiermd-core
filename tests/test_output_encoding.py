"""Pure goldens for the format-boundary output encoders."""

from __future__ import annotations

import io
import time
import types
import unicodedata
import zipfile

import pytest

pytestmark = pytest.mark.security_foundation

FIXTURE_ZIP_TIME = (2026, 10, 16, 12, 0, 0)


@pytest.fixture(autouse=True)
def _frozen_zip_clock(monkeypatch):
    """writestr stamps ZipInfo from zipfile's own clock; pin it for byte-stable fixtures."""
    fixed = time.struct_time((*FIXTURE_ZIP_TIME, 4, 289, 0))
    monkeypatch.setattr(
        zipfile, "time", types.SimpleNamespace(time=lambda: 0.0, localtime=lambda _=None: fixed)
    )


def test_flat_zip_names_normalize_and_allocate_final_names():
    from app.services.output_encoding import ZipEntries

    source = [
        "../../a.pdf",
        "/a.pdf",
        r"C:\tmp\a_2.pdf",
        "e\u0301.pdf",
        "é.pdf",
        "A.PDF",
        "\x00\r\n\u202efile.pdf",
        "界" * 1000 + ".pdf",
        "pаtient-患者.pdf",
        "CON.pdf",
        "...",
    ]
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        entries = ZipEntries(archive)
        names = [entries.write_flat(name, str(i).encode()) for i, name in enumerate(source)]
    assert names[:3] == ["a.pdf", "a_2.pdf", "a_2_2.pdf"]
    assert names[3:6] == ["é.pdf", "é_2.pdf", "A_3.PDF"]
    assert names[6] == "file.pdf"
    assert names[8:] == ["pаtient-患者.pdf", "file-CON.pdf", "file"]
    assert all(len(name.encode("utf-8")) <= 180 for name in names)
    assert all("/" not in name and "\\" not in name for name in names)
    assert len({unicodedata.normalize("NFC", n.casefold()) for n in names}) == len(names)
    with zipfile.ZipFile(stream) as archive:
        assert archive.namelist() == names
        assert [archive.read(n) for n in names] == [str(i).encode() for i in range(len(source))]
        assert {info.date_time for info in archive.infolist()} == {FIXTURE_ZIP_TIME}


@pytest.mark.parametrize(
    "path",
    ["../x", "/x", r"C:\x", "a//b", "a/./b", "a/../b", "x\x00", "a/CON.txt"],
)
def test_generated_zip_paths_refuse_instead_of_rewriting(path):
    from app.services.output_encoding import ZipEntries

    with zipfile.ZipFile(io.BytesIO(), "w") as archive:
        with pytest.raises(ValueError, match="^invalid ZIP entry$"):
            ZipEntries(archive).write_path(path, b"data")
        assert archive.namelist() == []


@pytest.mark.parametrize(
    "path",
    [
        "",
        "a/",
        ".hidden",
        "trailing.",
        "a" * 181,
        "/".join(["d" * 100] * 11),
        "dossier\u00e9.json",
        "a b.json",
        "lpt9",
        "Aux.tar.gz",
    ],
)
def test_generated_zip_paths_refuse_noncanonical_components(path):
    from app.services.output_encoding import ZipEntries

    with zipfile.ZipFile(io.BytesIO(), "w") as archive:
        with pytest.raises(ValueError, match="^invalid ZIP entry$") as refused:
            ZipEntries(archive).write_path(path, b"data")
        assert archive.namelist() == []
    if path:
        assert path not in str(refused.value)


def test_generated_zip_paths_keep_the_current_layout_exactly():
    from app.services.output_encoding import ZipEntries

    member, document = (
        "0b9a3c84-1f04-4c0c-9a65-6a3f2c3e8a10",
        "6f1d2b9e-6c51-4a1e-8d0a-0c8f3a2b1d44",
    )
    layout = [
        "manifest.json",
        "README.md",
        "index.html",
        "data/family.json",
        "fhir/bundle.json",
        f"documents/{member}/{document}.pdf",
        f"photos/{member}.png",
        f"meal-photos/{member}/{document}.jpg",
        f"viewer/previews/{document}.png",
        "viewer/THIRD-PARTY-LICENSES.txt",
        "viewer/data/measurements_daily-000.js",
        "viewer/data/boot.js",
        f"documents/{document}.bin",
    ]
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        entries = ZipEntries(archive)
        assert [entries.write_path(path, path) for path in layout] == layout
    with zipfile.ZipFile(stream) as archive:
        assert archive.namelist() == layout
        assert [archive.read(n).decode() for n in layout] == layout


def test_zip_collision_checks_truncated_and_reserved_names():
    from app.services.output_encoding import ZipEntries

    long_a = "患" * 70 + "A-first.pdf"
    long_b = "患" * 70 + "B-second.pdf"
    source = [
        long_a,
        long_b,
        "Report.PDF",
        "report.pdf",
        "REPORT.pdf",
        "nul.txt",
        "NUL.txt",
        "com1",
        "LPT9.tar.gz",
        "name",
        "name_2",
        "name",
        "Stra\u00dfe.txt",
        "STRASSE.txt",
        "o\u0308.txt",
        "\u00f6.txt",
    ]
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        entries = ZipEntries(archive)
        names = [entries.write_flat(name, b"x") for name in source]
    keys = [unicodedata.normalize("NFC", unicodedata.normalize("NFC", n).casefold()) for n in names]
    assert len(set(keys)) == len(names)
    assert all(len(n.encode("utf-8")) <= 180 for n in names)
    # Truncation keeps the extension and never splits a code point.
    assert names[0].endswith(".pdf") and names[1].endswith(".pdf")
    assert names[0] != names[1]
    assert names[2:5] == ["Report.PDF", "report_2.pdf", "REPORT_3.pdf"]
    assert names[5:9] == ["file-nul.txt", "file-NUL_2.txt", "file-com1", "file-LPT9.tar.gz"]
    assert names[9:12] == ["name", "name_2", "name_3"]
    assert names[12:14] == ["Straße.txt", "STRASSE_2.txt"]
    assert names[14:] == ["ö.txt", "ö_2.txt"]
    # The same over-long name twice: the suffix is fitted inside the byte budget.
    with zipfile.ZipFile(io.BytesIO(), "w") as archive:
        entries = ZipEntries(archive)
        first, second = (entries.write_flat("界" * 1000 + ".pdf", b"x") for _ in range(2))
    assert first != second and second.endswith("_2.pdf")
    assert len(first.encode()) <= 180 and len(second.encode()) <= 180
    assert len(first.encode()) > 170


def test_generated_zip_paths_share_one_namespace():
    from app.services.output_encoding import ZipEntries

    with zipfile.ZipFile(io.BytesIO(), "w") as archive:
        entries = ZipEntries(archive)
        entries.write_path("manifest.json", b"{}")
        entries.write_path("Data/a.json", b"{}")
        entries.write_path("viewer/app.js", b"")
        for path in (
            "manifest.json",
            "MANIFEST.json",
            "data/b.json",
            "DATA/a.json",
            "Data/A.json",
            "viewer",
            "manifest.json/inner.txt",
        ):
            with pytest.raises(ValueError, match="^duplicate ZIP entry$") as refused:
                entries.write_path(path, b"x")
            assert path not in str(refused.value)
        with pytest.raises(ValueError, match="^duplicate ZIP entry$"):
            with entries.open_path("Manifest.json"):
                pass
        # A flat name never lands on a generated file or directory: it is allocated past them.
        assert entries.write_flat("manifest.json", b"x") == "manifest_2.json"
        assert entries.write_flat("VIEWER", b"x") == "VIEWER_2"
        assert entries.write_flat("data", b"x") == "data_2"
        # Generated paths are checked against flat names too.
        with pytest.raises(ValueError, match="^duplicate ZIP entry$"):
            entries.write_path("Manifest_2.json", b"x")
        assert archive.namelist() == [
            "manifest.json",
            "Data/a.json",
            "viewer/app.js",
            "manifest_2.json",
            "VIEWER_2",
            "data_2",
        ]


def test_streamed_zip_members_use_the_same_namespace():
    from app.services.output_encoding import ZipEntries

    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
        entries = ZipEntries(archive)
        with entries.open_path("documents/one.bin", force_zip64=True) as member:
            member.write(b"cipher")
            member.write(b"text")
        with pytest.raises(ValueError, match="^duplicate ZIP entry$"):
            entries.write_path("documents/one.bin", b"again")
        with pytest.raises(ValueError, match="^invalid ZIP entry$"):
            with entries.open_path("../escape.bin"):
                pass
    with zipfile.ZipFile(stream) as archive:
        assert archive.namelist() == ["documents/one.bin"]
        assert archive.read("documents/one.bin") == b"ciphertext"


def test_zip_write_failure_does_not_publish_a_reference(monkeypatch):
    from app.services.output_encoding import ZipEntries

    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        entries = ZipEntries(archive)
        real = archive.writestr
        calls = []

        def failing(name, data, *args, **kwargs):
            calls.append(name)
            if len(calls) <= 2:
                raise OSError("disk full")
            return real(name, data, *args, **kwargs)

        monkeypatch.setattr(archive, "writestr", failing)
        with pytest.raises(OSError):
            entries.write_flat("a.pdf", b"x")
        with pytest.raises(OSError):
            entries.write_path("data/a.json", b"x")
        # Neither failed name was published: the same names are still free.
        assert entries.write_flat("a.pdf", b"x") == "a.pdf"
        assert entries.write_path("data/a.json", b"y") == "data/a.json"

        class Broken(Exception):
            pass

        with pytest.raises(Broken):
            with entries.open_path("documents/x.bin") as member:
                member.write(b"partial")
                raise Broken
        # zipfile records a streamed member when it closes, even on error, so its name
        # stays taken: the archive can never hold two members under one key.
        with pytest.raises(ValueError, match="^duplicate ZIP entry$"):
            entries.write_path("documents/x.bin", b"again")
    with zipfile.ZipFile(stream) as archive:
        assert archive.read("a.pdf") == b"x"
        assert archive.read("data/a.json") == b"y"


def test_zip_names_stage_without_an_archive():
    from app.services.output_encoding import ZipNames

    names = ZipNames()
    assert names.check_path("documents/m/d.pdf") == "documents/m/d.pdf"
    # Checking reserves nothing; only add() publishes a written name.
    assert names.check_path("documents/m/d.pdf") == "documents/m/d.pdf"
    names.add("documents/m/d.pdf")
    with pytest.raises(ValueError, match="^duplicate ZIP entry$"):
        names.check_path("documents/m/d.pdf")
    with pytest.raises(ValueError, match="^duplicate ZIP entry$"):
        names.check_path("Documents/m/x.pdf")
    with pytest.raises(ValueError, match="^invalid ZIP entry$"):
        names.check_path("documents/../d.pdf")


def test_portable_staging_refuses_a_repeated_path_instead_of_replacing_it():
    import asyncio
    import uuid

    from app.export.portable import _PreparedArchiveFiles
    from app.services.zip_build import AsyncZipWriter, zip_build_slot

    async def emit(staged: _PreparedArchiveFiles) -> io.BytesIO:
        async with zip_build_slot(uuid.uuid4(), family_engine=None) as slot:
            writer = AsyncZipWriter(slot, spool=io.BytesIO())
            await staged.emit(writer, {}, family_id=None)
            return await writer.finish()

    staged = _PreparedArchiveFiles()
    try:
        assert staged.write_path("documents/m/d.pdf", b"one") == "documents/m/d.pdf"
        with pytest.raises(ValueError, match="^duplicate ZIP entry$"):
            staged.write_path("documents/m/D.PDF", b"two")
        with pytest.raises(ValueError, match="^invalid ZIP entry$"):
            staged.write_path("documents/m/../x.pdf", b"three")
        assert staged.namelist() == ["documents/m/d.pdf"]
        stream = asyncio.run(emit(staged))
        with zipfile.ZipFile(stream) as archive:
            assert archive.read("documents/m/d.pdf") == b"one"
    finally:
        staged.close()


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("a\u2028b\u2029c.pdf", "abc.pdf"),
        ("\ue000x\U000f0000y.pdf", "xy.pdf"),
        ("z\u0378.pdf", "z.pdf"),
        ("\u00a0\u3000report.pdf\u3000\u00a0", "report.pdf"),
        ("COM\u00b9.txt", "file-COM\u00b9.txt"),
        ("lpt\u00b3", "file-lpt\u00b3"),
        ("CONIN$", "file-CONIN$"),
        ("conout$.log", "file-conout$.log"),
        ("CON\u00a0.pdf", "file-CON.pdf"),
        ("a" * 174 + "\u00a0bbb.pdf", "a" * 174 + ".pdf"),
        # Truncation and the trailing trim must not expose a device stem again.
        ("CON" + " " * 300 + "x.pdf", "file-CON.pdf"),
        ("CON" + " " * 300 + "x", "file-CON"),
        ("aux" + " " * 200 + "y.txt", "file-aux.txt"),
        ("COM1" + chr(0x3000) * 80 + "q.pdf", "file-COM1.pdf"),
    ],
)
def test_flat_names_drop_separators_private_use_and_edge_unicode_space(name, expected):
    from app.services.output_encoding import canonical_flat_name

    assert canonical_flat_name(name) == expected


# --- Content-Disposition -------------------------------------------------------

RESUME = "r" + chr(0xE9) + "sum" + chr(0xE9) + "-" + chr(0x60A3) + chr(0x8005) + ".pdf"


def _header_parts(value: str) -> tuple[str, str]:
    from urllib.parse import unquote

    fallback, extended = value.split("; filename*=", 1)
    assert extended.startswith("UTF-8''")
    return fallback, unquote(extended.removeprefix("UTF-8''"), errors="strict")


def assert_safe_disposition(value: str, name: str, disposition: str = "attachment") -> None:
    """A served Content-Disposition: ASCII only, exactly one fallback and one RFC 5987
    parameter, both naming ``name`` (an ASCII producer/C3 name)."""
    __tracebackhide__ = True
    assert all(32 <= ord(c) <= 126 for c in value)
    assert value == f"{disposition}; filename=\"{name}\"; filename*=UTF-8''{name}"


def test_unicode_disposition_is_ascii_and_rfc5987():
    from app.services.output_encoding import content_disposition

    value = content_disposition(RESUME)
    value.encode("ascii")
    fallback, decoded = _header_parts(value)
    assert fallback == 'attachment; filename="resume-.pdf"'
    assert decoded == RESUME
    assert content_disposition("file.bin", disposition="inline").startswith("inline;")


@pytest.mark.parametrize(
    "name",
    [
        "x" + chr(13) + chr(10) + "X-Test: yes.pdf",
        'a";x.pdf',
        chr(0) + chr(0x202E) + chr(0x60A3) + chr(0x8005) + ".pdf",
        "it's 100% ;ok.pdf",
        "literal%0D%0Abreak.pdf",
        "a" + chr(0x2028) + "b.pdf",
    ],
)
def test_disposition_contains_no_raw_controls_or_header_injection(name):
    from starlette.responses import Response

    from app.services.output_encoding import canonical_flat_name, content_disposition

    value = content_disposition(name)
    response = Response(b"body", headers={"content-disposition": value})
    assert response.headers["content-disposition"] == value
    raw = [v for k, v in response.raw_headers if k == b"content-disposition"]
    assert raw == [value.encode("ascii")]
    assert all(32 <= ord(c) <= 126 for c in value)
    assert value.count("filename*=UTF-8''") == 1
    assert value.count('filename="') == 1
    fallback, decoded = _header_parts(value)
    # The quoted fallback carries no quote, semicolon, percent or backslash of its own.
    inner = fallback.removeprefix('attachment; filename="').removesuffix('"')
    assert not set(inner) & set('";%\\')
    # Decoding once gives the bounded canonical label, never a second header.
    assert decoded == canonical_flat_name(name)
    assert chr(13) not in decoded and chr(10) not in decoded


def test_disposition_bounds_long_mixed_and_empty_names():
    from app.services.output_encoding import content_disposition

    long_value = content_disposition(chr(0x754C) * 1000 + ".pdf")
    _, decoded = _header_parts(long_value)
    assert len(decoded.encode("utf-8")) <= 180 and decoded.endswith(".pdf")
    assert len(long_value) < 1200
    assert _header_parts(content_disposition("e" + chr(0x301) + ".txt"))[1] == chr(0xE9) + ".txt"
    assert content_disposition("").startswith('attachment; filename="file";')
    assert content_disposition(".pdf").startswith('attachment; filename="pdf";')
    assert content_disposition(chr(0x60A3) + ".pdf").startswith('attachment; filename="file.pdf";')
    assert content_disposition("CON.pdf").startswith('attachment; filename="file-CON.pdf";')
    # The ASCII fallback is judged again after NFKD: fullwidth CON, an ellipsis.
    fullwidth = chr(0xFF23) + chr(0xFF2F) + chr(0xFF2E) + ".pdf"
    assert content_disposition(fullwidth).startswith('attachment; filename="file-CON.pdf";')
    assert _header_parts(content_disposition(fullwidth))[1] == fullwidth
    ellipsis = chr(0x2026) + "abc.pdf"
    assert content_disposition(ellipsis).startswith('attachment; filename="abc.pdf";')
    long_device = content_disposition("CON" + " " * 300 + "x.pdf")
    assert long_device.startswith('attachment; filename="file-CON.pdf";')


@pytest.mark.parametrize("disposition", ["Inline", "form-data", "attachment; x=1", ""])
def test_invalid_disposition_is_refused_with_fixed_text(disposition):
    from app.services.output_encoding import content_disposition

    with pytest.raises(ValueError, match="^invalid disposition$"):
        content_disposition("a.pdf", disposition=disposition)  # type: ignore[arg-type]


def test_file_response_headers_encode_through_the_disposition_seam():
    import uuid

    from app.services.file_safety import ZIP_SAFETY, classify_file, file_response_headers

    file_id = uuid.UUID("6f1d2b9e-6c51-4a1e-8d0a-0c8f3a2b1d44")
    pdf = classify_file("a.pdf", "application/pdf", b"%PDF-1.7\n%%EOF")
    inline = file_response_headers(file_id, pdf, download=False)["content-disposition"]
    assert inline == (
        f'{pdf.disposition}; filename="{file_id}.{pdf.suffix}"; '
        f"filename*=UTF-8''{file_id}.{pdf.suffix}"
    )
    headers = file_response_headers(file_id, ZIP_SAFETY, download=True)
    assert headers["content-disposition"].startswith(f'attachment; filename="{file_id}.zip";')
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["cache-control"] == "no-store"


# --- Markup text ---------------------------------------------------------------


def _markup_vectors() -> list[dict[str, str]]:
    import json
    from pathlib import Path

    path = Path(__file__).parent / "fixtures" / "output_encoding.json"
    return json.loads(path.read_text(encoding="utf-8"))["markup"]


@pytest.mark.parametrize("row", _markup_vectors(), ids=lambda row: row["name"])
def test_markup_text_matches_the_shared_vectors_and_parses_once(row):
    import defusedxml.ElementTree as ET

    from app.services.output_encoding import markup_text

    assert markup_text(row["input"]) == row["encoded"]
    root = ET.fromstring(f"<div xmlns='http://www.w3.org/1999/xhtml'>{row['encoded']}</div>")
    assert (root.text or "") == row["decoded"]
    assert list(root) == []


# --- CSV cells -----------------------------------------------------------------

_SPACE, _TAB, _CR, _LF, _NUL, _BOM = " ", chr(9), chr(13), chr(10), chr(0), chr(0xFEFF)


@pytest.mark.parametrize(
    "text",
    [
        "=1+1",
        "+cmd",
        "-5",
        "@SUM(A1:A2)",
        _SPACE + _TAB + "=1",
        _CR + _LF + "+1",
        _NUL + "-1",
        _BOM + "@x",
        chr(0x202E) + "=HYPERLINK()",
        chr(0x3000) + "-2",
    ],
)
def test_csv_formula_string_gets_one_apostrophe(text):
    from app.services.output_encoding import csv_cell

    assert csv_cell(text) == "'" + text
    assert csv_cell("'" + text) == "'" + text


def test_csv_preserves_numeric_negatives_and_benign_strings():
    from app.services.output_encoding import csv_cell

    for number in (-5, -5.25, 0, 2.5):
        assert csv_cell(number) == number
        assert type(csv_cell(number)) is type(number)
    for text in ("", "normal", "患者", "a,b", 'a"b', "line1" + _LF + "line2", "  ordinary", _TAB):
        assert csv_cell(text) == text
    assert csv_cell(None) is None


def test_csv_cells_round_trip_through_the_csv_module():
    import csv
    import io

    from app.services.output_encoding import csv_cell

    row = ["=1+1", 'say "hi", ok', "a" + _CR + _LF + "b", -5.25, "-5", None]
    out = io.StringIO(newline="")
    csv.writer(out).writerow([csv_cell(c) for c in row])
    [parsed] = list(csv.reader(io.StringIO(out.getvalue(), newline="")))
    assert parsed == ["'=1+1", 'say "hi", ok', "a" + _CR + _LF + "b", "-5.25", "'-5", ""]


@pytest.mark.parametrize("column", range(13))
def test_csv_every_string_column_of_an_export_row_is_guarded(column):
    """Each string column of a measurement CSV row (``measured_at``, metric, unit, source,
    source app, notes, the entered/canonical columns, and value2 / entered_value2
    when a string) gets the guard; numbers do not."""
    from app.services.measurement_export import _HEADER
    from app.services.output_encoding import csv_cell

    row: list[str | float | int] = [
        "2026-07-01T06:00:00+00:00",
        "Mood",
        -5.25,
        "",
        "unit",
        "device",
        "Polar",
        "",
        -5.25,
        "",
        "unit",
        "ready",
        1,
    ]
    assert len(row) == len(_HEADER)
    if isinstance(row[column], (int, float)):
        assert csv_cell(row[column]) == row[column]
        return
    row[column] = "-" + _HEADER[column] + "@x"
    encoded = [csv_cell(cell) for cell in row]
    assert encoded[column] == "'" + row[column]
    assert [c for i, c in enumerate(encoded) if i != column] == [
        c for i, c in enumerate(row) if i != column
    ]
