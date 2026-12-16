import json
from pathlib import Path


def test_committed_contract_reference_and_refusals():
    doc = json.loads(Path("openapi.json").read_text())
    schemas = doc["components"]["schemas"]
    assert "/measurement-reference" in doc["paths"]
    assert set(schemas["MeasurementReferenceOut"]["properties"]) == {
        "registry_version",
        "metrics",
        "urgent_resources",
    }
    for path, method in [
        ("/families/{family_id}/measurements", "post"),
        ("/families/{family_id}/measurements/{measurement_id}", "patch"),
    ]:
        variants = doc["paths"][path][method]["responses"]["422"]["content"]["application/json"][
            "schema"
        ]["anyOf"]
        assert {v["$ref"].rsplit("/", 1)[-1] for v in variants} == {
            "MeasurementRefusalResponse",
            "MeasurementSchemaValidationResponse",
        }
    assert (
        Path("web/src/lib/api.gen.ts").read_bytes() == Path("admin/src/lib/api.gen.ts").read_bytes()
    )
