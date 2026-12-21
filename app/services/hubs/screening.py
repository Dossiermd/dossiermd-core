"""Screening title matches for hub egress/archive; never query encrypted titles in SQL."""

from app.models.schedule import EventType

# ↔ web/src/lib/screening.ts SCREENINGS + matchesDef (labels/aliases copied verbatim).
SCREENINGS: dict[str, tuple[str, list[str]]] = {
    "cervical_smear": ("Cervical screening (smear test)", ["smear", "cervical"]),
    "mammogram": ("Breast screening (mammogram)", ["mammogram", "breast screening"]),
    "bowel_screening": (
        "Bowel cancer screening",
        ["bowel", "colonoscopy", "colorectal", "fit test"],
    ),
    "psa_discussion": ("Prostate (PSA) discussion", ["psa", "prostate"]),
    "aaa_screen": ("AAA screening (abdominal aortic aneurysm)", ["aaa", "aortic", "aneurysm"]),
    "dental_check": ("Dental check-up", ["dental", "dentist"]),
    "eye_test": ("Eye test (sight check)", ["eye test", "sight test", "optician", "optometrist"]),
    "bp_check": ("Blood pressure check", ["blood pressure check", "health check"]),
    "diabetic_eye_screening": (
        "Diabetic eye screening (retinopathy)",
        ["retinopathy", "diabetic eye", "retinal screening"],
    ),
    "diabetic_foot_check": (
        "Diabetic foot check",
        ["foot check", "foot assessment", "podiatry", "podiatrist", "monofilament"],
    ),
    "urine_acr": (
        "Urine ACR (kidney check)",
        ["urine acr", "albumin creatinine", "microalbumin", "acr test", "kidney check"],
    ),
    "ibd_surveillance_colonoscopy": (
        "IBD surveillance colonoscopy",
        ["colonoscopy", "chromoendoscopy", "ibd surveillance"],
    ),
    "bone_density_scan": (
        "Bone density scan (DEXA)",
        ["dexa", "dxa", "bone density"],
    ),
}
EVENT_TYPES = (EventType.screening, EventType.test, EventType.appointment)


def matches(title: str, key: str) -> bool:
    definition = SCREENINGS.get(key)
    if definition is None:
        return False
    label, aliases = definition
    lower = title.lower()
    return label.lower() in lower or any(alias in lower for alias in aliases)
