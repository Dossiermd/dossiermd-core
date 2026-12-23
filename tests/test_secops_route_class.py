"""Closed route and probe classes: no clinical value can reach a stored row."""

from types import SimpleNamespace

import pytest

from app.services.secops.route_class import ROUTE_CLASS_PREFIXES, classify_probe, classify_route
from app.services.secops.signals import ProbeClass, RouteClass
from scripts.generate_route_policy import reviewed_policies


def _allowed_classes(method, policy):
    """What the reviewed policy says a route is, independent of the classifier's prefixes."""
    if policy.realm == "operator-session":
        return {RouteClass.admin}
    if policy.realm == "PAT":
        return {RouteClass.api_v1}
    # link.probe is emitted only for public_link, so anything else here is a blind route.
    if policy.realm == "capability":
        return {RouteClass.public_link, RouteClass.auth}
    if policy.family_source == "path":
        read = method in ("GET", "HEAD", "OPTIONS")
        return {RouteClass.family_read if read else RouteClass.family_write}
    return set(RouteClass)


def test_every_registered_operation_has_a_class():
    assert reviewed_policies()
    for key, policy in reviewed_policies().items():
        allowed = _allowed_classes(key.method, policy)
        assert classify_route(key.method, key.path) in allowed, key


@pytest.mark.parametrize(
    ("realm", "family_source", "template"),
    [
        ("capability", "none", "/connect-links/{token}"),
        ("operator-session", "none", "/operators"),
        ("PAT", "PAT-binding", "/api/v2/measurements"),
        ("patient-session", "path", "/households/{family_id}/records"),
    ],
)
def test_the_policy_gate_refuses_a_route_the_table_does_not_know(realm, family_source, template):
    policy = SimpleNamespace(realm=realm, family_source=family_source)
    assert classify_route("GET", template) not in _allowed_classes("GET", policy)


@pytest.mark.parametrize(
    ("method", "template", "expected"),
    [
        ("GET", "/auth/login", RouteClass.auth),
        ("POST", "/invitations/lookup", RouteClass.auth),
        ("GET", "/shared/report/{token}", RouteClass.public_link),
        ("POST", "/capabilities/open", RouteClass.public_link),
        ("POST", "/inbound/confirm-sender", RouteClass.public_link),
        ("GET", "/families/{family_id}/records", RouteClass.family_read),
        ("HEAD", "/families/{family_id}/records", RouteClass.family_read),
        ("OPTIONS", "/units/{family_id}/usage", RouteClass.family_read),
        ("POST", "/families/{family_id}/records", RouteClass.family_write),
        ("DELETE", "/units/{family_id}/usage", RouteClass.family_write),
        ("GET", "/api/v1/measurements", RouteClass.api_v1),
        ("GET", "/admin/stats", RouteClass.admin),
        ("POST", "/admin/auth/login", RouteClass.admin),
        ("GET", "<unmatched>", RouteClass.other),
        ("GET", "/me", RouteClass.other),
    ],
)
def test_examples(method, template, expected):
    assert classify_route(method, template) is expected


def test_prefixes_are_in_the_reviewed_order():
    assert [prefix for prefix, _ in ROUTE_CLASS_PREFIXES] == [
        "/admin/",
        "/api/v1/",
        "/auth/",
        "/invitations/",
        "/shared/",
        "/capabilities/",
        "/inbound/confirm-sender",
        "/families/",
        "/units/",
    ]


def test_no_clinical_value():
    assert {member.value for member in RouteClass} == {
        "auth",
        "public_link",
        "family_read",
        "family_write",
        "api_v1",
        "admin",
        "other",
    }


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/.env", ProbeClass.dotfile),
        ("/.git/config", ProbeClass.dotfile),
        ("/app/.env", ProbeClass.dotfile),
        ("/wp-login.php", ProbeClass.php),
        ("/xmlrpc.PHP", ProbeClass.php),
        ("/phpmyadmin/", ProbeClass.admin_panel),
        ("/phpmyadmin/index.php", ProbeClass.admin_panel),
        ("/wp-admin/setup-config.php", ProbeClass.admin_panel),
        ("/../../etc/passwd", ProbeClass.traversal),
        ("/static/..%2f..%2fetc/passwd", ProbeClass.traversal),
        ("/%2e%2e/%2e%2e/etc/passwd", ProbeClass.traversal),
        ("/..\\..\\windows\\win.ini", ProbeClass.traversal),
        ("/backup.sql", ProbeClass.backup_file),
        ("/db.sql.gz", ProbeClass.backup_file),
        ("/wp-config.php.bak", ProbeClass.backup_file),
        ("/site-backup.tar.gz", ProbeClass.backup_file),
        ("/families/x", None),
        ("/", None),
        ("", None),
        ("/admin/nope", None),
        ("/a..b/c", None),
        ("/report.pdf", None),
    ],
)
def test_probe_classifier(path, expected):
    assert classify_probe(path) is expected


@pytest.mark.parametrize(
    "path",
    [
        "/.well-known/security.txt",
        "/.well-known/assetlinks.json",
        "/.well-known/apple-app-site-association",
        "/.well-known/acme-challenge/abc",
    ],
)
def test_well_known_is_not_a_dotfile_probe(path):
    assert classify_probe(path) is None


def test_a_dotfile_under_well_known_is_still_a_probe():
    assert classify_probe("/.well-known/.env") is ProbeClass.dotfile


def test_traversal_wins_over_every_other_class():
    assert classify_probe("/../.env") is ProbeClass.traversal
    assert classify_probe("/.well-known/../.env") is ProbeClass.traversal
