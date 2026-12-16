"""Pure ordered supplement classification shared with web and Android."""

# Ordered (class, keyword) rules for auto-classifying a supplement from its name, so a
# non-micronutrient like "Nattokinase" gets a structured class (enzyme) with no manual
# tagging. First match wins; order matters (protein before amino_acid so collagen/whey
# don't read as amino acids; fatty_acid before botanical so "flaxseed oil" is a fat).
# THIS IS A TWIN — keep byte-for-byte behaviour in sync with classifySupplement() in
# web/src/lib/supplements.ts and Android ui/SupplementsScreen.kt.
_CLASS_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "enzyme",
        (
            "nattokinase",
            "serrapeptase",
            "serratiopeptidase",
            "lumbrokinase",
            "bromelain",
            "papain",
            "lipase",
            "protease",
            "amylase",
            "lactase",
            "digestive enzyme",
            "enzyme",
        ),
    ),
    (
        "probiotic",
        ("probiotic", "lactobacillus", "bifidobacter", "acidophilus", "saccharomyces", "cfu"),
    ),
    (
        "fatty_acid",
        (
            "omega",
            "fish oil",
            "krill",
            "cod liver",
            "epa",
            "dha",
            "flax oil",
            "flaxseed oil",
            "evening primrose",
            "mct",
            "fatty acid",
        ),
    ),
    ("protein", ("whey", "casein", "collagen", "protein")),
    (
        "vitamin",
        (
            "vitamin",
            "multivitamin",
            "folate",
            "folic",
            "biotin",
            "niacin",
            "thiamin",
            "riboflavin",
            "cobalamin",
            "ascorbic",
            "tocopherol",
            "retinol",
        ),
    ),
    (
        "mineral",
        (
            "magnesium",
            "zinc",
            "iron",
            "calcium",
            "potassium",
            "selenium",
            "iodine",
            "copper",
            "manganese",
            "chromium",
            "molybdenum",
            "phosphorus",
            "boron",
        ),
    ),
    (
        "amino_acid",
        (
            "amino",
            "creatine",
            "glutamine",
            "taurine",
            "carnitine",
            "arginine",
            "citrulline",
            "lysine",
            "glycine",
            "tyrosine",
            "tryptophan",
            "theanine",
            "beta-alanine",
            "cysteine",
            "nac ",
            "n-acetyl",
        ),
    ),
    (
        "botanical",
        (
            "extract",
            "root",
            "leaf",
            "bark",
            "herb",
            "botanical",
            "turmeric",
            "curcumin",
            "ashwagandha",
            "ginkgo",
            "garlic",
            "ginseng",
            "echinacea",
            "milk thistle",
            "rhodiola",
            "ginger",
            "green tea",
            "saw palmetto",
            "valerian",
            "elderberry",
            "berberine",
            "maca",
        ),
    ),
)


def classify_supplement(name: str | None) -> str:
    """Best-effort ingredient class from a supplement name (one of SUPPLEMENT_CLASSES).
    Falls back to 'other'. Kept in sync with the client twin (see _CLASS_KEYWORDS)."""
    n = (name or "").lower()
    if not n.strip():
        return "other"
    for cls, keywords in _CLASS_KEYWORDS:
        if any(kw in n for kw in keywords):
            return cls
    # A trailing "-ase" token (an enzyme) not caught by the explicit list above.
    if any(len(tok) > 4 and tok.endswith("ase") for tok in n.replace("-", " ").split()):
        return "enzyme"
    return "other"
