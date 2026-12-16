"""Semantic registry parity; historical migrations are never executed."""

import ast
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MEDICATION = {
    "analgesic": "Pain relief",
    "nsaid": "Anti-inflammatory medicine",
    "antiplatelet": "Antiplatelet",
    "antibiotic": "Antibiotic",
    "ace_inhibitor": "ACE inhibitor",
    "arb": "Angiotensin receptor blocker",
    "calcium_channel_blocker": "Calcium channel blocker",
    "beta_blocker": "Beta blocker",
    "statin": "Statin",
    "antidiabetic": "Diabetes medicine",
    "insulin": "Insulin",
    "thyroid": "Thyroid medicine",
    "ppi": "Proton pump inhibitor",
    "h2_antagonist": "H2 blocker",
    "bronchodilator": "Bronchodilator",
    "corticosteroid": "Corticosteroid",
    "leukotriene_antagonist": "Leukotriene blocker",
    "antihistamine": "Antihistamine",
    "ssri": "SSRI antidepressant",
    "antidepressant": "Antidepressant",
    "anticonvulsant": "Anticonvulsant",
    "benzodiazepine": "Benzodiazepine",
    "anticoagulant": "Anticoagulant",
    "diuretic": "Diuretic",
    "supplement_rx": "Prescribed vitamin or mineral",
    "other": "Other medicine",
}
SUPPLEMENT = {
    "vitamin": "Vitamin",
    "mineral": "Mineral",
    "botanical": "Botanical / herb",
    "enzyme": "Enzyme",
    "probiotic": "Probiotic",
    "amino_acid": "Amino acid",
    "fatty_acid": "Fatty acid",
    "protein": "Protein",
    "other": "Other",
}


def literal(path, name):
    tree = ast.parse((ROOT / path).read_text())
    node = next(
        n
        for n in tree.body
        if isinstance(n, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == name for t in n.targets)
    )
    return ast.literal_eval(node.value)


def declared_map(path, name, pattern, pair):
    body = re.search(pattern.replace("NAME", name), (ROOT / path).read_text(), re.S)
    assert body, f"Missing literal {name} in {path}"
    return dict(re.findall(pair, body[1]))


@pytest.mark.parametrize(
    "detail",
    [
        {"code": "regimen_class_invalid"},
        "a schedule warning",
        [{"loc": ["body", "name"], "msg": "Field required", "type": "missing"}],
    ],
)
def test_regimen_422_contract_keeps_existing_validation_shapes(detail):
    from app.schemas import RegimenClassInvalidResponse

    assert RegimenClassInvalidResponse.model_validate({"detail": detail}).model_dump(
        exclude_none=True
    ) == {"detail": detail}


def test_class_refusal_requires_its_discriminator():
    from pydantic import ValidationError

    from app.schemas import RegimenClassInvalidResponse

    with pytest.raises(ValidationError):
        RegimenClassInvalidResponse.model_validate({"detail": {}})


def test_every_declared_kind_class_is_writable():
    from app.services.supplement import validate_regimen_class

    for kind, registry in [("medication", MEDICATION), ("supplement", SUPPLEMENT)]:
        for code in registry:
            validate_regimen_class(kind, code)


def test_regimen_screen_has_no_duplicate_kotlin_imports():
    source = (ROOT / "android/app/src/main/java/com/dossiermd/ui/SupplementsScreen.kt").read_text()
    imports = re.findall(r"^import\s+([^\n]+)", source, re.M)
    duplicates = {name for name in imports if imports.count(name) > 1}
    assert not duplicates, f"Conflicting Kotlin imports: {sorted(duplicates)}"
