"""Unit tests for the food-database importer against the shapes the real dumps ship.
No DB: the Postgres upsert is stubbed out, the streaming + parse loop is what's under test."""

from __future__ import annotations

import asyncio
import json

from app.services import food_import
from app.services.food_import import (
    default_refs,
    import_food_dump,
    iter_usda,
    parse_off,
    parse_usda,
    resolve_records,
)


def _usda_food(fdc_id: int, kcal: float) -> dict:
    return {
        "fdcId": fdc_id,
        "description": f"Food {fdc_id}",
        "foodNutrients": [{"nutrient": {"number": "208", "unitName": "kcal"}, "amount": kcal}],
    }


class _StubSession:
    async def commit(self) -> None:
        pass


def test_usda_dump_with_null_array_entries_imports_the_real_foods(tmp_path, monkeypatch):
    """USDA's 2026-04-30 Foundation Foods release ends its FoundationFoods array with 32
    literal `null` entries. Those must be skipped, not crash the whole import."""
    dump = tmp_path / "foundation.json"
    dump.write_text(
        json.dumps({"FoundationFoods": [_usda_food(1, 100.0), _usda_food(2, 50.0), None, None]})
    )
    upserted: list[str] = []

    async def fake_upsert(session, source, foods):
        upserted.extend(f.external_id for f in foods)
        return len(foods)

    monkeypatch.setattr(food_import, "upsert_foods", fake_upsert)
    result = asyncio.run(
        import_food_dump(
            _StubSession(),  # type: ignore[arg-type]
            source="usda",
            records=iter_usda(str(dump)),
            parser=parse_usda,
        )
    )
    assert upserted == ["1", "2"]
    assert result == {"seen": 4, "imported": 2, "skipped": 2}


def test_usda_energy_falls_back_to_atwater_when_208_is_absent():
    """Recent Foundation Foods report energy only as nutrient 958 (Atwater Specific) and/or
    957 (Atwater General) — no 208. Without a fallback those foods have 0 kcal and the import
    skips them as having no nutrition (268 of 363 in the 2026-04-30 release)."""

    def food(*energy: tuple[str, float]) -> dict:
        return {
            "fdcId": 9,
            "description": "Lentils, dry",
            "foodNutrients": [
                {"nutrient": {"number": n, "unitName": "kcal"}, "amount": a} for n, a in energy
            ],
        }

    assert parse_usda(food(("957", 360.0), ("958", 352.0))).nutrients["calories"] == 352.0
    assert parse_usda(food(("957", 360.0))).nutrients["calories"] == 360.0
    # 208 (the classic Energy nutrient) still wins when present.
    assert parse_usda(food(("208", 340.0), ("958", 352.0))).nutrients["calories"] == 340.0


def test_off_csv_export_reads_like_the_jsonl_dump(tmp_path):
    """The CSV export is the default OFF source (1.3 GB vs the JSONL's 13 GB). Its rows must
    parse to the same food as the JSONL record would, scan count included."""
    import gzip

    header = [
        "code",
        "product_name",
        "brands",
        "unique_scans_n",
        "ingredients_text",
        "energy-kcal_100g",
        "proteins_100g",
        "sodium_100g",
    ]
    rows = [
        [
            "3017620422003",
            "Nutella",
            "Ferrero,Nutella",
            "1520",
            "sugar, palm oil",
            "539",
            "6.3",
            "0.041",
        ],
        ["123", "Too few columns"],  # malformed: skipped, never column-shifted
        ["4000", "Unscanned bar", "", "", "", "480", "", ""],
    ]
    dump = tmp_path / "en.openfoodfacts.org.products.csv.gz"
    with gzip.open(dump, "wt", encoding="utf-8") as f:
        f.write("\n".join("\t".join(r) for r in [header, *rows]) + "\n")

    foods = [parse_off(o) for o in resolve_records("off", str(dump))]

    assert [f.external_id for f in foods] == ["3017620422003", "4000"]
    nutella, bar = foods
    assert (nutella.brand, nutella.popularity) == ("Ferrero", 1520)
    assert nutella.nutrients["calories"] == 539.0
    assert nutella.nutrients["protein_g"] == 6.3
    assert round(nutella.nutrients["sodium_mg"], 3) == 41.0
    assert bar.popularity is None


def test_usda_release_zip_streams_without_extraction(tmp_path):
    """USDA publishes only zips. The admin import reads one directly — the shape the admin
    page needs, since it can't point at a server path."""
    import zipfile

    archive = tmp_path / "FoodData_Central_foundation_food_json_2026-04-30.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr(
            "FoodData_Central_foundation_food_json_2026-04-30.json",
            json.dumps({"FoundationFoods": [_usda_food(7, 120.0), None]}),
        )

    foods = [parse_usda(o) for o in resolve_records("usda", str(archive)) if isinstance(o, dict)]

    assert [(f.external_id, f.nutrients["calories"]) for f in foods] == [("7", 120.0)]


def test_admin_triggered_import_still_refuses_server_paths(tmp_path):
    import pytest

    with pytest.raises(ValueError, match="URL is required"):
        resolve_records("usda", str(tmp_path / "x.zip"), allow_local=False)


def test_an_import_with_no_url_loads_the_configured_defaults():
    assert default_refs("off")[0].endswith("en.openfoodfacts.org.products.csv.gz")
    usda = default_refs("usda")
    assert len(usda) == 2 and all(u.endswith(".zip") for u in usda)


def test_off_codes_too_long_for_the_columns_never_abort_the_import():
    """A full OFF import died at row 316,000 on "value too long for type character varying(32)":
    227 codes are GS1 DataMatrix strings, not shop barcodes, and one exceeds even the 64-char
    id. Such a product still imports (no barcode); one whose id can't be stored is skipped."""

    def off(code: str) -> dict:
        return {"code": code, "product_name": "Yoghurt", "nutriments": {"energy-kcal_100g": "60"}}

    datamatrix = "1010062862210134115260823103933061"  # 34 chars
    food = parse_off(off(datamatrix))
    assert (food.external_id, food.barcode) == (datamatrix, None)
    assert parse_off(off("3017620422003")).barcode == "3017620422003"
    assert parse_off(off("9" * 65)) is None
