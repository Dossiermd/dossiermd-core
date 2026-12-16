"""Curated travel-health catalog: destination → recommended/required vaccines,
prophylactic medications, and general advice.

Tier-0 *reference data* (like the lab / questionnaire / condition catalogs) — nothing
here is personal, so it's served to any family member without opening the crypto
boundary. It is a **curated, general-guidance** subset (CDC Yellow Book / NHS
fitfortravel style), NOT individualised medical advice; the clients surface a clear
"see a travel clinic 4–6 weeks before you go" disclaimer.

Vaccine `code`s reuse the immunization catalog where one exists (`hepa`, `tdap`,
`mmr`, `ipv`, `influenza`, `menacwy`) so a recorded dose lines up with the
Immunizations page; travel-specific ones (`yellow_fever`, `typhoid`, `rabies`,
`japanese_encephalitis`, `cholera`) carry their own code + display name.

The build is operator-curatable in one place; to add a destination, append a
`Destination` to `DESTINATIONS`.
"""

from __future__ import annotations

from dataclasses import dataclass, field

DISCLAIMER = (
    "General guidance only — vaccine and medication needs depend on your exact itinerary, "
    "activities, health and how long you stay. See a travel clinic or your doctor ideally "
    "4–6 weeks before you travel."
)


@dataclass(frozen=True)
class TravelVaccine:
    code: str
    name: str
    # "required"  — entry may require proof (e.g. yellow fever certificate)
    # "recommended" — advised for most travellers to this destination
    # "routine"   — keep your standard schedule up to date before you go
    requirement: str
    note: str = ""


@dataclass(frozen=True)
class TravelMedication:
    name: str
    # "malaria" | "travellers_diarrhoea" | "altitude"
    category: str
    note: str = ""


@dataclass(frozen=True)
class Destination:
    key: str
    name: str
    region: str
    vaccines: list[TravelVaccine] = field(default_factory=list)
    medications: list[TravelMedication] = field(default_factory=list)
    advice: list[str] = field(default_factory=list)


# Common building blocks ------------------------------------------------------

_ROUTINE = [
    TravelVaccine("mmr", "Measles, mumps & rubella (MMR)", "routine"),
    TravelVaccine("tdap", "Tetanus, diphtheria & pertussis", "routine"),
    TravelVaccine("ipv", "Polio", "routine"),
    TravelVaccine("influenza", "Influenza (seasonal)", "routine"),
]

_FOOD_WATER = [
    "Eat thoroughly cooked food and drink sealed/boiled/treated water.",
    "Wash hands often; carry an alcohol-based sanitiser.",
]
_MOSQUITO = [
    "Use insect repellent (DEET or picaridin), cover up at dawn/dusk, and sleep under a "
    "treated net where mosquito-borne disease is present.",
]

_MALARONE = TravelMedication(
    "Atovaquone–proguanil (Malarone)",
    "malaria",
    "Daily; start 1–2 days before, through 7 days after.",
)
_DOXY = TravelMedication(
    "Doxycycline",
    "malaria",
    "Daily; start 1–2 days before, through 4 weeks after. Photosensitivity.",
)
_STANDBY_DIARRHOEA = TravelMedication(
    "Travellers' diarrhoea standby",
    "travellers_diarrhoea",
    "Oral rehydration salts ± a standby antibiotic prescribed by your clinician.",
)
_ACETAZOLAMIDE = TravelMedication(
    "Acetazolamide (altitude)",
    "altitude",
    "For rapid ascent above ~2,500 m; discuss with your doctor.",
)

_HEPA = TravelVaccine("hepa", "Hepatitis A", "recommended")
_TYPHOID = TravelVaccine(
    "typhoid", "Typhoid", "recommended", "Food/water-borne; worth it for longer or rural stays."
)
_YELLOW = TravelVaccine(
    "yellow_fever", "Yellow fever", "required", "Certificate often required for entry."
)
_RABIES = TravelVaccine(
    "rabies", "Rabies (pre-exposure)", "recommended", "For remote travel or animal contact."
)
_JE = TravelVaccine(
    "japanese_encephalitis",
    "Japanese encephalitis",
    "recommended",
    "Rural/long rural stays in season.",
)
_CHOLERA = TravelVaccine(
    "cholera", "Cholera", "recommended", "For higher-risk relief/rural settings."
)


# Destinations ----------------------------------------------------------------

DESTINATIONS: list[Destination] = [
    Destination(
        "kenya",
        "Kenya",
        "Sub-Saharan Africa",
        vaccines=[_YELLOW, _HEPA, _TYPHOID, _RABIES, *_ROUTINE],
        medications=[_MALARONE, _DOXY, _STANDBY_DIARRHOEA],
        advice=[*_MOSQUITO, *_FOOD_WATER, "Malaria risk in most areas below 2,500 m."],
    ),
    Destination(
        "tanzania",
        "Tanzania (incl. Zanzibar)",
        "Sub-Saharan Africa",
        vaccines=[_YELLOW, _HEPA, _TYPHOID, _RABIES, *_ROUTINE],
        medications=[_MALARONE, _DOXY, _ACETAZOLAMIDE, _STANDBY_DIARRHOEA],
        advice=[
            *_MOSQUITO,
            *_FOOD_WATER,
            "Acetazolamide if climbing Kilimanjaro (rapid altitude gain).",
        ],
    ),
    Destination(
        "south_africa",
        "South Africa",
        "Sub-Saharan Africa",
        vaccines=[_HEPA, _TYPHOID, _RABIES, *_ROUTINE],
        medications=[_MALARONE, _DOXY],
        advice=[
            *_MOSQUITO,
            *_FOOD_WATER,
            "Malaria mainly in the north-east (Kruger, Limpopo) in the wet season.",
        ],
    ),
    Destination(
        "nigeria",
        "Nigeria",
        "Sub-Saharan Africa",
        vaccines=[
            _YELLOW,
            _HEPA,
            _TYPHOID,
            _RABIES,
            _CHOLERA,
            TravelVaccine("menacwy", "Meningococcal ACWY", "recommended"),
            *_ROUTINE,
        ],
        medications=[_MALARONE, _DOXY, _STANDBY_DIARRHOEA],
        advice=[*_MOSQUITO, *_FOOD_WATER, "Year-round malaria risk nationwide."],
    ),
    Destination(
        "india",
        "India",
        "South Asia",
        vaccines=[_HEPA, _TYPHOID, _RABIES, _JE, *_ROUTINE],
        medications=[_MALARONE, _DOXY, _STANDBY_DIARRHOEA],
        advice=[*_FOOD_WATER, *_MOSQUITO, "Malaria & dengue risk varies by region and season."],
    ),
    Destination(
        "thailand",
        "Thailand",
        "Southeast Asia",
        vaccines=[_HEPA, _TYPHOID, _RABIES, _JE, *_ROUTINE],
        medications=[_STANDBY_DIARRHOEA],
        advice=[
            *_FOOD_WATER,
            *_MOSQUITO,
            "Malaria mainly in forested border areas; dengue throughout.",
        ],
    ),
    Destination(
        "vietnam",
        "Vietnam",
        "Southeast Asia",
        vaccines=[_HEPA, _TYPHOID, _RABIES, _JE, *_ROUTINE],
        medications=[_MALARONE, _DOXY, _STANDBY_DIARRHOEA],
        advice=[*_FOOD_WATER, *_MOSQUITO],
    ),
    Destination(
        "indonesia",
        "Indonesia (incl. Bali)",
        "Southeast Asia",
        vaccines=[_HEPA, _TYPHOID, _RABIES, _JE, *_ROUTINE],
        medications=[_MALARONE, _DOXY, _STANDBY_DIARRHOEA],
        advice=[
            *_FOOD_WATER,
            *_MOSQUITO,
            "Malaria risk in eastern provinces (e.g. Papua); low in Bali.",
        ],
    ),
    Destination(
        "cambodia",
        "Cambodia",
        "Southeast Asia",
        vaccines=[_HEPA, _TYPHOID, _RABIES, _JE, *_ROUTINE],
        medications=[_DOXY, _STANDBY_DIARRHOEA],
        advice=[*_FOOD_WATER, *_MOSQUITO],
    ),
    Destination(
        "brazil",
        "Brazil",
        "South America",
        vaccines=[_YELLOW, _HEPA, _TYPHOID, _RABIES, *_ROUTINE],
        medications=[_MALARONE, _DOXY, _STANDBY_DIARRHOEA],
        advice=[
            *_MOSQUITO,
            *_FOOD_WATER,
            "Yellow fever risk in many areas incl. around the Amazon; dengue/Zika present.",
        ],
    ),
    Destination(
        "peru",
        "Peru",
        "South America",
        vaccines=[_YELLOW, _HEPA, _TYPHOID, _RABIES, *_ROUTINE],
        medications=[_MALARONE, _DOXY, _ACETAZOLAMIDE, _STANDBY_DIARRHOEA],
        advice=[
            *_FOOD_WATER,
            *_MOSQUITO,
            "Altitude (Cusco/Machu Picchu ~3,400 m) — ascend gradually; acetazolamide can help.",
        ],
    ),
    Destination(
        "colombia",
        "Colombia",
        "South America",
        vaccines=[_YELLOW, _HEPA, _TYPHOID, _RABIES, *_ROUTINE],
        medications=[_MALARONE, _DOXY, _STANDBY_DIARRHOEA],
        advice=[*_MOSQUITO, *_FOOD_WATER],
    ),
    Destination(
        "mexico",
        "Mexico",
        "Central America & Caribbean",
        vaccines=[_HEPA, _TYPHOID, _RABIES, *_ROUTINE],
        medications=[_STANDBY_DIARRHOEA],
        advice=[
            *_FOOD_WATER,
            *_MOSQUITO,
            "Limited malaria risk in some rural areas; dengue present.",
        ],
    ),
    Destination(
        "egypt",
        "Egypt",
        "North Africa & Middle East",
        vaccines=[_HEPA, _TYPHOID, _RABIES, *_ROUTINE],
        medications=[_STANDBY_DIARRHOEA],
        advice=[*_FOOD_WATER, "Heat & sun precautions."],
    ),
    Destination(
        "morocco",
        "Morocco",
        "North Africa & Middle East",
        vaccines=[_HEPA, _TYPHOID, _RABIES, *_ROUTINE],
        medications=[_STANDBY_DIARRHOEA],
        advice=[*_FOOD_WATER],
    ),
]

_BY_KEY = {d.key: d for d in DESTINATIONS}


def _vaccine_dict(v: TravelVaccine) -> dict:
    return {"code": v.code, "name": v.name, "requirement": v.requirement, "note": v.note}


def _medication_dict(m: TravelMedication) -> dict:
    return {"name": m.name, "category": m.category, "note": m.note}


def _destination_dict(d: Destination) -> dict:
    return {
        "key": d.key,
        "name": d.name,
        "region": d.region,
        "vaccines": [_vaccine_dict(v) for v in d.vaccines],
        "medications": [_medication_dict(m) for m in d.medications],
        "advice": list(d.advice),
    }


def get_destination(key: str) -> Destination | None:
    return _BY_KEY.get(key)


def catalog_payload() -> dict:
    return {
        "disclaimer": DISCLAIMER,
        "destinations": [_destination_dict(d) for d in DESTINATIONS],
    }
