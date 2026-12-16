"""Literal selected evidence only: no clinical direction or semantic text alignment."""

from __future__ import annotations

import json
from collections import defaultdict
from typing import Any, NoReturn

from app.schemas.record_explanations import (
    ComparisonItem,
    ComparisonReason,
    EvidenceBlock,
    RecordComparison,
    SourceSnapshot,
)

# Operational identifiers and processing metadata are not patient comparison rows.
_OMIT = {
    "id",
    "member_id",
    "created_at",
    "updated_at",
    "document_id",
    "collection_id",
    "exclude_from_processing",
    "excluded_from_processing",
    "content_version",
    "occurred_on",
    "occurred_on_approximate",
    # Precision metadata; exact-day chronology still reads SourceSnapshot.occurred_on.
    # Twins: web lib/recordComparison.ts, Android data/RecordComparison.kt,
    # iOS Data/RecordComparison.swift.
    "date_precision",
    "occurred_year",
    "collected_on",
    "started_on",
    "record_type",
    "code_system",
    "code",
    "kind",
}
_MAX_SAFE_JSON_INTEGER = 9_007_199_254_740_991


def _invalid_json_constant(value: str) -> NoReturn:
    raise ValueError(f"non-JSON numeric constant: {value}")


def _json_value_equal(left: Any, right: Any) -> bool:
    """Typed JSON equality shared with the offline clients."""
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left is right
    if isinstance(left, (int, float)) or isinstance(right, (int, float)):
        return isinstance(left, (int, float)) and isinstance(right, (int, float)) and left == right
    if left is None or right is None:
        return left is None and right is None
    if isinstance(left, str) or isinstance(right, str):
        return isinstance(left, str) and isinstance(right, str) and left == right
    if isinstance(left, (list, tuple)) or isinstance(right, (list, tuple)):
        return (
            isinstance(left, (list, tuple))
            and isinstance(right, (list, tuple))
            and len(left) == len(right)
            and all(_json_value_equal(lv, rv) for lv, rv in zip(left, right, strict=True))
        )
    if isinstance(left, dict) or isinstance(right, dict):
        return (
            isinstance(left, dict)
            and isinstance(right, dict)
            and left.keys() == right.keys()
            and all(_json_value_equal(value, right[key]) for key, value in left.items())
        )
    return False


def _contains_unsupported_numeric_precision(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return abs(value) > _MAX_SAFE_JSON_INTEGER
    if isinstance(value, list):
        return any(_contains_unsupported_numeric_precision(item) for item in value)
    if isinstance(value, dict):
        return any(_contains_unsupported_numeric_precision(item) for item in value.values())
    return False


def _fields(source: SourceSnapshot) -> dict[str, list[EvidenceBlock]]:
    fields: dict[str, list[EvidenceBlock]] = defaultdict(list)
    for block in source.blocks:
        fields[block.field_path or ""].append(block)
    return fields


def _canonical_value(source: SourceSnapshot, path: str) -> Any:
    parts = path.strip("/").split("/")
    value = source.canonical.get(parts[0])
    if len(parts) == 2 and isinstance(value, list) and parts[1].isdigit():
        index = int(parts[1])
        value = value[index] if index < len(value) else None
    return value


def _selected_unsupported_numeric_precision(source: SourceSnapshot) -> bool:
    return any(
        _contains_unsupported_numeric_precision(_canonical_value(source, path))
        for path in _fields(source)
    )


def _value(source: SourceSnapshot, path: str, blocks: list[EvidenceBlock]) -> Any:
    # Only complete, selected fields can be comparable. Reconcile canonical values with
    # their literal evidence; the canonical map cannot silently supply uncited content.
    parts = path.strip("/").split("/")
    value = _canonical_value(source, path)
    text = "".join(b.text for b in blocks)
    prefix = f"{parts[0]}: "
    if not text.startswith(prefix):
        return None
    if isinstance(value, str):
        return value if text == f"{prefix}{value}" else None
    try:
        evidence_value = json.loads(text[len(prefix) :], parse_constant=_invalid_json_constant)
    except (TypeError, ValueError):
        return None
    return value if _json_value_equal(evidence_value, value) else None


def _identity(source: SourceSnapshot) -> tuple[Any, ...] | None:
    fields = _fields(source)

    def value(key: str) -> Any:
        path = f"/{key}"
        return _value(source, path, fields.get(path, []))

    if source.source.kind == "record":
        code, system = value("code"), value("code_system")
        if code or system:
            return (system, code) if code and system else None
        title = value("title")
        return (title,) if isinstance(title, str) and title.strip() else None
    name, kind = value("name"), value("kind")
    if not isinstance(name, str) or not name.strip() or not kind:
        return None
    # Distinct substances or forms must not match solely because names coincide.
    return (kind, name, value("unii_code"), value("form"), value("route"))


def build_comparison(sources: list[SourceSnapshot]) -> RecordComparison:
    """Primary first, earlier second. Never consult evidence outside these snapshots."""
    if len(sources) != 2 or not all(s.blocks for s in sources):
        raise ValueError("comparison requires selected evidence from two sources")
    right, left = sources
    if (right.family_id, right.member_id) != (left.family_id, left.member_id):
        raise ValueError("comparison sources must belong to the same person and family")
    if right.source == left.source:
        raise ValueError("comparison sources must be distinct")
    limitation: ComparisonReason | None = None
    type_field = {"document": "document_type", "lab_panel": "panel_type"}.get(right.source.kind)
    if (
        right.source.kind != left.source.kind
        or right.record_type != left.record_type
        or (
            type_field is not None
            and not _json_value_equal(
                right.canonical.get(type_field), left.canonical.get(type_field)
            )
        )
    ):
        limitation = ComparisonReason.incompatible_sources
    elif (
        not left.occurred_on
        or not right.occurred_on
        or any(s.canonical.get("occurred_on_approximate") for s in sources)
    ):
        limitation = ComparisonReason.chronology_unknown
    elif left.occurred_on == right.occurred_on:
        limitation = ComparisonReason.chronology_equal
    elif left.occurred_on > right.occurred_on:
        limitation = ComparisonReason.chronology_reversed
    elif any(
        s.coverage.completeness != "complete"
        or s.coverage.text_truncated
        or s.coverage.scope == "selected_passages"
        for s in sources
    ):
        limitation = ComparisonReason.partial_coverage
    elif any(_selected_unsupported_numeric_precision(source) for source in sources):
        limitation = ComparisonReason.unsupported_numeric_precision
    elif right.source.kind in {"record", "supplement"} and (
        _identity(right) is None or not _json_value_equal(_identity(right), _identity(left))
    ):
        limitation = ComparisonReason.identity_not_established

    def item(
        label: str,
        lb: list[EvidenceBlock],
        rb: list[EvidenceBlock],
        lv: Any = None,
        rv: Any = None,
        reason: ComparisonReason | None = None,
        *,
        text_only: bool = False,
    ) -> ComparisonItem:
        reason = limitation or reason
        if reason is None and (not lb or not rb or lv is None or rv is None):
            reason = ComparisonReason.not_recorded_in_selection
        return ComparisonItem(
            label=label[:200] or "Recorded field",
            status=(
                "cannot_compare" if reason else "same" if _json_value_equal(lv, rv) else "changed"
            ),
            reason=reason or (ComparisonReason.text_only if text_only else None),
            left_evidence_ids=[b.id for b in lb],
            right_evidence_ids=[b.id for b in rb],
        )

    if limitation:
        return RecordComparison(items=[item("Selected records", left.blocks, right.blocks)])
    if right.source.kind == "document":
        return RecordComparison(
            items=[
                item(
                    "Selected text",
                    left.blocks,
                    right.blocks,
                    "".join(b.text for b in left.blocks),
                    "".join(b.text for b in right.blocks),
                    text_only=True,
                )
            ]
        )
    if right.source.kind == "lab_panel":

        def labs(source: SourceSnapshot) -> dict[str, list[tuple[Any, list[EvidenceBlock]]]]:
            found: dict[str, list[tuple[Any, list[EvidenceBlock]]]] = defaultdict(list)
            for path, blocks in _fields(source).items():
                if path.startswith("/results/"):
                    value = _value(source, path, blocks)
                    name = value.get("analyte") if isinstance(value, dict) else None
                    found[name if isinstance(name, str) and name else "Recorded test"].append(
                        (value, blocks)
                    )
            return found

        ls, rs = labs(left), labs(right)
        items = []
        for name in sorted(ls.keys() | rs.keys()):
            left_matches, right_matches = ls.get(name, []), rs.get(name, [])
            lb, rb = (
                [b for _, bs in left_matches for b in bs],
                [b for _, bs in right_matches for b in bs],
            )
            lv, rv = (
                left_matches[0][0] if left_matches else None,
                right_matches[0][0] if right_matches else None,
            )
            reason = None
            if len(left_matches) > 1 or len(right_matches) > 1:
                reason = ComparisonReason.ambiguous_match
            elif not isinstance(lv, dict) or not isinstance(rv, dict):
                reason = ComparisonReason.not_recorded_in_selection
            elif not _json_value_equal(lv.get("unit"), rv.get("unit")):
                reason = ComparisonReason.incompatible_units
            elif any(v.get("value") is None and v.get("value_text") is None for v in (lv, rv)):
                reason = ComparisonReason.not_recorded_in_selection
            elif not _json_value_equal(lv.get("analyte"), rv.get("analyte")):
                reason = ComparisonReason.identity_not_established
            if isinstance(lv, dict):
                lv = {k: v for k, v in lv.items() if k != "id"}
            if isinstance(rv, dict):
                rv = {k: v for k, v in rv.items() if k != "id"}
            items.append(item(name, lb, rb, lv, rv, reason))
        return RecordComparison(items=items or [item("Selected tests", left.blocks, right.blocks)])

    lf, rf = _fields(left), _fields(right)
    items = []
    for path in sorted(lf.keys() | rf.keys()):
        name = path.strip("/").split("/")[0]
        if name in _OMIT:
            continue
        lb, rb = lf.get(path, []), rf.get(path, [])
        lv, rv = _value(left, path, lb), _value(right, path, rb)
        reason = None
        if name == "dose" and not _json_value_equal(
            left.canonical.get("dose_unit"), right.canonical.get("dose_unit")
        ):
            reason = ComparisonReason.incompatible_units
        if name == "details" and isinstance(lv, dict) and isinstance(rv, dict):
            if any(
                not _json_value_equal(lv.get(k), rv.get(k))
                for k in lv.keys() | rv.keys()
                if k.endswith("unit")
            ):
                reason = ComparisonReason.incompatible_units
        items.append(
            item(
                name.replace("_", " ").capitalize(),
                lb,
                rb,
                lv,
                rv,
                reason,
                text_only=name in {"body", "notes"},
            )
        )
    return RecordComparison(items=items or [item("Selected fields", left.blocks, right.blocks)])
