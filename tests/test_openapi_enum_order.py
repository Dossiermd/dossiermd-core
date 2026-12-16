"""The OpenAPI contract's enum order must not depend on the interpreter.

Before Python 3.14, ``Literal[...] | None`` goes through ``typing``'s ``Union``
cache. Two ``Literal`` spellings of the same values compare equal whatever their
order, so the first one imported wins and every later field reuses its order.
``SearchHit.regimen_kind`` and ``AdherenceTileConfig.item_kind`` once listed
"supplement" and "medication" in opposite orders, and ``openapi.json`` then
differed between Python 3.13 and 3.14.
"""

from __future__ import annotations

import ast
from collections import defaultdict
from pathlib import Path

from app.schemas import SearchHit
from app.schemas.hubs import AdherenceTileConfig
from tests.source_roots import python_sources

ROOT = Path(__file__).resolve().parents[1]
REGIMEN_KINDS = ["supplement", "medication"]


def _enum(model: type, field: str) -> list[str]:
    prop = model.model_json_schema()["properties"][field]
    (choice,) = [option for option in prop["anyOf"] if "enum" in option]
    return choice["enum"]


def test_regimen_kind_enums_keep_one_explicit_order() -> None:
    assert _enum(SearchHit, "regimen_kind") == REGIMEN_KINDS
    assert _enum(AdherenceTileConfig, "item_kind") == REGIMEN_KINDS


def _literal_spellings() -> dict[frozenset[object], dict[tuple[object, ...], list[str]]]:
    spellings: dict[frozenset[object], dict[tuple[object, ...], list[str]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for path, _ in python_sources(ROOT):
        for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
            if not isinstance(node, ast.Subscript):
                continue
            name = getattr(node.value, "id", None) or getattr(node.value, "attr", None)
            if name != "Literal":
                continue
            items = node.slice.elts if isinstance(node.slice, ast.Tuple) else [node.slice]
            try:
                values = tuple(ast.literal_eval(item) for item in items)
            except ValueError:
                continue
            if len(values) > 1:
                where = f"{path.relative_to(ROOT)}:{node.lineno}"
                spellings[frozenset(values)][values].append(where)
    return spellings


def test_literals_with_the_same_values_share_one_order() -> None:
    conflicts = {
        tuple(sorted(map(repr, values))): {order: places for order, places in orders.items()}
        for values, orders in _literal_spellings().items()
        if len(orders) > 1
    }
    assert conflicts == {}, (
        "Literal types with the same values must list them in the same order, "
        "or the generated OpenAPI enum order depends on import order before Python 3.14: "
        f"{conflicts}"
    )


def test_the_scan_sees_the_regimen_kind_literals() -> None:
    orders = _literal_spellings()[frozenset(REGIMEN_KINDS)]
    assert list(orders) == [tuple(REGIMEN_KINDS)]
    assert len(orders[tuple(REGIMEN_KINDS)]) >= 2
