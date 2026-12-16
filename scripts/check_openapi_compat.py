#!/usr/bin/env python3
"""Fail when ``openapi.json`` changes incompatibly for clients that are already released.

``openapi.json`` is the versioned API contract. A web bundle is replaced with the server, but
an installed Android or iOS build, a Home Assistant integration or a personal-access-token
script keeps calling the API it was built against. This check compares the contract on a pull
request's base with the contract on its head and reports every change such a client would
trip over. A reported change fails the check unless ``openapi-compat-allowlist.json`` lists
its exact id with a reason.

    python scripts/check_openapi_compat.py --base origin/main:openapi.json --head openapi.json

``--base`` and ``--head`` each take a file path or a ``<git-ref>:<path>`` (read with
``git show``). Standard library only, so the CI job installs nothing.

Both contracts in the file are checked with the same rules: the root one (the internal API the
apps use) and the public ``/api/v1`` one carried in the ``x-dossiermd-pat-v1`` extension, whose
finding ids start with ``v1:``.

What is reported as breaking
----------------------------
Operations
    ``operation-removed``            a method + path is gone (so is every operation of a removed
                                     path). Paths are matched with their parameter names
                                     blanked, so renaming ``{id}`` to ``{item_id}`` is no change.
Responses (documented 2xx only)
    ``response-status-removed``      a 2xx status is no longer documented.
    ``response-content-type-removed``
    ``response-field-removed``       a property is gone.
    ``response-field-optional``      a property that was always present may now be absent.
    ``response-nullable``            a value that was never null may now be null.
    ``response-type-changed``        the server may now send a type the old contract did not
                                     allow (string -> integer, object -> array, integer -> number).
Requests
    ``request-parameter-required``   a new required parameter, or an optional one made required.
    ``request-body-required``        a body is now required where none, or an optional one, was.
    ``request-content-type-removed``
    ``request-field-required``       a new required body property, or an optional one made
                                     required.
    ``request-field-removed``        a body property is gone AND the schema forbids extras
                                     (``additionalProperties: false``), so the old client's
                                     request is rejected.
    ``request-not-nullable``         null was accepted and no longer is.
    ``request-type-changed``         a type the old contract accepted is no longer accepted.
    ``request-enum-value-removed``   an accepted enum/const value is gone.
    ``request-enum-added``           a free value is now restricted to an enum.
    ``request-constraint-tightened`` ``maxLength``/``maximum``/``exclusiveMaximum``/``maxItems``
                                     lowered or added, ``minLength``/``minimum``/
                                     ``exclusiveMinimum``/``minItems`` raised or added.
    ``request-variant-removed``      a tagged member of a union is no longer accepted.
Public ``/api/v1`` only
    ``v1:scope-required``            an operation now needs a token scope it did not need.
    ``v1:contract-removed``          the extension itself is gone.

What is deliberately not reported
---------------------------------
New operations, new optional request fields and parameters, new response fields, a removed
query/header parameter, a removed body property where extras are allowed, widened request types,
loosened constraints, and anything in titles, descriptions, examples, defaults, non-2xx responses
or ``operationId`` (the generated web types are keyed by path, not by operation id).

Schemas are compared by RESOLVED SHAPE, never by component name: renaming a schema, inlining it
or splitting it into ``-Input``/``-Output`` is no change while the shape is the same.

Stated limitations
------------------
* A response enum or const that GAINS a value, and a response union that gains a tagged member,
  are printed as warnings and never fail. The clients decode such strings leniently today; a
  client that switches exhaustively on one must be checked by hand.
* A changed ``format`` (``date`` -> ``date-time``) is a warning for the same reason: it cannot be
  judged mechanically.
* ``pattern`` changes, security requirement changes on the root contract and semantic changes
  behind an unchanged shape (a field that keeps its type and changes its meaning) are invisible.
* One change to a widely shared schema is reported once per operation and location it reaches,
  because that is what breaks.
* Inside a reference cycle a shape is reported at its first occurrence only.

The allowlist
-------------
``openapi-compat-allowlist.json``::

    {"version": 1, "about": "...",
     "allowed": [{"change": "<exact finding id>", "reason": "<sentence>", "added": "YYYY-MM-DD"}]}

An entry with no reason, a malformed entry or a duplicate fails the check. An entry that matches
no current finding is reported and does NOT fail: the file is a ledger of reviewed breaks, and
once a pull request merges its base moves, so its entries stop matching by design.

Exit status: 0 when every breaking finding is allowlisted, 1 when one is not or the allowlist is
invalid, 2 when an input cannot be read.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import subprocess
import sys
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ALLOWLIST = ROOT / "openapi-compat-allowlist.json"
CHILD_KEY = "x-dossiermd-pat-v1"
CHILD_PREFIX = "v1:"
METHODS = ("get", "put", "post", "delete", "options", "head", "patch", "trace")
JSON_TYPE = "application/json"
UPPER_BOUNDS = ("maxLength", "maximum", "exclusiveMaximum", "maxItems", "maxProperties")
LOWER_BOUNDS = ("minLength", "minimum", "exclusiveMinimum", "minItems", "minProperties")

Schema = dict[str, Any]
# A finding relative to the schema it was found in: (kind, path below it, detail, breaking).
Rel = tuple[str, str, str, bool]


class SpecError(ValueError):
    """An input is not a readable OpenAPI document."""


@dataclass(frozen=True, order=True)
class Finding:
    kind: str
    operation: str = ""
    location: str = ""
    detail: str = ""
    breaking: bool = True
    prefix: str = ""

    @property
    def id(self) -> str:
        parts = (self.kind, self.operation, self.location, self.detail)
        return self.prefix + " ".join(part for part in parts if part)


class _Doc:
    """One OpenAPI document with its ``$ref`` and union lookups cached."""

    def __init__(self, document: Schema) -> None:
        self.document = document
        self._refs: dict[str, Schema] = {}
        # id(node) -> (node, result). The node is kept so its id cannot be reused.
        self._branches: dict[int, tuple[Schema, tuple[bool, tuple[Schema, ...]]]] = {}
        self._tags: dict[int, tuple[Schema, str]] = {}

    def resolve(self, node: Any) -> Schema:
        seen: set[str] = set()
        while isinstance(node, dict) and isinstance(node.get("$ref"), str):
            ref = node["$ref"]
            if ref in seen:
                return {}
            seen.add(ref)
            node = self._lookup(ref)
        # ``true`` and a missing schema accept anything, like ``{}``.
        return node if isinstance(node, dict) else {}

    def _lookup(self, ref: str) -> Schema:
        if ref not in self._refs:
            if not ref.startswith("#/"):
                raise SpecError(f"unsupported $ref {ref!r} (only local references are resolved)")
            target: Any = self.document
            for token in ref[2:].split("/"):
                token = token.replace("~1", "/").replace("~0", "~")
                if not isinstance(target, dict) or token not in target:
                    raise SpecError(f"unresolvable $ref {ref!r}")
                target = target[token]
            if not isinstance(target, dict):
                raise SpecError(f"$ref {ref!r} does not point at an object")
            self._refs[ref] = target
        return self._refs[ref]

    def branches(self, node: Schema) -> tuple[bool, tuple[Schema, ...]]:
        """Split a resolved schema into (may be null, its non-null alternatives)."""
        cached = self._branches.get(id(node))
        if cached is not None:
            return cached[1]
        nullable, found = self._split(node, set())
        unique: list[Schema] = []
        for branch in found:
            if not any(branch is other for other in unique):
                unique.append(branch)
        result = (nullable, tuple(unique))
        self._branches[id(node)] = (node, result)
        return result

    def _split(self, node: Schema, visiting: set[int]) -> tuple[bool, list[Schema]]:
        node = self.resolve(node)
        if id(node) in visiting:
            return False, []
        visiting = visiting | {id(node)}
        nullable = node.get("nullable") is True
        for keyword in ("anyOf", "oneOf"):
            if isinstance(node.get(keyword), list):
                found: list[Schema] = []
                for member in node[keyword]:
                    member_null, member_found = self._split(member, visiting)
                    nullable = nullable or member_null
                    found.extend(member_found)
                return nullable, found
        if isinstance(node.get("allOf"), list):
            members = [self.resolve(member) for member in node["allOf"]]
            siblings = {k: v for k, v in node.items() if k != "allOf"}
            if len(members) == 1 and not ({"properties", "required", "type"} & siblings.keys()):
                member_null, found = self._split(members[0], visiting)
                return nullable or member_null, found
            return nullable, [_merge_all_of([siblings, *members])]
        kind = node.get("type")
        if isinstance(kind, list):
            rest = {k: v for k, v in node.items() if k != "type"}
            return (
                nullable or "null" in kind,
                [{**rest, "type": one} for one in kind if one != "null"],
            )
        if kind == "null":
            return True, []
        return nullable, [node]

    def tag(self, node: Schema) -> str:
        """The const-valued properties that tell one union member from another."""
        cached = self._tags.get(id(node))
        if cached is not None:
            return cached[1]
        parts = []
        properties = _mapping(node.get("properties"))
        for name in sorted(properties):
            values = _enum(self.resolve(properties[name]))
            if values is not None and len(values) == 1:
                parts.append(f"{name}={_plain(next(iter(values)))}")
        result = ",".join(parts)
        self._tags[id(node)] = (node, result)
        return result


def _mapping(value: Any) -> Schema:
    return value if isinstance(value, dict) else {}


def _merge_all_of(members: list[Schema]) -> Schema:
    merged: Schema = {}
    for member in members:
        for key, value in member.items():
            if key == "properties" and isinstance(value, dict):
                merged["properties"] = {**merged.get("properties", {}), **value}
            elif key == "required" and isinstance(value, list):
                merged["required"] = sorted({*merged.get("required", []), *value})
            else:
                merged.setdefault(key, value)
    return merged


def _enum(node: Schema) -> frozenset[str] | None:
    """The allowed values as canonical JSON strings, or None when any value is allowed."""
    if "const" in node:
        return frozenset({json.dumps(node["const"], sort_keys=True)})
    if isinstance(node.get("enum"), list):
        return frozenset(json.dumps(value, sort_keys=True) for value in node["enum"])
    return None


def _plain(encoded: str) -> str:
    value = json.loads(encoded)
    return value if isinstance(value, str) and value else encoded


def _kind(node: Schema) -> str:
    kind = node.get("type")
    if isinstance(kind, str):
        return kind
    if "properties" in node or "additionalProperties" in node:
        return "object"
    if "items" in node or "prefixItems" in node:
        return "array"
    values = _enum(node)
    if values:
        sample = json.loads(sorted(values)[0])
        for python, name in ((bool, "boolean"), (int, "integer"), (float, "number")):
            if isinstance(sample, python):
                return name
        if isinstance(sample, str):
            return "string"
    return "any"


def _kinds(nullable: bool, branches: Iterable[Schema]) -> str:
    names = sorted({_kind(branch) for branch in branches})
    return "|".join(names + (["null"] if nullable else [])) or "nothing"


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _text(value: Any) -> str:
    return "none" if value is None else json.dumps(value)


class _Comparer:
    """Compares schemas of one base document with schemas of one head document."""

    def __init__(self, base: _Doc, head: _Doc) -> None:
        self.base = base
        self.head = head
        self._memo: dict[tuple[bool, int, int], tuple[Rel, ...]] = {}
        self._active: set[tuple[bool, int, int]] = set()

    def compare(self, base_node: Any, head_node: Any, request: bool) -> tuple[Rel, ...]:
        b = self.base.resolve(base_node)
        h = self.head.resolve(head_node)
        key = (request, id(b), id(h))
        if key in self._memo:
            return self._memo[key]
        if key in self._active:
            return ()  # a reference cycle: reported where it was first entered
        self._active.add(key)
        try:
            result = tuple(dict.fromkeys(self._compare(b, h, request)))
        finally:
            self._active.discard(key)
        self._memo[key] = result
        return result

    def _compare(self, b: Schema, h: Schema, request: bool) -> Iterator[Rel]:
        side = "request" if request else "response"
        b_null, b_branches = self.base.branches(b)
        h_null, h_branches = self.head.branches(h)
        b_any = any(_kind(branch) == "any" for branch in b_branches)
        h_any = any(_kind(branch) == "any" for branch in h_branches)
        if request:
            # Everything an old client may SEND must still be accepted.
            if h_any:
                return
            if b_null and not h_null:
                yield ("request-not-nullable", "", "", True)
            sources, targets, source_doc, target_doc = b_branches, h_branches, self.base, self.head
        else:
            # Everything the server may now RETURN must be something the old client expected.
            if b_any:
                return
            if h_null and not b_null:
                yield ("response-nullable", "", "", True)
            sources, targets, source_doc, target_doc = h_branches, b_branches, self.head, self.base
        unmatched = False
        for index, source in enumerate(sources):
            kind = _kind(source)
            candidates = [t for t in targets if _accepts(kind, _kind(t))]
            if not candidates:
                unmatched = True
                continue
            tag = source_doc.tag(source)
            target = self._pick(source, tag, candidates, source_doc, target_doc, request)
            if target is None:
                if request:
                    yield ("request-variant-removed", "", tag, True)
                else:
                    yield ("response-variant-added", "", tag, False)
                continue
            label = ""
            if len(candidates) > 1 or sum(1 for s in sources if _kind(s) == kind) > 1:
                label = f"<{tag or source.get('title') or index}>"
            pair = (source, target) if request else (target, source)
            for found_kind, path, detail, breaking in self._branch(*pair, request):
                yield (found_kind, label + path, detail, breaking)
        if unmatched:
            detail = f"{_kinds(b_null, b_branches)}->{_kinds(h_null, h_branches)}"
            yield (f"{side}-type-changed", "", detail, True)

    def _pick(
        self,
        source: Schema,
        tag: str,
        candidates: list[Schema],
        source_doc: _Doc,
        target_doc: _Doc,
        request: bool,
    ) -> Schema | None:
        if len(candidates) == 1:
            return candidates[0]
        if tag:
            tags = [target_doc.tag(candidate) for candidate in candidates]
            same = [c for c, other in zip(candidates, tags, strict=True) if other == tag]
            if len(same) == 1:
                return same[0]
            if not same and all(tags):
                return None  # a tagged member with no counterpart
        title = source.get("title")
        named = [c for c in candidates if title and c.get("title") == title]
        if len(named) == 1:
            return named[0]

        def cost(candidate: Schema) -> int:
            pair = (source, candidate) if request else (candidate, source)
            return sum(1 for found in self._branch(*pair, request) if found[3])

        return min(candidates, key=cost)

    def _branch(self, b: Schema, h: Schema, request: bool) -> list[Rel]:
        """Compare two non-null alternatives of a compatible type (b from base, h from head)."""
        side = "request" if request else "response"
        out: list[Rel] = []
        b_enum, h_enum = _enum(b), _enum(h)
        if request and h_enum is not None:
            if b_enum is None:
                out.append(("request-enum-added", "", "", True))
            else:
                out.extend(
                    ("request-enum-value-removed", "", _plain(value), True)
                    for value in sorted(b_enum - h_enum)
                )
        if not request and b_enum is not None:
            if h_enum is None:
                out.append(("response-enum-value-added", "", "any value", False))
            else:
                out.extend(
                    ("response-enum-value-added", "", _plain(value), False)
                    for value in sorted(h_enum - b_enum)
                )
        if request:
            for keyword in UPPER_BOUNDS + LOWER_BOUNDS:
                new = _number(h.get(keyword))
                if new is None:
                    continue
                old = _number(b.get(keyword))
                tighter = old is None or (new < old if keyword in UPPER_BOUNDS else new > old)
                if tighter:
                    detail = f"{keyword} {_text(b.get(keyword))}->{_text(h.get(keyword))}"
                    out.append(("request-constraint-tightened", "", detail, True))
        if b.get("format") != h.get("format"):
            detail = f"{b.get('format') or 'none'}->{h.get('format') or 'none'}"
            out.append((f"{side}-format-changed", "", detail, False))

        b_props = _mapping(b.get("properties"))
        h_props = _mapping(h.get("properties"))
        b_required = set(b.get("required") or ())
        h_required = set(h.get("required") or ())
        if request:
            out.extend(
                ("request-field-required", f".{name}", "", True)
                for name in sorted(h_required)
                if name not in b_required and (name in h_props or name in b_props)
            )
            if h.get("additionalProperties") is False:
                out.extend(
                    ("request-field-removed", f".{name}", "", True)
                    for name in sorted(b_props)
                    if name not in h_props
                )
        else:
            for name in sorted(b_props):
                if name not in h_props:
                    out.append(("response-field-removed", f".{name}", "", True))
                elif name in b_required and name not in h_required:
                    out.append(("response-field-optional", f".{name}", "", True))
        for name in sorted(b_props):
            if name in h_props:
                out.extend(self._below(f".{name}", b_props[name], h_props[name], request))
        b_extra, h_extra = b.get("additionalProperties"), h.get("additionalProperties")
        if isinstance(b_extra, dict) and isinstance(h_extra, dict):
            out.extend(self._below("{}", b_extra, h_extra, request))
        if isinstance(b.get("items"), dict) and isinstance(h.get("items"), dict):
            out.extend(self._below("[]", b["items"], h["items"], request))
        return out

    def _below(self, step: str, b: Any, h: Any, request: bool) -> Iterator[Rel]:
        for kind, path, detail, breaking in self.compare(b, h, request):
            yield (kind, step + path, detail, breaking)


def _accepts(source: str, target: str) -> bool:
    # An integer is a valid number, in whichever direction the value travels.
    return source == target or target == "any" or (source == "integer" and target == "number")


def _template(path: str) -> str:
    return re.sub(r"\{[^}]*\}", "{}", path)


def _operations(doc: _Doc) -> dict[tuple[str, str], tuple[str, Schema, Schema]]:
    paths = doc.document.get("paths")
    if not isinstance(paths, dict):
        raise SpecError("the document has no `paths` object")
    found: dict[tuple[str, str], tuple[str, Schema, Schema]] = {}
    for path, raw in paths.items():
        item = doc.resolve(raw)
        for method in METHODS:
            if isinstance(item.get(method), dict):
                found[(method.upper(), _template(path))] = (path, item[method], item)
    return found


def _parameters(doc: _Doc, path: str, item: Schema, operation: Schema) -> dict[str, Schema]:
    order = re.findall(r"\{([^}]*)\}", path)
    found: dict[str, Schema] = {}
    for raw in [*(item.get("parameters") or ()), *(operation.get("parameters") or ())]:
        parameter = doc.resolve(raw)
        where, name = str(parameter.get("in")), str(parameter.get("name"))
        if where == "path" and name in order:
            key = f"path:{order.index(name)}"  # by position: the name is not on the wire
        else:
            key = f"{where}:{name.lower() if where == 'header' else name}"
        found[key] = parameter
    return found


def _media_schema(media: Any) -> Any:
    return _mapping(media).get("schema", {})


def _content(node: Schema) -> Schema:
    return _mapping(node.get("content"))


def compare_documents(base: Schema, head: Schema, prefix: str = "") -> list[Finding]:
    """Every finding between two OpenAPI documents (one contract, no child)."""
    base_doc, head_doc = _Doc(base), _Doc(head)
    comparer = _Comparer(base_doc, head_doc)
    findings: set[Finding] = set()
    head_operations = _operations(head_doc)
    for key, (path, b_op, b_item) in sorted(_operations(base_doc).items()):
        name = f"{key[0]} {path}"

        def add(kind: str, location: str = "", detail: str = "", breaking: bool = True) -> None:
            findings.add(Finding(kind, name, location, detail, breaking, prefix))  # noqa: B023

        def add_all(root: str, found: Iterable[Rel], gap: str = "") -> None:
            for kind, below, detail, breaking in found:
                where = root + (gap + below.lstrip(".") if gap and below else below)
                add(kind, where, detail, breaking)  # noqa: B023

        if key not in head_operations:
            add("operation-removed")
            continue
        head_path, h_op, h_item = head_operations[key]

        b_params = _parameters(base_doc, path, b_item, b_op)
        for where, h_param in sorted(_parameters(head_doc, head_path, h_item, h_op).items()):
            b_param = b_params.get(where)
            shown = f"{where.split(':')[0]}:{(b_param or h_param).get('name')}"
            if h_param.get("required") is True and not (b_param and b_param.get("required")):
                add("request-parameter-required", shown)
            if b_param and "schema" in b_param and "schema" in h_param:
                add_all(shown, comparer.compare(b_param["schema"], h_param["schema"], True))

        b_body = base_doc.resolve(b_op.get("requestBody")) if "requestBody" in b_op else None
        h_body = head_doc.resolve(h_op.get("requestBody")) if "requestBody" in h_op else None
        if h_body and h_body.get("required") is True and not (b_body and b_body.get("required")):
            add("request-body-required")
        if b_body and h_body:
            for media, b_media in sorted(_content(b_body).items()):
                if media not in _content(h_body):
                    add("request-content-type-removed", "", media)
                    continue
                root = "body" if media == JSON_TYPE else f"body({media})"
                h_schema = _media_schema(_content(h_body)[media])
                add_all(root, comparer.compare(_media_schema(b_media), h_schema, True))

        b_responses = _mapping(b_op.get("responses"))
        h_responses = _mapping(h_op.get("responses"))
        for status, raw in sorted(b_responses.items()):
            if not str(status).startswith("2"):
                continue
            if status not in h_responses:
                add("response-status-removed", str(status))
                continue
            h_response = head_doc.resolve(h_responses[status])
            for media, b_media in sorted(_content(base_doc.resolve(raw)).items()):
                if media not in _content(h_response):
                    add("response-content-type-removed", str(status), media)
                    continue
                root = str(status) if media == JSON_TYPE else f"{status}({media})"
                h_schema = _media_schema(_content(h_response)[media])
                add_all(root, comparer.compare(_media_schema(b_media), h_schema, False), " ")
    return sorted(findings, key=lambda finding: finding.id)


def check(base: Schema, head: Schema) -> list[Finding]:
    """Every finding for the root contract and for the public ``/api/v1`` child contract."""
    findings = compare_documents(base, head)
    b_child, h_child = base.get(CHILD_KEY), head.get(CHILD_KEY)
    if isinstance(b_child, dict) and isinstance(b_child.get("schema"), dict):
        if not (isinstance(h_child, dict) and isinstance(h_child.get("schema"), dict)):
            findings.append(Finding("contract-removed", prefix=CHILD_PREFIX))
        else:
            findings += compare_documents(b_child["schema"], h_child["schema"], CHILD_PREFIX)
            b_scopes, h_scopes = b_child.get("scopes") or {}, h_child.get("scopes") or {}
            for operation in sorted(set(b_scopes) & set(h_scopes)):
                findings += [
                    Finding("scope-required", operation, "", scope, True, CHILD_PREFIX)
                    for scope in sorted(set(h_scopes[operation]) - set(b_scopes[operation]))
                ]
    return findings


@dataclass
class Allowlist:
    reasons: dict[str, str] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)


def parse_allowlist(data: Any) -> Allowlist:
    result = Allowlist()
    if not isinstance(data, dict) or data.get("version") != 1:
        result.errors.append('the allowlist must be an object with "version": 1')
        return result
    entries = data.get("allowed")
    if not isinstance(entries, list):
        result.errors.append('the allowlist needs an "allowed" list')
        return result
    for index, entry in enumerate(entries):
        where = f"allowed[{index}]"
        if not isinstance(entry, dict):
            result.errors.append(f"{where}: must be an object")
            continue
        change, reason, added = entry.get("change"), entry.get("reason"), entry.get("added")
        if not isinstance(change, str) or not change.strip():
            result.errors.append(f'{where}: "change" must be the exact finding id')
            continue
        where = f"{where} ({change})"
        if not isinstance(reason, str) or not reason.strip():
            result.errors.append(f'{where}: "reason" is missing or empty')
        if not isinstance(added, str) or not _is_date(added):
            result.errors.append(f'{where}: "added" must be a YYYY-MM-DD date')
        if change in result.reasons:
            result.errors.append(f"{where}: duplicate entry")
        result.reasons[change] = reason.strip() if isinstance(reason, str) else ""
    return result


def _is_date(value: str) -> bool:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return False
    try:
        datetime.date.fromisoformat(value)
    except ValueError:
        return False
    return True


@dataclass
class Report:
    blocking: list[str]
    allowed: list[tuple[str, str]]
    stale: list[str]
    warnings: list[str]
    errors: list[str]

    @property
    def ok(self) -> bool:
        return not self.blocking and not self.errors


def evaluate(findings: Iterable[Finding], allowlist: Allowlist) -> Report:
    breaking = sorted({finding.id for finding in findings if finding.breaking})
    warnings = sorted({finding.id for finding in findings if not finding.breaking})
    return Report(
        blocking=[change for change in breaking if change not in allowlist.reasons],
        allowed=[(c, allowlist.reasons[c]) for c in breaking if c in allowlist.reasons],
        stale=sorted(set(allowlist.reasons) - set(breaking)),
        warnings=warnings,
        errors=list(allowlist.errors),
    )


HOW_TO_PROCEED = (
    "How to proceed: each line above is a change that an already released client (an installed "
    "Android or iOS build, an integration, a personal-access-token script) cannot cope with. "
    "Prefer fixing it: keep the old operation or field, add the new one beside it, make the new "
    "request field optional. If the break is intended and every released client has been "
    'checked, add an entry to openapi-compat-allowlist.json with the exact line as "change", '
    'a "reason" that says why it is safe, and today\'s date as "added", and have it reviewed '
    "with the pull request."
)


def render(report: Report) -> str:
    lines: list[str] = []
    if report.errors:
        lines.append("The allowlist is invalid:")
        lines += [f"  {error}" for error in report.errors]
        lines.append("")
    if report.blocking:
        lines.append(f"{len(report.blocking)} incompatible API change(s) are not allowlisted:")
        lines += report.blocking
        lines += ["", HOW_TO_PROCEED, ""]
    if report.allowed:
        lines.append(f"{len(report.allowed)} incompatible change(s) allowed by the allowlist:")
        lines += [f"  {change}  ({reason})" for change, reason in report.allowed]
        lines.append("")
    if report.stale:
        lines.append(
            f"{len(report.stale)} allowlist entr(ies) match no current change (kept as a "
            "ledger of reviewed breaks; this does not fail the check):"
        )
        lines += [f"  {change}" for change in report.stale]
        lines.append("")
    if report.warnings:
        lines.append(f"{len(report.warnings)} warning(s), never failing (check by hand):")
        lines += [f"  {change}" for change in report.warnings]
        lines.append("")
    lines.append("OpenAPI compatibility: OK." if report.ok else "OpenAPI compatibility: FAILED.")
    return "\n".join(lines)


def render_summary(report: Report) -> str:
    def block(title: str, rows: list[str]) -> list[str]:
        if not rows:
            return []
        return [f"**{title}**", "", "```text", *rows, "```", ""]

    lines = [f"### OpenAPI compatibility: {'passed' if report.ok else 'failed'}", ""]
    lines += block("Allowlist errors", report.errors)
    lines += block("Incompatible changes that are not allowlisted", report.blocking)
    if report.blocking:
        lines += [HOW_TO_PROCEED, ""]
    lines += block("Allowed by the allowlist", [f"{c}  ({r})" for c, r in report.allowed])
    lines += block("Allowlist entries matching no current change (not a failure)", report.stale)
    lines += block("Warnings (never failing)", report.warnings)
    if len(lines) == 2:
        lines += ["No incompatible change for released clients.", ""]
    return "\n".join(lines)


def load_spec(source: str) -> Schema:
    """Read a contract from a file path or from ``<git-ref>:<path>``."""
    if Path(source).is_file():
        text = Path(source).read_text(encoding="utf-8")
    elif ":" in source:
        shown = subprocess.run(  # noqa: S603 — fixed argv, the ref is one argument
            ["git", "show", source],  # noqa: S607 — git from PATH, as CI resolves it
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            cwd=ROOT,
        )
        if shown.returncode != 0:
            raise SpecError(f"could not read {source!r} from git: {shown.stderr.strip()}")
        text = shown.stdout
    else:
        raise SpecError(f"{source!r} is neither a file nor a git ref, a colon and a path")
    try:
        document = json.loads(text)
    except json.JSONDecodeError as exc:
        raise SpecError(f"{source!r} is not JSON: {exc}") from exc
    if not isinstance(document, dict):
        raise SpecError(f"{source!r} is not an OpenAPI document")
    return document


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--base", required=True, help="file path or <git-ref>:<path>")
    parser.add_argument("--head", default="openapi.json", help="file path or <git-ref>:<path>")
    parser.add_argument("--allowlist", default=str(DEFAULT_ALLOWLIST))
    args = parser.parse_args(argv)
    try:
        findings = check(load_spec(args.base), load_spec(args.head))
        allowlist = parse_allowlist(json.loads(Path(args.allowlist).read_text(encoding="utf-8")))
    except (SpecError, OSError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    report = evaluate(findings, allowlist)
    print(render(report))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(render_summary(report) + "\n")
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
