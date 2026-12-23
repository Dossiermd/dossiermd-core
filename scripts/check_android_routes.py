"""Check that every endpoint the Android app declares exists in the API contract.

The Retrofit interfaces (the patient app's `data/ApiService.kt` and the operator app's
`operator/ConsoleApi.kt`) are written by hand. A route renamed or removed in `openapi.json` would
leave the Android build green and answer the app 404 at run time. Path parameters are named
differently on the two sides (`{fid}` and `{family_id}`), so only their position is compared.

``openapi.json`` is the CORE contract. The operations an extension adds (``EXTENSION_ROUTES``) are
looked up in the full contract, ``<DM_EXTENSION_DIR>/openapi.json``, when that variable names the
extension's tree; without it those routes alone are skipped, by name.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERVICE = ROOT / "android/app/src/main/java/com/dossiermd/data/ApiService.kt"
OPERATOR_SERVICE = ROOT / "android/operator/src/main/java/com/dossiermd/operator/ConsoleApi.kt"
SPEC = ROOT / "openapi.json"
_EXTENSION_DIR = os.environ.get("DM_EXTENSION_DIR", "").strip("/")
FULL_SPEC = ROOT / _EXTENSION_DIR / "openapi.json" if _EXTENSION_DIR else None

# The offline queue sends a saved request to the path it was saved with (`{path}` holds it whole).
NOT_IN_CONTRACT = frozenset({("POST", "/families/{}/{}"), ("PUT", "/families/{}/{}")})

EXTENSION_ROUTES = frozenset(
    {
        ("POST", "/feedback"),
        ("POST", "/help-votes"),
        ("GET", "/support/tickets"),
        ("POST", "/support/tickets"),
        ("GET", "/support/tickets/{}"),
        ("POST", "/support/tickets/{}/messages"),
        ("POST", "/support/tickets/{}/close"),
        ("GET", "/families/{}/billing"),
        ("GET", "/families/{}/billing/referral"),
        ("POST", "/families/{}/billing/referral-code"),
        ("GET", "/families/{}/billing/promo"),
    }
)

_COMMENT = re.compile(r"/\*.*?\*/|^\s*//[^\n]*", re.DOTALL | re.MULTILINE)
_ANNOTATION = re.compile(r"@(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS|HTTP)\b(?:\(([^)]*)\))?")
_PATH = re.compile(r'(?:^|\bvalue\s*=|\bpath\s*=)\s*"([^"]*)"')
_METHOD = re.compile(r'\bmethod\s*=\s*"([A-Z]+)"')


def _normal(path: str) -> str:
    return "/" + re.sub(r"\{[^}]*\}", "{}", path.split("?")[0]).lstrip("/")


def _declared(service_path: Path) -> set[tuple[str, str]]:
    """Every (method, path) in the interface. An annotation this cannot read is an error."""
    routes: set[tuple[str, str]] = set()
    for match in _ANNOTATION.finditer(_COMMENT.sub("", service_path.read_text())):
        arguments = (match[2] or "").strip()
        path = _PATH.search(arguments)
        method = _METHOD.search(arguments) if match[1] == "HTTP" else match
        if path is None or method is None:
            raise SystemExit(f"Cannot read the path of {match[0]!r} in {service_path.name}.")
        routes.add((method[1], _normal(path[1])))
    return routes


def _operations(spec_path: Path) -> set[tuple[str, str]]:
    paths = json.loads(spec_path.read_text())["paths"]
    return {(method.upper(), _normal(path)) for path, item in paths.items() for method in item}


def main(
    service_path: Path = SERVICE, spec_path: Path = SPEC, full_spec: Path | None = FULL_SPEC
) -> int:
    declared = _declared(service_path)
    if not declared:
        print(f"No endpoints found in {service_path.name}.")
        return 1
    known = _operations(spec_path) | NOT_IN_CONTRACT
    known |= EXTENSION_ROUTES if full_spec is None else _operations(full_spec)
    unknown = sorted(declared - known)
    if unknown:
        print("Android endpoints with no operation in the API contract (the app would get a 404):")
        for method, path in unknown:
            print(f"  {method} {path}")
        print(f"\nReconcile {service_path.name} against openapi.json.")
        return 1
    print(f"{service_path.name}: all {len(declared)} endpoints are in the API contract.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main() or main(OPERATOR_SERVICE))
