"""An import reads an archive's readings a piece at a time, whatever their number."""

import io
import json
import tracemalloc
import zipfile

import pytest

from app.config import get_settings
from app.export import portable
from app.export.staged_readings import ImportedReadings
from app.services.archive_import import ArchiveTooLarge

_NAME = "data/measurements.json"


def _load(raw: bytes, *, max_bytes=10**9, max_rows=10**9) -> list[dict]:
    readings = ImportedReadings()
    try:
        readings.load(io.BytesIO(raw), member_ids={"m"}, max_bytes=max_bytes, max_rows=max_rows)
        rows = list(readings)
        assert len(readings) == len(rows) and rows == list(readings)
        return rows
    finally:
        readings.close()


def _zip(raw: bytes) -> zipfile.ZipFile:
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(_NAME, raw)
    return zipfile.ZipFile(archive)


def test_values_and_their_types_are_kept():
    rows = [
        {"member_id": "m", "value": 2, "value2": 0.1 + 0.2, "notes": 'é\u2028"\n', "unit": None},
        {"member_id": "m", "value": 2.0, "canonical_value": -0.0},
    ]
    read = _load(json.dumps(rows, indent=2).encode())
    assert read == rows
    assert [type(row["value"]) for row in read] == [int, float]
    assert _load(b" \n[]\n") == []
    # A field of a later version is ignored, whatever it holds.
    assert _load(b'[{"member_id": "m", "later": [[1]]}]') == [{"member_id": "m"}]
    # So is a reading of nobody in the archive.
    assert _load(b'[{"member_id": "x", "custom_metric": "Zinc"}, {"id": "a"}]') == []


@pytest.mark.parametrize(
    ("raw", "refusal"),
    [
        (b'{"id": "a"}', "is not a list"),
        (b"", "is not a list"),
        (b'[{"id": "a"}, 7]', "row 2 is not an object"),
        (b'[{"id": "a", "value": [1]}]', "row 1 has a value that cannot be stored"),
        (b'[{"id": "a"}, {"value": NaN}]', "row 2 has a value that cannot be stored"),
        (b'[{"value": 1e999}]', "row 1 has a value that cannot be stored"),
        (b'[{"value": 1180591620717411303424}]', "row 1 has a value that cannot be stored"),
        (b'[{"notes": "x\\ud800y"}]', "row 1 has a value that cannot be stored"),
        (b'[{"notes": "x\\udc00y"}]', "row 1 has a value that cannot be stored"),
        (b'[{"notes": "\xff"}]', "can't be read after row 0"),
        (b'[{"id": "a"}] x', "can't be read after row 1"),
        (b'[{"id": "a"}', "can't be read after row 1"),
        (b'[{"id": "a"},]', "can't be read after row 1"),
        (b'[{"id": "a"} {"id": "b"}]', "can't be read after row 1"),
        (b'[{"id": bad}, ' + b'{"id": "a"},' * 200_000, "can't be read after row 0"),
        (json.dumps([{"notes": "n" * (5 * 2**20)}]).encode(), "can't be read after row 0"),
        (
            json.dumps([{"document_id": "d" * 4001}]).encode(),
            "row 1 has a value that cannot be stored",
        ),
        (b"[" * 200_000, "can't be read after row 0"),
        (b'[{"later": ' + b"[" * 200_000, "can't be read after row 0"),
    ],
)
def test_a_broken_file_is_refused_by_place(raw, refusal):
    tracemalloc.start()
    try:
        with pytest.raises(ValueError) as refused:
            _load(raw)
        assert tracemalloc.get_traced_memory()[1] < 20 * 2**20
    finally:
        tracemalloc.stop()
    assert str(refused.value).removeprefix(_NAME).lstrip(", ") == refusal


@pytest.mark.parametrize("piece", [1, 2, 7])
def test_rows_cut_anywhere_are_read_the_same(monkeypatch, piece):
    monkeypatch.setattr("app.export.staged_readings._READ_BYTES", piece)
    rows = [
        {"member_id": "m", "id": "é\U0001f600", "notes": 'a"]},{\\', "value": -1.5e-7},
        {"member_id": "m", "value": 12},
    ]
    for raw in (json.dumps(rows, ensure_ascii=False), json.dumps(rows, indent=2)):
        assert _load(raw.encode()) == rows


def test_rows_and_bytes_are_capped():
    raw = json.dumps([{"member_id": "m"}] * 3).encode()
    assert len(_load(raw, max_bytes=len(raw), max_rows=3)) == 3
    with pytest.raises(ArchiveTooLarge):
        _load(raw, max_bytes=len(raw) - 1)
    with pytest.raises(ArchiveTooLarge):
        _load(raw, max_rows=2)


def test_only_the_readings_may_pass_the_cap_of_one_file(monkeypatch):
    monkeypatch.setattr(get_settings(), "max_archive_mb", 1 / 16)  # 64 KiB a file
    rows = [{"member_id": "m", "notes": "n" * 400}] * 400
    archive = _zip(json.dumps(rows).encode())
    portable.validate_archive_sizes(archive)
    readings = portable._read_readings(archive, {"m", "y" * 36})
    assert len(readings) == 400
    readings.close()
    with pytest.raises(ArchiveTooLarge):
        portable.validate_archive_sizes(_zip(json.dumps(rows * 5).encode()))  # past the total
    with pytest.raises(ArchiveTooLarge):
        portable._read_readings(_zip(b"[" + b"{}," * 625 + b"{}]"), {"m"})  # past the row count


def test_an_archive_without_readings_has_none():
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("manifest.json", b"{}")
    readings = portable._read_readings(zipfile.ZipFile(archive), {"m"})
    assert list(readings) == [] and len(readings) == 0
    readings.close()


def test_a_long_history_is_not_held_in_memory():
    row = {"id": "x" * 36, "member_id": "y" * 36, "value": 60.5, "notes": "n" * 300}
    archive = _zip(json.dumps([row] * 50_000, indent=2).encode())
    tracemalloc.start()
    try:
        readings = portable._read_readings(archive, {"m", "y" * 36})
        assert sum(1 for _ in readings) == 50_000
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    readings.close()
    assert peak < 4 * 2**20


def test_custom_series_are_named_by_person_and_capped(monkeypatch):
    monkeypatch.setattr("app.export.staged_readings._MAX_SERIES", 2)
    readings = ImportedReadings()
    rows = [{"member_id": who, "custom_metric": name} for who, name in (("m", "A"), ("n", "A"))]
    raw = json.dumps(rows * 2).encode()
    readings.load(io.BytesIO(raw), member_ids={"m", "n"}, max_bytes=10**6, max_rows=10)
    assert readings.series_names == {"m": {"A"}, "n": {"A"}}
    readings.close()
    with pytest.raises(ValueError, match="more than 2 custom series"):
        _load(json.dumps([{"member_id": "m", "custom_metric": n} for n in "ABC"]).encode())
