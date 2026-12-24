"""LibreView is read ON THE PHONE ONLY (ADR-0086): no server connection, no form for the password.

A server-side pull of LibreLinkUp's unofficial API means two things we do not want:

* every user's LibreLinkUp login arrives from ONE server IP — an aggregator signature
  (rate-limit / ToS / blast-radius risk), where a phone pulling for itself looks like exactly
  what it is; and
* it means holding a reusable, resettable medical-account password server-side, for a vendor
  account that is not ours to hold.

So the phone apps pull on-device (``android/data/LibreLinkUpClient.kt`` ↔
``ios/Data/LibreLinkUpClient.swift``), sealing the password in the platform keystore and POSTing
only the resulting readings to ``/measurements/batch``. Web cannot do that — the browser cannot
reach ``api.libreview.io`` (CORS) — so web offers no live-sync connect path at all, just the
credential-free CSV history import, and points at the app.

This is a static scan because the regression is a one-liner: any re-added form or endpoint puts
the credentials back on the wire. It fails on the reintroduction itself.

Siblings: ``tests/test_font_self_hosting.py`` (no third-party font fetches),
``tests/test_security_hardening.py`` (attack-surface statics).
"""

from __future__ import annotations

import json
import pathlib

_ROOT = pathlib.Path(__file__).resolve().parents[1]

_ENDPOINT = "integrations/libreview"
_HOST = "libreview.io"

#: Generated from openapi.json, which test_the_server_has_no_libreview_connection covers.
_GENERATED = {"api.gen.ts"}


def _sources(root: str, *suffixes: str) -> list[pathlib.Path]:
    """Every shipped source under ``root``. Stories and unit tests name what they assert is
    absent, so they are left out."""
    files = [
        p
        for p in (_ROOT / root).rglob("*")
        if p.suffix in suffixes
        and p.is_file()
        and p.name not in _GENERATED
        and ".stories." not in p.name
        and ".test." not in p.name
        and "node_modules" not in p.parts
    ]
    assert files, f"found no sources under {root} — the scan path is wrong, not the app clean"
    return files


def _naming(files: list[pathlib.Path], text: str) -> list[str]:
    return sorted(
        str(p.relative_to(_ROOT))
        for p in files
        if text in p.read_text(encoding="utf-8", errors="ignore")
    )


def test_the_server_has_no_libreview_connection():
    paths = json.loads((_ROOT / "openapi.json").read_text())["paths"]
    assert [path for path in paths if path.endswith(_ENDPOINT)] == []
    assert _naming(_sources("app", ".py"), _HOST) == []


def test_no_app_sends_libreview_credentials_to_the_server():
    clients = [
        *_sources("web/src", ".ts", ".tsx"),
        *_sources("android/app/src/main", ".kt"),
        *_sources("ios/DossierMD", ".swift"),
    ]
    assert _naming(clients, _ENDPOINT) == []


def test_web_app_never_renders_a_libreview_password_field():
    assert _naming(_sources("web/src", ".ts", ".tsx"), "LibreView password") == []
