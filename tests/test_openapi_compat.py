"""scripts/check_openapi_compat.py: openapi.json must stay compatible for released clients.

Each rule is pinned in both directions on small hand-written contracts: the breaking change is
reported, and its compatible mirror image is not.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location(
    "check_openapi_compat", ROOT / "scripts/check_openapi_compat.py"
)
assert _spec is not None and _spec.loader is not None
compat = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = compat  # dataclasses resolve annotations through sys.modules
_spec.loader.exec_module(compat)

ALLOWLIST = ROOT / "openapi-compat-allowlist.json"
JSON = "application/json"


def _body(schema: Any, required: bool = True) -> dict:
    return {"required": required, "content": {JSON: {"schema": schema}}}


def _ok(schema: Any, status: str = "200") -> dict:
    return {status: {"description": "ok", "content": {JSON: {"schema": schema}}}}


def _doc(paths: dict, schemas: dict | None = None) -> dict:
    return {"openapi": "3.1.0", "paths": paths, "components": {"schemas": schemas or {}}}


def _response(schema: Any, schemas: dict | None = None) -> dict:
    return _doc({"/things": {"get": {"responses": _ok(schema)}}}, schemas)


def _request(schema: Any, schemas: dict | None = None) -> dict:
    return _doc({"/things": {"post": {"requestBody": _body(schema), "responses": {}}}}, schemas)


def _obj(properties: dict, required: list[str] | None = None, **extra: Any) -> dict:
    return {"type": "object", "properties": properties, "required": required or [], **extra}


def _ids(base: dict, head: dict) -> list[str]:
    return [finding.id for finding in compat.check(base, head) if finding.breaking]


def _warnings(base: dict, head: dict) -> list[str]:
    return [finding.id for finding in compat.check(base, head) if not finding.breaking]


def _both(old: dict, new: dict, expected: list[str]) -> None:
    """`old -> new` reports exactly `expected`; the mirror image `new -> old` reports nothing."""
    assert _ids(old, new) == expected
    assert _ids(new, old) == []


STR = {"type": "string"}
INT = {"type": "integer"}
NUM = {"type": "number"}
NULL = {"type": "null"}


# --- operations ---------------------------------------------------------------------------


def test_a_removed_operation_or_path_is_breaking_and_a_new_one_is_not() -> None:
    one = _doc({"/a": {"get": {"responses": {}}}})
    two = _doc({"/a": {"get": {"responses": {}}, "post": {"responses": {}}}, "/b": {"put": {}}})
    _both(two, one, ["operation-removed POST /a", "operation-removed PUT /b"])


def test_a_renamed_path_parameter_is_the_same_operation() -> None:
    def doc(name: str) -> dict:
        parameter = {"name": name, "in": "path", "required": True, "schema": STR}
        return _doc({f"/a/{{{name}}}/b": {"get": {"parameters": [parameter], "responses": {}}}})

    assert compat.check(doc("id"), doc("item_id")) == []


def test_descriptions_titles_examples_and_operation_ids_are_ignored() -> None:
    old = _doc(
        {
            "/a": {
                "get": {
                    "operationId": "a_get",
                    "summary": "old",
                    "responses": _ok({**STR, "title": "Old", "description": "x", "examples": [1]}),
                }
            }
        }
    )
    new = _doc({"/a": {"get": {"operationId": "renamed", "responses": _ok(STR)}}})
    assert compat.check(old, new) == []
    assert compat.check(new, old) == []


# --- responses ----------------------------------------------------------------------------


def test_a_removed_success_status_is_breaking_and_error_statuses_are_ignored() -> None:
    old = _doc({"/a": {"get": {"responses": {**_ok(STR), **_ok(STR, "404")}}}})
    new = _doc({"/a": {"get": {"responses": {**_ok(STR, "201"), **_ok(INT, "410")}}}})
    assert _ids(old, new) == ["response-status-removed GET /a 200"]
    gained = _doc({"/a": {"get": {"responses": {**_ok(STR), **_ok(STR, "202")}}}})
    assert _ids(old, gained) == []


def test_a_removed_response_content_type_is_breaking() -> None:
    both = {"200": {"content": {JSON: {"schema": STR}, "text/csv": {"schema": STR}}}}
    old = _doc({"/a": {"get": {"responses": both}}})
    new = _doc({"/a": {"get": {"responses": _ok(STR)}}})
    _both(old, new, ["response-content-type-removed GET /a 200 text/csv"])


def test_a_removed_response_field_is_breaking_and_a_new_one_is_not() -> None:
    old = _response(_obj({"units": {"type": "array", "items": _obj({"id": STR, "name": STR})}}))
    new = _response(_obj({"units": {"type": "array", "items": _obj({"id": STR})}}))
    _both(old, new, ["response-field-removed GET /things 200 units[].name"])


def test_a_response_field_becoming_optional_is_breaking() -> None:
    old = _response(_obj({"name": STR}, ["name"]))
    new = _response(_obj({"name": STR}))
    _both(old, new, ["response-field-optional GET /things 200 name"])


def test_a_response_value_becoming_nullable_is_breaking() -> None:
    old = _response(_obj({"name": STR}))
    new = _response(_obj({"name": {"anyOf": [STR, NULL]}}))
    _both(old, new, ["response-nullable GET /things 200 name"])
    # The other spellings of "may be null".
    for spelling in ({"type": ["string", "null"]}, {"type": "string", "nullable": True}):
        assert _ids(old, _response(_obj({"name": spelling}))) == [
            "response-nullable GET /things 200 name"
        ]


@pytest.mark.parametrize(
    ("before", "after", "detail"),
    [
        (STR, INT, "string->integer"),
        (_obj({}), {"type": "array", "items": STR}, "object->array"),
        (INT, NUM, "integer->number"),
        (STR, {"anyOf": [STR, INT]}, "string->integer|string"),
        (STR, {}, "string->any"),
    ],
)
def test_a_response_type_the_old_contract_did_not_allow_is_breaking(before, after, detail) -> None:
    old, new = _response(_obj({"v": before})), _response(_obj({"v": after}))
    assert _ids(old, new) == [f"response-type-changed GET /things 200 v {detail}"]


@pytest.mark.parametrize(
    ("before", "after"),
    [(NUM, INT), ({"anyOf": [STR, INT]}, STR), ({}, STR), ({"anyOf": [STR, NULL]}, STR)],
)
def test_a_narrowed_response_is_compatible(before, after) -> None:
    assert _ids(_response(_obj({"v": before})), _response(_obj({"v": after}))) == []


def test_a_response_enum_gaining_a_value_is_a_warning_that_never_fails() -> None:
    old = _response(_obj({"state": {"type": "string", "enum": ["a", "b"]}}))
    new = _response(_obj({"state": {"type": "string", "enum": ["a", "b", "c"]}}))
    assert _ids(old, new) == []
    assert _warnings(old, new) == ["response-enum-value-added GET /things 200 state c"]
    report = compat.evaluate(compat.check(old, new), compat.Allowlist())
    assert report.ok and report.warnings and not report.blocking
    assert compat.check(new, old) == []  # losing a response value is silent


def test_a_changed_format_is_a_warning() -> None:
    old = _response(_obj({"at": {"type": "string", "format": "date"}}))
    new = _response(_obj({"at": {"type": "string", "format": "date-time"}}))
    assert _ids(old, new) == []
    assert _warnings(old, new) == ["response-format-changed GET /things 200 at date->date-time"]


def test_map_values_are_walked() -> None:
    old = _response({"type": "object", "additionalProperties": _obj({"a": STR, "b": STR})})
    new = _response({"type": "object", "additionalProperties": _obj({"a": STR})})
    _both(old, new, ["response-field-removed GET /things 200 {}.b"])


# --- requests -----------------------------------------------------------------------------


def test_a_new_required_request_field_is_breaking_and_a_new_optional_one_is_not() -> None:
    old = _request(_obj({"name": STR}, ["name"]))
    new = _request(_obj({"name": STR, "password": STR}, ["name", "password"]))
    assert _ids(old, new) == ["request-field-required POST /things body.password"]
    assert _ids(old, _request(_obj({"name": STR, "password": STR}, ["name"]))) == []


def test_an_optional_request_field_becoming_required_is_breaking() -> None:
    old = _request(_obj({"name": STR}))
    new = _request(_obj({"name": STR}, ["name"]))
    _both(old, new, ["request-field-required POST /things body.name"])


def test_a_removed_request_field_is_breaking_only_when_extras_are_forbidden() -> None:
    old = _request(_obj({"a": STR, "b": STR}, additionalProperties=False))
    strict = _request(_obj({"a": STR}, additionalProperties=False))
    lenient = _request(_obj({"a": STR}))
    assert _ids(old, strict) == ["request-field-removed POST /things body.b"]
    assert _ids(old, lenient) == []
    assert _ids(strict, old) == []


def test_new_and_newly_required_parameters_are_breaking() -> None:
    def doc(*parameters: dict) -> dict:
        return _doc({"/a": {"get": {"parameters": list(parameters), "responses": {}}}})

    limit = {"name": "limit", "in": "query", "schema": INT}
    key = {"name": "X-Key", "in": "header", "schema": STR}
    old = doc(limit)
    assert _ids(old, doc({**limit, "required": True})) == [
        "request-parameter-required GET /a query:limit"
    ]
    assert _ids(old, doc(limit, {**key, "required": True})) == [
        "request-parameter-required GET /a header:X-Key"
    ]
    assert _ids(old, doc(limit, key)) == []  # a new optional parameter
    assert _ids(doc(limit, key), doc()) == []  # removed query and header parameters
    assert _ids(doc({**limit, "required": True}), old) == []
    # Header names are case-insensitive on the wire.
    assert (
        _ids(doc({**key, "required": True}), doc({**key, "name": "x-key", "required": True})) == []
    )
    # Path-level parameters count, and an operation-level one overrides them.
    shared = _doc({"/a": {"parameters": [limit], "get": {"responses": {}}}})
    assert _ids(shared, doc({**limit, "schema": STR})) == [
        "request-type-changed GET /a query:limit integer->string"
    ]


def test_a_request_body_becoming_required_is_breaking() -> None:
    def doc(body: dict | None) -> dict:
        operation: dict = {"responses": {}}
        if body is not None:
            operation["requestBody"] = body
        return _doc({"/a": {"post": operation}})

    required, optional = _body(_obj({})), _body(_obj({}), required=False)
    assert _ids(doc(None), doc(required)) == ["request-body-required POST /a"]
    assert _ids(doc(optional), doc(required)) == ["request-body-required POST /a"]
    assert _ids(doc(None), doc(optional)) == []
    assert _ids(doc(required), doc(optional)) == []
    assert _ids(doc(required), doc(None)) == []


def test_a_removed_request_content_type_is_breaking() -> None:
    form = "multipart/form-data"
    two = {"required": True, "content": {JSON: {"schema": STR}, form: {"schema": _obj({"f": STR})}}}
    old = _doc({"/a": {"post": {"requestBody": two, "responses": {}}}})
    new = _doc({"/a": {"post": {"requestBody": _body(STR), "responses": {}}}})
    _both(old, new, [f"request-content-type-removed POST /a {form}"])
    # A non-JSON body names its content type in the location.
    tighter = copy.deepcopy(old)
    tighter["paths"]["/a"]["post"]["requestBody"]["content"][form]["schema"]["required"] = ["f"]
    assert _ids(old, tighter) == [f"request-field-required POST /a body({form}).f"]


@pytest.mark.parametrize(
    ("before", "after", "detail"),
    [
        (INT, STR, "integer->string"),
        (NUM, INT, "number->integer"),
        ({"anyOf": [STR, INT]}, STR, "integer|string->string"),
        ({}, STR, "any->string"),
    ],
)
def test_a_request_type_that_is_no_longer_accepted_is_breaking(before, after, detail) -> None:
    old, new = _request(_obj({"v": before})), _request(_obj({"v": after}))
    assert _ids(old, new) == [f"request-type-changed POST /things body.v {detail}"]


@pytest.mark.parametrize(
    ("before", "after"),
    [(INT, NUM), (STR, {"anyOf": [STR, INT]}), (STR, {}), (STR, {"anyOf": [STR, NULL]})],
)
def test_a_widened_request_is_compatible(before, after) -> None:
    assert _ids(_request(_obj({"v": before})), _request(_obj({"v": after}))) == []


def test_a_request_value_losing_null_is_breaking() -> None:
    old = _request(_obj({"v": {"anyOf": [STR, NULL]}}))
    new = _request(_obj({"v": STR}))
    _both(old, new, ["request-not-nullable POST /things body.v"])


def test_a_request_enum_losing_a_value_is_breaking_and_gaining_one_is_not() -> None:
    old = _request(_obj({"kind": {"type": "string", "enum": ["a", "b"]}}))
    new = _request(_obj({"kind": {"type": "string", "enum": ["a"]}}))
    _both(old, new, ["request-enum-value-removed POST /things body.kind b"])
    free = _request(_obj({"kind": STR}))
    _both(free, old, ["request-enum-added POST /things body.kind"])
    const = _request(_obj({"kind": {"type": "string", "const": "a"}}))
    assert _ids(old, const) == ["request-enum-value-removed POST /things body.kind b"]


@pytest.mark.parametrize(
    ("before", "after", "detail"),
    [
        ({"maxLength": 200}, {"maxLength": 100}, "maxLength 200->100"),
        ({}, {"maxLength": 100}, "maxLength none->100"),
        ({"minLength": 1}, {"minLength": 2}, "minLength 1->2"),
        ({}, {"minLength": 1}, "minLength none->1"),
    ],
)
def test_tightened_string_bounds_are_breaking(before, after, detail) -> None:
    old = _request(_obj({"v": {**STR, **before}}))
    new = _request(_obj({"v": {**STR, **after}}))
    _both(old, new, [f"request-constraint-tightened POST /things body.v {detail}"])


@pytest.mark.parametrize(
    ("before", "after", "detail"),
    [
        ({"maximum": 10000}, {"maximum": 500}, "maximum 10000->500"),
        ({"minimum": 0}, {"minimum": 1}, "minimum 0->1"),
        ({"exclusiveMinimum": 0}, {"exclusiveMinimum": 5}, "exclusiveMinimum 0->5"),
    ],
)
def test_tightened_numeric_bounds_are_breaking(before, after, detail) -> None:
    old = _request(_obj({"v": {**INT, **before}}))
    new = _request(_obj({"v": {**INT, **after}}))
    _both(old, new, [f"request-constraint-tightened POST /things body.v {detail}"])


def test_response_bounds_are_not_compared() -> None:
    old = _response(_obj({"v": {**STR, "maxLength": 200}}))
    new = _response(_obj({"v": {**STR, "maxLength": 100}}))
    assert compat.check(old, new) == []


# --- shape, not names ---------------------------------------------------------------------


def test_a_renamed_or_inlined_component_is_no_change() -> None:
    shape = _obj({"id": STR, "tags": {"type": "array", "items": STR}}, ["id"])
    named = _response({"$ref": "#/components/schemas/Thing"}, {"Thing": shape})
    renamed = _response({"$ref": "#/components/schemas/ThingOut"}, {"ThingOut": shape})
    inlined = _response(shape)
    for old, new in ((named, renamed), (named, inlined), (inlined, renamed)):
        assert compat.check(old, new) == []


def test_all_of_is_merged() -> None:
    parts = {"Base": _obj({"id": STR}, ["id"]), "Extra": _obj({"name": STR})}
    merged = _response(
        {"allOf": [{"$ref": "#/components/schemas/Base"}, {"$ref": "#/components/schemas/Extra"}]},
        parts,
    )
    flat = _response(_obj({"id": STR, "name": STR}, ["id"]))
    assert compat.check(merged, flat) == []
    assert _ids(merged, _response(_obj({"id": STR}, ["id"]))) == [
        "response-field-removed GET /things 200 name"
    ]
    wrapped = _response({"allOf": [{"$ref": "#/components/schemas/Base"}]}, parts)
    assert compat.check(wrapped, _response(_obj({"id": STR}, ["id"]))) == []


def test_reference_cycles_terminate_and_are_still_compared() -> None:
    def tree(extra: dict) -> dict:
        node = _obj(
            {
                "name": STR,
                "children": {"type": "array", "items": {"$ref": "#/components/schemas/Node"}},
                "parent": {"anyOf": [{"$ref": "#/components/schemas/Node"}, NULL]},
                **extra,
            }
        )
        return _response({"$ref": "#/components/schemas/Node"}, {"Node": node})

    assert compat.check(tree({}), tree({})) == []
    # Reported where the cycle is first entered (and once through the nullable wrapper).
    assert _ids(tree({"gone": STR}), tree({})) == [
        "response-field-removed GET /things 200 gone",
        "response-field-removed GET /things 200 parent.gone",
    ]
    loop = _response({"$ref": "#/components/schemas/A"}, {"A": {"$ref": "#/components/schemas/A"}})
    assert compat.check(loop, loop) == []


def test_an_unresolvable_reference_is_an_input_error() -> None:
    broken = _response({"$ref": "#/components/schemas/Missing"})
    with pytest.raises(compat.SpecError, match="unresolvable"):
        compat.check(broken, broken)


def test_tagged_union_members_are_paired_by_their_tag() -> None:
    def union(lab: dict, note: dict) -> dict:
        return {
            "oneOf": [
                _obj({"kind": {"const": "lab"}, **lab}, ["kind"], title="Lab"),
                _obj({"kind": {"const": "note"}, **note}, ["kind"], title="Note"),
            ],
            "discriminator": {"propertyName": "kind"},
        }

    old = _response(union({"value": NUM}, {"text": STR}))
    new = _response(union({}, {"text": STR}))
    assert _ids(old, new) == ["response-field-removed GET /things 200 <kind=lab>.value"]
    # Reordering the members changes nothing.
    swapped = copy.deepcopy(old)
    swapped["paths"]["/things"]["get"]["responses"]["200"]["content"][JSON]["schema"][
        "oneOf"
    ].reverse()
    assert compat.check(old, swapped) == []


def test_a_new_response_variant_warns_and_a_removed_request_variant_breaks() -> None:
    def variants(*kinds: str) -> dict:
        return {"oneOf": [_obj({"kind": {"const": kind}}, ["kind"]) for kind in kinds]}

    old, new = _response(variants("a", "b")), _response(variants("a", "b", "c"))
    assert _ids(old, new) == []
    assert _warnings(old, new) == ["response-variant-added GET /things 200 kind=c"]
    old, new = _request(variants("a", "b", "c")), _request(variants("a", "b"))
    _both(old, new, ["request-variant-removed POST /things body kind=c"])


# --- the public /api/v1 child contract ----------------------------------------------------


def _with_child(child: dict | None, scopes: dict | None = None) -> dict:
    doc = _doc({"/internal": {"get": {"responses": _ok(STR)}}})
    if child is not None:
        doc["x-dossiermd-pat-v1"] = {
            "base_path": "/api/v1",
            "schema": child,
            "scopes": scopes or {},
        }
    return doc


def test_the_pat_child_contract_is_checked_with_a_v1_prefix() -> None:
    # The child's refs are local to the child, and the same names mean other shapes in the root.
    old = _with_child(
        _response({"$ref": "#/components/schemas/T"}, {"T": _obj({"a": STR, "b": STR})})
    )
    new = _with_child(_response({"$ref": "#/components/schemas/T"}, {"T": _obj({"a": STR})}))
    assert _ids(old, new) == ["v1:response-field-removed GET /things 200 b"]
    assert _ids(new, old) == []
    gone = _with_child(_doc({}))
    assert _ids(old, gone) == ["v1:operation-removed GET /things"]


def test_a_missing_child_contract() -> None:
    child = _response(STR)
    assert _ids(_with_child(child), _with_child(None)) == ["v1:contract-removed"]
    assert _ids(_with_child(None), _with_child(child)) == []  # an older base without it


def test_a_new_required_token_scope_on_the_public_api_is_breaking() -> None:
    child = _response(STR)
    old = _with_child(child, {"GET /things": ["records:read"]})
    new = _with_child(child, {"GET /things": ["records:read", "labs:read"], "POST /new": ["x"]})
    _both(old, new, ["v1:scope-required GET /things labs:read"])


# --- the allowlist ------------------------------------------------------------------------

BREAK = "response-field-removed GET /things 200 name"


def _entry(change: str = BREAK, reason: str = "No released client reads it.", **extra: Any) -> dict:
    return {"change": change, "reason": reason, "added": "2026-12-05", **extra}


def _findings() -> list:
    return compat.check(_response(_obj({"name": STR})), _response(_obj({})))


def test_an_allowlisted_finding_passes_and_an_unlisted_one_fails() -> None:
    assert [finding.id for finding in _findings()] == [BREAK]
    listed = compat.parse_allowlist({"version": 1, "allowed": [_entry()]})
    report = compat.evaluate(_findings(), listed)
    assert report.ok and report.allowed == [(BREAK, "No released client reads it.")]
    report = compat.evaluate(_findings(), compat.parse_allowlist({"version": 1, "allowed": []}))
    assert not report.ok and report.blocking == [BREAK]


@pytest.mark.parametrize(
    ("entry", "error"),
    [
        (_entry(reason=""), '"reason" is missing or empty'),
        (_entry(reason="   "), '"reason" is missing or empty'),
        ({"change": BREAK, "added": "2026-12-05"}, '"reason" is missing or empty'),
        ({"change": BREAK, "reason": "ok."}, '"added" must be a YYYY-MM-DD date'),
        ({**_entry(), "added": "2026-13-40"}, '"added" must be a YYYY-MM-DD date'),
        ({"reason": "ok.", "added": "2026-12-05"}, '"change" must be the exact finding id'),
        ("not an object", "must be an object"),
    ],
)
def test_a_malformed_allowlist_entry_fails_the_check(entry, error) -> None:
    allowlist = compat.parse_allowlist({"version": 1, "allowed": [entry]})
    assert len(allowlist.errors) == 1 and error in allowlist.errors[0]
    # Even when the entry would otherwise cover the finding.
    assert not compat.evaluate(_findings(), allowlist).ok


def test_a_duplicate_allowlist_entry_fails_the_check() -> None:
    allowlist = compat.parse_allowlist({"version": 1, "allowed": [_entry(), _entry()]})
    assert len(allowlist.errors) == 1 and "duplicate entry" in allowlist.errors[0]
    assert not compat.evaluate(_findings(), allowlist).ok


@pytest.mark.parametrize(
    "data", [[], {"allowed": []}, {"version": 2, "allowed": []}, {"version": 1}]
)
def test_an_allowlist_of_the_wrong_shape_fails_the_check(data) -> None:
    assert compat.parse_allowlist(data).errors


def test_a_stale_allowlist_entry_is_reported_and_tolerated() -> None:
    allowlist = compat.parse_allowlist({"version": 1, "allowed": [_entry(), _entry("gone GET /x")]})
    report = compat.evaluate(_findings(), allowlist)
    assert report.ok and report.stale == ["gone GET /x"]
    assert "gone GET /x" in compat.render(report)
    # Once the break is gone (the base moved after the merge), its entry is stale too.
    assert compat.evaluate([], allowlist).stale == ["gone GET /x", BREAK]


# --- the command line ---------------------------------------------------------------------


def _write(path: Path, data: Any) -> str:
    path.write_text(json.dumps(data))
    return str(path)


def test_cli_exit_codes_output_and_step_summary(tmp_path, monkeypatch, capsys) -> None:
    base = _write(tmp_path / "base.json", _response(_obj({"name": STR})))
    head = _write(tmp_path / "head.json", _response(_obj({})))
    empty = _write(tmp_path / "empty.json", {"version": 1, "allowed": []})
    listed = _write(tmp_path / "listed.json", {"version": 1, "allowed": [_entry()]})
    unreasoned = _write(tmp_path / "bad.json", {"version": 1, "allowed": [_entry(reason="")]})
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))

    def run(*args: str) -> tuple[int, str]:
        code = compat.main(list(args))
        return code, capsys.readouterr().out

    code, out = run("--base", base, "--head", head, "--allowlist", empty)
    assert code == 1
    assert BREAK in out.splitlines()  # the id alone on its own line, ready to paste
    assert "How to proceed" in out and "openapi-compat-allowlist.json" in out
    assert BREAK in summary.read_text() and "failed" in summary.read_text()

    summary.write_text("")
    code, out = run("--base", base, "--head", head, "--allowlist", listed)
    assert code == 0 and "No released client reads it." in out
    assert "passed" in summary.read_text()

    assert run("--base", base, "--head", head, "--allowlist", unreasoned)[0] == 1
    assert run("--base", head, "--head", base, "--allowlist", empty) == (
        0,
        "OpenAPI compatibility: OK.\n",
    )

    monkeypatch.delenv("GITHUB_STEP_SUMMARY")
    assert run("--base", str(tmp_path / "missing.json"), "--head", head)[0] == 2
    assert run("--base", base, "--head", head, "--allowlist", str(tmp_path / "none.json"))[0] == 2
    assert run("--base", _write(tmp_path / "list.json", []), "--head", head)[0] == 2
    assert run("--base", "no-such-ref-0000:openapi.json", "--head", head)[0] == 2


# --- the committed files ------------------------------------------------------------------


def test_the_committed_contract_compared_with_itself_has_no_findings() -> None:
    contract = json.loads((ROOT / "openapi.json").read_text())
    # A second parse, so nothing passes merely because both sides are the same objects.
    assert compat.check(contract, json.loads((ROOT / "openapi.json").read_text())) == []
    # The public child contract is really there to be checked.
    assert contract["x-dossiermd-pat-v1"]["schema"]["paths"]
    # And the walk reaches it: dropping one of its operations is seen.
    head = copy.deepcopy(contract)
    path, item = next(iter(sorted(head["x-dossiermd-pat-v1"]["schema"]["paths"].items())))
    method = next(m for m in compat.METHODS if m in item)
    del item[method]
    assert _ids(contract, head) == [f"v1:operation-removed {method.upper()} {path}"]


def test_the_committed_allowlist_is_well_formed() -> None:
    data = json.loads(ALLOWLIST.read_text())
    assert data["version"] == 1 and data["about"].strip()
    assert set(data) == {"version", "about", "allowed"}
    assert compat.parse_allowlist(data).errors == []
    for entry in data["allowed"]:
        assert set(entry) == {"change", "reason", "added"}
    assert ALLOWLIST == compat.DEFAULT_ALLOWLIST
