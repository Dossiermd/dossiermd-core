"""Minimal HL7 FHIR (R4) mapping for interoperability.

This is a pragmatic starting point, not a conformant implementation: it maps our
record types onto common FHIR resources so exported data can be ingested by
other health tools. Harden the mappings (references, profiles) before claiming FHIR
conformance.

A record's actual coding rides the resource's code element (ICD-10-CM, SNOMED CT and
LOINC URIs; any other system a documented local URI — never a guessed standard code). Dates are
typed per resource (Condition/AllergyIntolerance ``onsetDateTime``, Procedure
``performedDateTime``, Immunization ``occurrenceDateTime``, FamilyMemberHistory ``date``, Basic
``created``, Encounter ``period``, DocumentReference ``context.period``, MedicationStatement and
Observation ``effectiveDateTime``); a year is
the four-digit year, never January 1, and an unknown date is absent. A best-guess date carries
the extension ``https://dossiermd.com/fhir/StructureDefinition/record-date-approximate``
(``valueBoolean: true``). The extension is not yet published or profile-validated.
"""

from __future__ import annotations

from typing import Any

from app.services.output_encoding import markup_text

# record_type -> FHIR resourceType
_RESOURCE_BY_TYPE = {
    "condition": "Condition",
    "medication": "MedicationStatement",
    "allergy": "AllergyIntolerance",
    "intolerance": "AllergyIntolerance",
    "procedure": "Procedure",
    "visit": "Encounter",
    "lab_result": "Observation",
    "immunization": "Immunization",
    "family_history": "FamilyMemberHistory",
    "note": "DocumentReference",
}


_CODE_SYSTEMS = {
    "icd10": "http://hl7.org/fhir/sid/icd-10-cm",
    "snomed": "http://snomed.info/sct",
    "loinc": "http://loinc.org",
}
LOCAL_CODE_SYSTEM = "https://dossiermd.com/fhir/CodeSystem/local-record-code"
APPROXIMATE_EXTENSION = "https://dossiermd.com/fhir/StructureDefinition/record-date-approximate"
# Age at onset. Condition/AllergyIntolerance carry it as onsetAge when they have no
# onset date (onset[x] is a choice: never both); otherwise, and on every other resource, the
# typed age rides this extension so neither fact is lost. No day is ever derived from an age.
ONSET_AGE_EXTENSION = "https://dossiermd.com/fhir/StructureDefinition/record-onset-age"
ONSET_AGE_APPROXIMATE_EXTENSION = (
    "https://dossiermd.com/fhir/StructureDefinition/onset-age-approximate"
)
_ONSET_CHOICE = frozenset({"Condition", "AllergyIntolerance"})
# Where each resource keeps its CodeableConcept.
_CODE_ELEMENT = {
    "Encounter": "type",  # a list
    "MedicationStatement": "medicationCodeableConcept",
    "Immunization": "vaccineCode",
    "FamilyMemberHistory": "condition",  # a list of {code}
    "DocumentReference": "type",
}
# The typed date element of each resource (MedicationStatement/Observation default to
# effectiveDateTime). Encounter and DocumentReference use a Period instead: Encounter.period, and
# DocumentReference.context.period, because DocumentReference.date is an instant and a year or a
# civil day is not one.
_DATE_FIELD = {
    "Condition": "onsetDateTime",
    "AllergyIntolerance": "onsetDateTime",
    "Procedure": "performedDateTime",
    "Immunization": "occurrenceDateTime",
    "FamilyMemberHistory": "date",
    "Basic": "created",
}


def _fhir_date(record: dict[str, Any]) -> str | None:
    """The record's date as a FHIR dateTime: ``YYYY-MM-DD``, a four-digit ``YYYY`` for a year,
    or None when unknown. An archive without ``date_precision`` follows ``occurred_on``."""
    if record.get("date_precision") == "year" and isinstance(record.get("occurred_year"), int):
        return f"{record['occurred_year']:04d}"
    if record.get("date_precision") in (None, "day") and record.get("occurred_on"):
        return str(record["occurred_on"])
    return None


def _onset_age(record: dict[str, Any]) -> dict[str, Any] | None:
    """The typed onset as a FHIR Age (UCUM years), or None when unknown."""
    years, precision = record.get("onset_age_years"), record.get("onset_age_precision")
    if type(years) is not int or precision not in ("years", "approximate"):
        return None
    age: dict[str, Any] = {
        "value": years,
        "unit": "years",
        "system": "http://unitsofmeasure.org",
        "code": "a",
    }
    if precision == "approximate":
        age["extension"] = [{"url": ONSET_AGE_APPROXIMATE_EXTENSION, "valueBoolean": True}]
    return age


def _resource(record: dict[str, Any]) -> dict[str, Any]:
    resource_type = _RESOURCE_BY_TYPE.get(record["record_type"], "Basic")
    res: dict[str, Any] = {
        "resourceType": resource_type,
        "id": record["id"],
        "subject": {"reference": f"Patient/{record['member_id']}"},
        "text": {
            "status": "additional",
            "div": f"<div xmlns='http://www.w3.org/1999/xhtml'>{markup_text(record['title'])}</div>",
        },
    }
    code = record.get("code")
    if code:
        system = record.get("code_system")
        display = record.get("code_display") or record.get("display")
        coding: dict[str, Any] = {"system": _CODE_SYSTEMS.get(system or "", LOCAL_CODE_SYSTEM)}
        coding["code"] = code
        if display:
            coding["display"] = display
        concept = {"coding": [coding], "text": record["title"]}
        element = _CODE_ELEMENT.get(resource_type, "code")
        if resource_type == "Encounter":
            res[element] = [concept]
        elif resource_type == "FamilyMemberHistory":
            res[element] = [{"code": concept}]
        else:
            res[element] = concept
    when = _fhir_date(record)
    if when is not None:
        approximate = bool(record.get("occurred_on_approximate"))
        extension = [{"url": APPROXIMATE_EXTENSION, "valueBoolean": True}]
        if resource_type in ("Encounter", "DocumentReference"):
            period: dict[str, Any] = {"start": when}
            if resource_type == "Encounter" and record.get("ended_on"):
                period["end"] = str(record["ended_on"])
            if approximate:
                period["extension"] = extension  # a Period is complex: no `_period`
            if resource_type == "Encounter":
                res["period"] = period
            else:
                res["context"] = {"period": period}
        else:
            element = _DATE_FIELD.get(resource_type, "effectiveDateTime")
            res[element] = when
            if approximate:
                res[f"_{element}"] = {"extension": extension}
    age = _onset_age(record)
    if age is not None:
        if resource_type in _ONSET_CHOICE and "onsetDateTime" not in res:
            res["onsetAge"] = age
        else:
            res.setdefault("extension", []).append({"url": ONSET_AGE_EXTENSION, "valueAge": age})
    if record.get("body"):
        res["note"] = [{"text": record["body"]}]
    return res


def to_bundle(data: dict[str, Any]) -> dict[str, Any]:
    entries: list[dict[str, Any]] = [
        {
            "resource": {
                "resourceType": "Patient",
                "id": m["id"],
                "name": [{"text": m["display_name"]}],
            }
        }
        for m in data["members"]
    ]
    entries += [{"resource": _resource(r)} for r in data["records"]]
    return {"resourceType": "Bundle", "type": "collection", "entry": entries}
