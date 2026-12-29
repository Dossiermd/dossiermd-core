"""The screening catalogue. An event counts as one only through its own ``screening_key``."""

# ↔ web/src/lib/screening.ts SCREENINGS (keys and labels copied verbatim).
SCREENINGS: dict[str, str] = {
    "cervical_smear": "Cervical screening (smear test)",
    "mammogram": "Breast screening (mammogram)",
    "bowel_screening": "Bowel cancer screening",
    "psa_discussion": "Prostate (PSA) discussion",
    "aaa_screen": "AAA screening (abdominal aortic aneurysm)",
    "dental_check": "Dental check-up",
    "eye_test": "Eye test (sight check)",
    "bp_check": "Blood pressure check",
    "diabetic_eye_screening": "Diabetic eye screening (retinopathy)",
    "diabetic_foot_check": "Diabetic foot check",
    "urine_acr": "Urine ACR (kidney check)",
    "ibd_surveillance_colonoscopy": "IBD surveillance colonoscopy",
    "bone_density_scan": "Bone density scan (DEXA)",
}
