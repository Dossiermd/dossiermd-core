"""Every outside host the api and the worker connect to, by exact name, in one place.

Two readers: the tripwire (``app/security/exec_guard.py``) records a lookup or a connection for a
host that is not here, and the outbound allowlist (``app/security/egress_guard.py``, under
``DM_EGRESS_ALLOWLIST_MODE``) logs or refuses one. A new outside service is added here in the
same change that starts using it (``tests/test_outbound_hosts.py`` fails on a URL or an address
setting this file does not know). An extension names the hosts its own code reaches in
``Extension.outbound_hosts``.

Hosts a browser is sent to and the server never contacts (the vendors' sign-in pages, links in
mail) do not belong here. Standard library only: the tripwire arms from it at start-up.
"""

from __future__ import annotations

import re
from typing import Any

# LibreLinkUp serves each account from a regional host that Abbott names at sign-in
# (app/services/libreview.py builds `api-<region>.libreview.io`). These are the regions known.
_LIBREVIEW_REGIONS = ("ae", "ap", "au", "ca", "de", "eu", "eu2", "fr", "jp", "la", "us")

FIXED_HOSTS: frozenset[str] = frozenset(
    {
        # Wearable and sensor connectors (app/services/oauth_health.py, libreview.py).
        "api.dexcom.com",
        "sandbox-api.dexcom.com",
        "wbsapi.withings.net",
        "api.ouraring.com",
        "api.fitbit.com",
        "www.strava.com",
        "polarremote.com",
        "www.polaraccesslink.com",
        "api.libreview.io",
        *(f"api-{region}.libreview.io" for region in _LIBREVIEW_REGIONS),
        # Breached-password check (app/services/password_hibp.py; never on hosted).
        "api.pwnedpasswords.com",
        # Threat feeds (app/services/secops/feeds.py).
        "feodotracker.abuse.ch",
        "www.spamhaus.org",
        "check.torproject.org",
        # Catalogue release checks (app/services/catalog_releases.py).
        "ftp.cdc.gov",
        "www.cms.gov",
        "fdc.nal.usda.gov",
    }
)

# Settings whose value is a URL or a DSN the api or the worker connects to.
URL_SETTINGS: tuple[str, ...] = (
    "database_url",
    "redis_url",
    "kms_service_url",
    "vault_addr",
    "recovery_hsm_url",
    "mail_split_url",
    "parser_runner_url",
    "ai_service_url",
    "weather_api_url",
    "off_delta_index_url",
    "off_dump_url",
    "usda_dump_urls",
    "icd10_codes_url",
    "blob_s3_endpoint_url",
    "audit_sink_s3_endpoint_url",
    "regional_backup_endpoint_url",
    "regional_backup_heartbeat_url",
    "security_alert_webhook_url",
    "secops_webhook_url",
    "secops_heartbeat_url",
)
# Settings whose value is a bare host name, or a list of them.
HOST_SETTINGS: tuple[str, ...] = (
    "clamav_host",
    "smtp_host",
    "inbound_imap_host",
    "trusted_proxy_peers",
)
# Settings whose value is a comma-separated list of host names: the operator's own additions.
CSV_HOST_SETTINGS: tuple[str, ...] = ("egress_allowed_hosts",)
# Object storage: (bucket, endpoint URL, region). With no endpoint the client uses AWS's.
BUCKET_SETTINGS: tuple[tuple[str, str, str], ...] = (
    ("blob_s3_bucket", "blob_s3_endpoint_url", "blob_s3_region"),
    ("audit_sink_s3_bucket", "audit_sink_s3_endpoint_url", "audit_sink_s3_region"),
    ("regional_backup_bucket", "regional_backup_endpoint_url", "regional_backup_region"),
)


def _values(value: Any) -> list[str]:
    reveal = getattr(value, "get_secret_value", None)  # webhook addresses are kept as secrets
    if reveal is not None:
        value = reveal()
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple, set, frozenset)):
        return [str(item) for item in value]
    return [] if value is None else [str(value)]


def _authority_hosts(authority: str) -> list[str]:
    hosts = []
    for part in authority.rpartition("@")[2].split(","):
        bracketed = re.match(r"\[([^\]]+)\]", part)
        hosts.append(bracketed.group(1) if bracketed else part.partition(":")[0])
    return hosts


def _clean(hosts: list[str]) -> list[str]:
    return [host for host in dict.fromkeys(hosts) if re.fullmatch(r"[A-Za-z0-9.:_-]+", host)]


def _url_hosts(url: str) -> list[str]:
    """The host of a URL, read as every URL parser reads it: up to the first `/`, `?` or `#`."""
    _scheme, found, rest = url.partition("://")
    return _clean(_authority_hosts(re.split(r"[/?#]", rest, maxsplit=1)[0])) if found else []


def _database_hosts(url: str) -> list[str]:
    """The hosts of a database DSN, read as SQLAlchemy reads it: a password runs to the first
    `@` and may hold `/`, `?` or `#` unencoded; there may be several hosts, or `host=` in the
    query. No piece of a password is ever taken for a name."""
    _scheme, found, rest = url.partition("://")
    if not found:
        return []
    userinfo = re.match(r"[^:/@]*(?::[^@]*)?@", rest)
    rest = rest[userinfo.end() :] if userinfo else rest
    authority = re.split(r"[/?#]", rest, maxsplit=1)[0]
    hosts = _authority_hosts(authority)
    for value in re.findall(r"[?&]host=([^&#]+)", rest[len(authority) :]):
        if "/" not in value:  # a path there is a Unix socket
            hosts += _authority_hosts(value)
    return _clean(hosts)


def _aws_s3_bases(region: str) -> list[str]:
    """AWS's shared S3 endpoints, used for a bucket set with no endpoint of its own."""
    region = region.strip().lower()
    return ["s3.amazonaws.com", *([f"s3.{region}.amazonaws.com"] * bool(region))]


def _bucket_hosts(bucket: str, endpoint: str, region: str) -> set[str]:
    """The names an S3 client uses: the endpoint itself, and the bucket as a subdomain of it."""
    bases = (_url_hosts(endpoint) if endpoint else []) or _aws_s3_bases(region)
    return {name for base in bases for name in (base, f"{bucket}.{base}")}


def _host_key(host: str) -> str:
    """A host as every list here compares it: trimmed, lower case, no trailing dot."""
    return host.strip().lower().rstrip(".")


def shared_storage_hosts(settings: Any) -> frozenset[str]:
    """AWS's shared S3 endpoints this install names only because a bucket has no endpoint.

    A path-style request through one of them reaches ANY bucket, so the outbound allowlist
    (``egress_guard``) leaves them out and allows only the bucket's own name; the clients use
    virtual-hosted names on AWS. The tripwire keeps them: it only records. An endpoint an
    operator wrote out in a setting is never in this set."""
    shared: set[str] = set()
    for bucket_field, endpoint_field, region_field in BUCKET_SETTINGS:
        if getattr(settings, bucket_field, None) and not getattr(settings, endpoint_field, None):
            shared.update(_aws_s3_bases(str(getattr(settings, region_field, None) or "")))
    named: set[str] = set()
    for field in URL_SETTINGS:
        for value in _values(getattr(settings, field, None)):
            named.update(_host_key(host) for host in _url_hosts(value))
    return frozenset({_host_key(host) for host in shared} - named)


def configured_hosts(settings: Any) -> frozenset[str]:
    """The hosts this install's settings name: its database, its mail relay, its storage."""
    hosts: set[str] = set()
    for field in URL_SETTINGS:
        read = _database_hosts if field == "database_url" else _url_hosts
        for value in _values(getattr(settings, field, None)):
            hosts.update(read(value))
    for field in HOST_SETTINGS:
        for value in _values(getattr(settings, field, None)):
            # A proxy peer may be written as a network; that is never looked up.
            hosts.add(value.strip() if "/" not in value else "")
    for field in CSV_HOST_SETTINGS:
        for value in _values(getattr(settings, field, None)):
            hosts.update(item.strip() for item in value.split(","))
    for bucket_field, endpoint_field, region_field in BUCKET_SETTINGS:
        bucket = getattr(settings, bucket_field, None)
        if bucket:
            hosts |= _bucket_hosts(
                str(bucket),
                str(getattr(settings, endpoint_field, None) or ""),
                str(getattr(settings, region_field, None) or ""),
            )
    return frozenset(host.rstrip(".").lower() for host in hosts if host)


def allowed_hosts(settings: Any) -> frozenset[str]:
    """Every host the api and the worker may look up or connect to on this install."""
    from app.extensions import extension_outbound_hosts

    return FIXED_HOSTS | extension_outbound_hosts() | configured_hosts(settings)


def proxy_hosts(proxies: dict[str, str]) -> frozenset[str]:
    """The forward proxies the environment names (`urllib.request.getproxies()`). With one set,
    every outbound call connects to it, and the allowlist's own proxy is found this way too."""
    hosts: set[str] = set()
    for scheme, value in proxies.items():
        # Any variable ending `_proxy` is reported; only these name a proxy to connect to.
        if scheme in ("http", "https", "all", "ftp"):
            hosts.update(_url_hosts(value if "://" in value else f"http://{value}"))
    return frozenset(host.rstrip(".").lower() for host in hosts)
