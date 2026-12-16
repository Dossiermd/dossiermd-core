"""Generate Kotlin (Gson-style) data classes from the OpenAPI contract.

Reads ``openapi.json`` (the versioned contract — regenerate it first with
``scripts/export_openapi.py``) and emits ``android/generated/ApiModels.generated.kt``.

That output is a **reference** (it lives OUTSIDE the Android source set, so it is not
compiled): after a backend schema change, regenerate it and diff against the hand-written
``app/src/main/java/com/dossiermd/data/ApiModels.kt`` to catch drift, then update
the hand-written DTOs to match. (The hand-written ones are kept because they're tuned for
the client — e.g. editor types with optional ids — so we reconcile by diff rather than
compile the generated file directly.) See CLAUDE.md → "Cross-platform contract".

    python scripts/export_openapi.py            # refresh openapi.json (in the api container)
    python scripts/gen_android_models.py        # refresh the Kotlin reference
"""

from __future__ import annotations

import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
SPEC = ROOT / "openapi.json"
OUT = ROOT / "android" / "generated" / "ApiModels.generated.kt"


def ref_name(ref: str) -> str:
    return ref.rsplit("/", 1)[-1]


def kt_type(schema: dict) -> tuple[str, bool]:
    """(kotlin type, nullable)."""
    if "$ref" in schema:
        return ref_name(schema["$ref"]), False
    for combiner in ("anyOf", "oneOf"):
        if combiner in schema:
            members = schema[combiner]
            nonnull = [m for m in members if m.get("type") != "null"]
            nullable = any(m.get("type") == "null" for m in members)
            if len(nonnull) == 1:
                t, _ = kt_type(nonnull[0])
                return t, nullable
            return "Any", True
    if "allOf" in schema and schema["allOf"]:
        return kt_type(schema["allOf"][0])
    t = schema.get("type")
    if t == "string":
        return "String", False
    if t == "integer":
        return "Long" if schema.get("format") == "int64" else "Int", False
    if t == "number":
        return "Double", False
    if t == "boolean":
        return "Boolean", False
    if t == "array":
        item, _ = kt_type(schema.get("items", {}))
        return f"List<{item}>", False
    if t == "object" or "additionalProperties" in schema:
        return "Map<String, Any?>", False
    return "Any", False


def main() -> None:
    spec = json.loads(SPEC.read_text())
    schemas = spec.get("components", {}).get("schemas", {})
    lines: list[str] = [
        "// AUTO-GENERATED from openapi.json by scripts/gen_android_models.py — DO NOT EDIT.",
        "// Reference only (not in the source set): diff against data/ApiModels.kt to catch",
        "// drift after a backend change, then reconcile the hand-written DTOs.",
        "",
    ]
    for name in sorted(schemas):
        s = schemas[name]
        if s.get("enum") and s.get("type") == "string" and "properties" not in s:
            vals = " | ".join(str(v) for v in s["enum"])
            lines.append(f"typealias {name} = String // enum: {vals}")
            lines.append("")
            continue
        props = s.get("properties")
        if not props:
            continue
        required = set(s.get("required", []))
        lines.append(f"data class {name}(")
        for pname, pschema in props.items():
            kt, nullable = kt_type(pschema)
            optional = pname not in required or nullable
            typ = f"{kt}?" if optional else kt
            default = " = null" if optional else ""
            lines.append(f"    val {pname}: {typ}{default},")
        lines.append(")")
        lines.append("")

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("\n".join(lines))
    n = sum(1 for line in lines if line.startswith("data class"))
    print(f"wrote {OUT} — {n} data classes")


if __name__ == "__main__":
    main()
