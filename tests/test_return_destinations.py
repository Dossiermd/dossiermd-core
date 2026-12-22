import json
import re
from pathlib import Path

import pytest

from app.services.return_destinations import RETURN_ORIGIN, safe_app_path

VECTORS = json.loads(Path("tests/fixtures/return_destinations_v1.json").read_text())


@pytest.mark.parametrize("row", VECTORS["cases"], ids=lambda row: str(VECTORS["cases"].index(row)))
def test_server_matches_web_vectors(row):
    safe = safe_app_path(row["input"], origin=VECTORS["origin"])
    assert safe == row["web"]
    assert len(safe.encode("utf-8")) <= 2048
    assert safe_app_path(safe, origin=RETURN_ORIGIN) == safe


@pytest.mark.parametrize("raw", [None, 3, {}, [], True, "\ud800"])
def test_non_paths_refused(raw):
    assert safe_app_path(raw, origin=RETURN_ORIGIN) == "/"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            "/register?ref=ABCD-EFGH&plan=family&country=GB&region=eu&email=secret&next=%2Fmeasurements%3Fmetric%3Dglucose%26token%3Dproof#proof",
            "/register?region=eu&plan=family&ref=ABCD-EFGH&country=GB&next=%2Fmeasurements%3Fmetric%3Dglucose",
        ),
        ("/login?next=%2Flogin%3Fnext%3D%2Fpeople", "/login?next=%2F"),
        ("/login?next=/people&next=/calendar", "/login"),
        ("/register?region=mars&plan=business&ref=bad%20value&country=ZZ", "/register"),
        ("/register?country=gb&plan=family&plan=family", "/register"),
    ],
)
def test_region_policy(raw, expected):
    safe = safe_app_path(raw, origin=RETURN_ORIGIN, purpose="region")
    assert safe == expected
    assert safe_app_path(safe, origin=RETURN_ORIGIN, purpose="region") == expected


@pytest.mark.parametrize("kind", ["login", "register"])
@pytest.mark.parametrize("canonical_bytes", [2047, 2048, 2049, 2052])
def test_region_canonical_output_byte_bound(kind, canonical_bytes):
    # Escaping the nested hub separators expands this input by four ASCII bytes.
    prefix = f"/{kind}?next=/hubs/r%253Arec%253A"
    raw = prefix + "1" * (canonical_bytes - len(prefix) - 4)
    assert len(raw.encode("utf-8")) == canonical_bytes - 4
    expected = (
        f"/{kind}?next=%2Fhubs%2Fr%253Arec%253A" + "1" * (canonical_bytes - len(prefix) - 4)
        if canonical_bytes <= 2048
        else "/"
    )
    safe = safe_app_path(raw, origin=RETURN_ORIGIN, purpose="region")
    assert safe == expected
    assert len(safe.encode("utf-8")) <= 2048
    assert safe_app_path(safe, origin=RETURN_ORIGIN, purpose="region") == safe


def test_every_protected_app_route_has_conformance_vectors():
    source = Path("web/src/App.tsx").read_text()
    declarations = re.findall(r'<Route\s+path="([^"]+)"\s+element=\{([\s\S]*?)\}\s*/>', source)
    assert len(declarations) > 70
    inputs = {row["input"] for row in VECTORS["cases"]}
    for pattern, body in declarations:
        if pattern == "*":  # Router catch-all is not a destination.
            continue
        path = "/" + re.sub(r":[A-Za-z]+\??", "member-a", pattern.lstrip("/"))
        if pattern.startswith("/") and "ProtectedRoute" not in body:
            # Public/auth/capability ceremonies cannot acquire generic return authority.
            assert safe_app_path(path, origin=RETURN_ORIGIN) == "/"
            continue
        # OAuth code/state belongs to its ceremony; so does a restored family's one-time claim
        # link, which a sign-in loses anyway (the token rides in the fragment).
        if pattern in {"integrations/callback", "/claim-family"}:
            assert safe_app_path(path, origin=RETURN_ORIGIN) == "/"
            continue
        assert path in inputs, pattern
        expected = "/" if pattern in {"dashboard", "digest"} else path
        assert safe_app_path(path, origin=RETURN_ORIGIN) == expected
        if ":memberId?" in pattern:
            bare = path.removesuffix("/member-a")
            assert bare in inputs
            assert safe_app_path(bare, origin=RETURN_ORIGIN) == bare
    cycle = Path("web/src/pages/CyclePage.tsx").read_text()
    # The legacy Cycle view redirects to the Intimacy page; both stay valid return paths.
    assert 'search.get("view") === "intimacy"' in cycle and "/intimacy" in cycle
    for path in ["/cycle", "/cycle/member-a"]:
        assert (
            safe_app_path(path + "?view=intimacy", origin=RETURN_ORIGIN) == path + "?view=intimacy"
        )
    for path in ["/intimacy", "/intimacy/member-a", "/intimacy?member=member-a"]:
        assert safe_app_path(path, origin=RETURN_ORIGIN) == path
