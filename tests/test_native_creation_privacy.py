"""Source parity gate for native create-body omission.

Behavioral serialization coverage belongs to Android PrivateCreationTest and Swift
PrivateCreationTests; this gate can run without either native toolchain. An unchosen
flag must stay absent so RecordCreate/SupplementCreate use the server's family default.
Other domains retain their server defaults; genetics deliberately defaults private.
Twins: web components/PrivateCreation.test.tsx; tests/test_intake.py and
test_private_creation_pg.py cover the actual server omission policy.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CREATES = {
    "RecordCreate",
    "SupplementCreate",
    "LabPanelCreate",
    "TreatmentCycleCreate",
    "PregnancyCreate",
    "CycleLogCreate",
    "GeneticVariantCreate",
}
SOURCES = {
    "android": "android/app/src/main/java/com/dossiermd/data/ApiModels*.kt",
    "ios": "ios/DossierMD/Data/ApiModels*.swift",
}


def _privacy_fields(platform: str) -> dict[str, str]:
    fields = {}
    for path in ROOT.glob(SOURCES[platform]):
        text = path.read_text()
        declarations = list(re.finditer(r"^(?:data class|struct) (\w+)", text, re.MULTILINE))
        for index, declaration in enumerate(declarations):
            name = declaration[1]
            end = declarations[index + 1].start() if index + 1 < len(declarations) else len(text)
            field = re.search(
                r"^\s*([^\n]*\b(?:val|var) exclude_from_processing:[^\n]+)",
                text[declaration.end() : end],
                re.MULTILINE,
            )
            if name.endswith("Create") and field:
                assert name not in fields, f"Duplicate create DTO: {name}"
                fields[name] = field[1].split("//", 1)[0].strip().rstrip(",")
    return fields


@pytest.mark.parametrize("platform", SOURCES)
def test_every_native_privacy_create_is_audited(platform):
    assert _privacy_fields(platform).keys() == CREATES


@pytest.mark.parametrize("platform", SOURCES)
@pytest.mark.parametrize("name", sorted(CREATES - {"GeneticVariantCreate"}))
def test_native_create_omits_unchosen_privacy(platform, name):
    field = _privacy_fields(platform)[name]
    expected = (
        r"val exclude_from_processing:\s*Boolean\?\s*=\s*null"
        if platform == "android"
        else r"var exclude_from_processing:\s*Bool\?(?:\s*=\s*nil)?"
    )
    assert re.fullmatch(expected, field), (
        f"{platform} {name} sends an unchosen privacy value: {field}"
    )


@pytest.mark.parametrize("platform", SOURCES)
def test_native_genetics_keeps_the_stronger_private_default(platform):
    field = _privacy_fields(platform)["GeneticVariantCreate"]
    expected = (
        r"val exclude_from_processing:\s*Boolean\s*=\s*true"
        if platform == "android"
        else r"@DefaultTrue var exclude_from_processing:\s*Bool\s*=\s*true"
    )
    assert re.fullmatch(expected, field)
