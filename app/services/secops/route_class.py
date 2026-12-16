"""Closed classes for a route and for a probe path, so no path is ever stored."""

from __future__ import annotations

from app.services.secops.signals import ProbeClass, RouteClass

ROUTE_CLASS_PREFIXES: tuple[tuple[str, RouteClass], ...] = (
    ("/admin/", RouteClass.admin),
    ("/api/v1/", RouteClass.api_v1),
    ("/auth/", RouteClass.auth),
    ("/invitations/", RouteClass.auth),
    ("/shared/", RouteClass.public_link),
    ("/capabilities/", RouteClass.public_link),
    ("/inbound/confirm-sender", RouteClass.public_link),
    ("/families/", RouteClass.family_read),
    ("/units/", RouteClass.family_read),
)
_READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

_ENCODED_SEPARATORS = (("%5c", "/"), ("\\", "/"), ("%2f", "/"), ("%2e", "."))
# Third-party panels only: this API's own /admin/ paths are not a probe.
_ADMIN_PANELS = frozenset(
    {"adminer", "administrator", "cpanel", "myadmin", "phpmyadmin", "pma", "wp-admin"}
)
_BACKUP_SUFFIXES = (
    ".7z",
    ".backup",
    ".bak",
    ".dump",
    ".old",
    ".rar",
    ".sql",
    ".sql.gz",
    ".tar",
    ".tar.gz",
    ".tgz",
    ".zip",
)
_PHP_SUFFIXES = (".php", ".php5", ".php7", ".phtml")


def classify_route(method: str, template: str) -> RouteClass:
    for prefix, route_class in ROUTE_CLASS_PREFIXES:
        if template.startswith(prefix):
            if route_class is RouteClass.family_read and method.upper() not in _READ_METHODS:
                return RouteClass.family_write
            return route_class
    return RouteClass.other


def classify_probe(path: str) -> ProbeClass | None:
    plain = path.lower()
    for encoded, decoded in _ENCODED_SEPARATORS:
        plain = plain.replace(encoded, decoded)
    segments = [segment for segment in plain.split("/") if segment]
    if ".." in segments:
        return ProbeClass.traversal
    # App-link and ACME clients fetch this directory legitimately.
    if segments[:1] == [".well-known"]:
        segments = segments[1:]
    if any(segment.startswith(".") for segment in segments):
        return ProbeClass.dotfile
    if any(segment in _ADMIN_PANELS for segment in segments):
        return ProbeClass.admin_panel
    # Before php, so wp-config.php.bak reads as the backup it is.
    if segments and segments[-1].endswith(_BACKUP_SUFFIXES):
        return ProbeClass.backup_file
    if any(segment.endswith(_PHP_SUFFIXES) for segment in segments):
        return ProbeClass.php
    return None
