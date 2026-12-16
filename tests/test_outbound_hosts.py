"""The one list of outside hosts (app/security/outbound_hosts.py) and the code agree.

A new outside service must join the list in the change that starts using it: the tripwire
records a host that is not on it, and the outbound allowlist will refuse one.
"""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from app.config import Settings
from app.security import outbound_hosts
from app.security.outbound_hosts import (
    BUCKET_SETTINGS,
    CSV_HOST_SETTINGS,
    FIXED_HOSTS,
    HOST_SETTINGS,
    URL_SETTINGS,
    allowed_hosts,
    configured_hosts,
)
from tests.source_roots import python_sources

_APP = Path(__file__).resolve().parents[1] / "app"

# Hosts written in the code that the api and the worker never connect to, each with its reason.
NEVER_CONTACTED = {
    # The person's browser goes there to sign in; the server only builds the address.
    "account.withings.com": "OAuth sign-in page",
    "cloud.ouraring.com": "OAuth sign-in page",
    "www.fitbit.com": "OAuth sign-in page",
    "flow.polar.com": "OAuth sign-in page",
    # Links and identifiers in text, exports and help.
    "dossiermd.com": "links and FHIR identifiers",
    "loinc.org": "FHIR code system identifier",
    "snomed.info": "FHIR code system identifier",
    "unitsofmeasure.org": "FHIR code system identifier",
    "hl7.org": "FHIR code system identifier",
    "terminology.hl7.org": "FHIR code system identifier",
    "www.w3.org": "XML namespace",
    "attack.mitre.org": "link in the console",
    "ods.od.nih.gov": "citation",
    "abuse.ch": "licence-terms link for a threat feed",
    "metrics.torproject.org": "licence-terms link for a threat feed",
    "findahelpline.com": "crisis-line link",
    "www.113.nl": "crisis-line link",
    "3114.fr": "crisis-line link",
    "giveusashout.org": "crisis-line link",
    "www.crisistextline.org": "crisis-line link",
    "www.samaritans.org": "crisis-line link",
    "www.telefonseelsorge.de": "crisis-line link",
    "return.invalid": "placeholder base for parsing a relative path",
    "vault.internal": "example in a setting's description",
}
# Names inside the deployment, in defaults and comments; an install's own names come from its
# settings (`configured_hosts`).
_INTERNAL = re.compile(r"127\.0\.0\.1|0\.0\.0\.0|[a-z0-9-]+")
_EXAMPLE = re.compile(r"(^|\.)example(\.(com|org|net))?$|\.test$|\.invalid$")
# Any scheme, and an authority that may be assembled (`https://api-{region}.vendor.com`).
_URL = re.compile(r"[a-z][a-z0-9+]*://([A-Za-z0-9.{}_-]+)", re.I)
# A host written with no scheme, as a whole string: `IMAP4_SSL("imap.vendor.com")`.
_BARE = re.compile(
    r"""["']((?:[a-z0-9{}_-]+\.)+(?:com|net|org|io|ai|ch|de|fr|nl|eu|uk|us|gov|dev|app|cloud|co"""
    r"""))(?::[0-9]+)?["']"""
)
# Whole strings shaped like a host that are something else, each with its reason.
NOT_A_HOST = {
    "gmail.com": "a mail domain, compared when counting referrals",
    "googlemail.com": "a mail domain, compared when counting referrals",
    "s3.amazonaws.com": "the list's own base for object storage, added per configured bucket",
}

# Settings that look like an address and are never connected to, each with its reason.
NOT_CONTACTED_SETTINGS = {
    "auth_user_issuer": "a name inside tokens",
    "auth_admin_issuer": "a name inside tokens",
    "browser_user_origins": "allowlist of browser origins",
    "browser_admin_origins": "allowlist of browser origins",
    "admin_console_origin": "allowlist of browser origins",
    "admin_webauthn_origins": "allowlist of browser origins",
    "webauthn_origins": "allowlist of browser origins",
    "cors_origins": "allowlist of browser origins",
    "ai_record_explanation_allowed_origins": "allowlist checked against ai_service_url",
    "public_base_url": "builds links",
    "web_base_url": "builds links",
    "account_terms_url": "a link shown to the person",
    "account_privacy_url": "a link shown to the person",
    "inbound_processor_privacy_url": "a link shown to the person",
    "inbound_address_domain": "builds mail addresses",
    "clamav_port": "a port",
    "smtp_port": "a port",
    "inbound_imap_port": "a port",
}
_ADDRESS_FIELD = re.compile(
    r"(_url|_urls|_uri|_dsn|_host|_hosts|_hostname|_addr|_address|_server|_origin|_origins"
    r"|_domain|_endpoint|_peers|_webhook|_proxy|_gateway|_target|_base)$"
)


def _looks_like_an_address(name: str, default: object) -> bool:
    values = default if isinstance(default, (list, tuple)) else [default]
    return bool(_ADDRESS_FIELD.search(name)) or any(
        isinstance(value, str) and "://" in value for value in values
    )


def _default_setting_hosts() -> set[str]:
    return set(configured_hosts(Settings.model_construct()))


def _unknown(host: str, known: set[str]) -> bool:
    host = host.rstrip(".").lower()
    if "{" in host:
        # An assembled name: its fixed tail must be the tail of a host on the list.
        tail = host.rpartition("}")[2]
        return bool(tail.strip(".")) and not any(name.endswith(tail) for name in known)
    return not (host in known or _EXAMPLE.search(host) or _INTERNAL.fullmatch(host))


def _hosts_in(text: str) -> list[str]:
    return _URL.findall(text) + _BARE.findall(text)


def test_every_host_written_in_the_code_is_on_the_list_or_named_as_never_contacted():
    from app.extensions import extension_outbound_hosts

    known = (
        FIXED_HOSTS | extension_outbound_hosts() | _default_setting_hosts() | set(NEVER_CONTACTED)
    )
    unknown: dict[str, str] = {}
    for path, module in python_sources(_APP.parent):
        if module.partition(".")[0] != "app" and not extension_outbound_hosts():
            continue  # an extension that is not loaded names its hosts when it is
        for host in _hosts_in(path.read_text()):
            if _unknown(host, known) and host not in NOT_A_HOST:
                unknown[host] = str(path.relative_to(_APP.parent))
    assert unknown == {}, (
        "add each host to app/security/outbound_hosts.py if the server connects to it, "
        "or to NEVER_CONTACTED (or NOT_A_HOST) here with the reason"
    )


@pytest.mark.parametrize(
    "line",
    [
        'BASE = "https://api.newvendor.com/v1"',
        'url = f"https://{region}.vendor-api.com/v1"',
        'STREAM = "wss://stream.newvendor.com"',
        'client = IMAP4_SSL("imap.newvendor.com")',
        "push(host='api.push.newvendor.com')",
        'host = f"api-{region}.newvendor.com"',
        'RELAY = "smtp.newvendor.com:587"',
        'BASE = "HTTPS://api.newvendor.ai/v1"',
    ],
)
def test_the_scan_sees_a_new_host_however_it_is_written(line):
    known = FIXED_HOSTS | set(NEVER_CONTACTED)
    assert [host for host in _hosts_in(line) if _unknown(host, known)]


def test_the_scan_accepts_an_assembled_name_only_when_its_tail_is_listed():
    known = set(FIXED_HOSTS)
    assert not _unknown("api-{region}.libreview.io", known)
    assert _unknown("api-{region}.libreview.evil.io", known)


def test_the_two_lists_do_not_overlap():
    assert FIXED_HOSTS.isdisjoint(NEVER_CONTACTED)
    assert set(URL_SETTINGS + HOST_SETTINGS + CSV_HOST_SETTINGS).isdisjoint(NOT_CONTACTED_SETTINGS)


def test_every_address_setting_is_read_for_the_list_or_named_as_not_contacted():
    listed = (
        set(URL_SETTINGS)
        | set(HOST_SETTINGS)
        | set(CSV_HOST_SETTINGS)
        | {name for row in BUCKET_SETTINGS for name in row}
    )
    fields = set(Settings.model_fields)
    assert listed <= fields, "a listed setting no longer exists"
    assert set(NOT_CONTACTED_SETTINGS) <= fields, "a not-contacted setting no longer exists"
    unknown = {
        name
        for name in fields
        if _looks_like_an_address(name, Settings.model_fields[name].default)
        and name not in listed | set(NOT_CONTACTED_SETTINGS)
    }
    assert unknown == set(), (
        "name each new address setting in app/security/outbound_hosts.py, or in "
        "NOT_CONTACTED_SETTINGS here with the reason"
    )


def test_hosts_are_exact_lower_case_names():
    for host in FIXED_HOSTS:
        assert re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", host), host


def test_hosts_that_no_url_in_the_code_spells_out_are_on_the_list():
    """A library's own endpoint, and names the code assembles."""
    from app.services import libreview, password_hibp

    assert libreview._DEFAULT_HOST in FIXED_HOSTS
    for region in outbound_hosts._LIBREVIEW_REGIONS:
        assert libreview._host_for_region(region) in FIXED_HOSTS
    assert password_hibp._HOST in FIXED_HOSTS


def _settings(**values):
    return SimpleNamespace(**values)


def test_configured_hosts_reads_urls_dsns_lists_and_bare_names():
    hosts = configured_hosts(
        _settings(
            database_url="postgresql+asyncpg://user:secret@DB.internal.:5432/dossiermd",
            redis_url="rediss://:secret@cache.example.com:25061/0",
            kms_service_url="http://kms:8002",
            vault_addr="",
            usda_dump_urls=["https://fdc.nal.usda.gov/a.zip", "https://mirror.example.org/b.zip"],
            smtp_host="smtp.example.com",
            clamav_host="",
            trusted_proxy_peers=["edge", "10.0.0.0/8", "192.0.2.10"],
            secops_webhook_url=None,
        )
    )
    assert hosts == {
        "db.internal",
        "cache.example.com",
        "kms",
        "fdc.nal.usda.gov",
        "mirror.example.org",
        "smtp.example.com",
        "edge",
        "192.0.2.10",
    }
    assert "secret" not in str(hosts)


@pytest.mark.parametrize(
    "url, expected",
    [
        ("postgresql+asyncpg://dm:pa/ss@db.internal:5432/x", {"db.internal"}),
        ("postgresql://dm:p,q/r@db.internal/x", {"db.internal"}),
        ("postgresql://dm:p?host=evil.example.com#x@db.internal/x", {"db.internal"}),
        ("postgresql://dm:p@h1:5432,h2:5433/x", {"h1", "h2"}),
        ("postgresql://dm@/x?host=other.db.example.com&sslmode=require", {"other.db.example.com"}),
        (
            "postgresql://dm@/x?host=h2.internal:5432&host=h3.internal:5432",
            {"h2.internal", "h3.internal"},
        ),
        ("postgresql://dm@/x?host=h2.internal,h3.internal", {"h2.internal", "h3.internal"}),
        ("postgresql://dm@/x?host=/var/run/postgresql", set()),
        ("postgresql+asyncpg://db.internal/x?user=a&password=b@c.example.com", {"db.internal"}),
        ("sqlite+aiosqlite:///:memory:", set()),
        ("not a url", set()),
    ],
)
def test_a_database_dsn_gives_its_hosts_and_never_a_piece_of_its_password(url, expected):
    assert configured_hosts(_settings(database_url=url)) == expected


@pytest.mark.parametrize(
    "url, expected",
    [
        ("redis://redis.internal:6379/0?password=a@b.example.com", {"redis.internal"}),
        ("redis://:pa-ss@cache:6379/0", {"cache"}),
        ("redis://redis.internal:6379/0#@secret", {"redis.internal"}),
        ("https://hooks.example.com/services/T/B/x@y", {"hooks.example.com"}),
        ("https://hooks.example.com/p?token=a@b.example.com", {"hooks.example.com"}),
        ("http://[::1]:8002", {"::1"}),
    ],
)
def test_a_url_gives_its_host_and_nothing_from_its_path_or_query(url, expected):
    assert configured_hosts(_settings(redis_url=url)) == expected


def test_a_secret_setting_is_read_through_its_wrapper():
    from pydantic import SecretStr

    hosts = configured_hosts(_settings(secops_webhook_url=SecretStr("https://hooks.example.com/x")))
    assert hosts == {"hooks.example.com"}


@pytest.mark.parametrize(
    "bucket, endpoint, region, expected",
    [
        ("records", "", "", {"s3.amazonaws.com", "records.s3.amazonaws.com"}),
        (
            "records",
            "",
            "eu-central-1",
            {
                "s3.amazonaws.com",
                "records.s3.amazonaws.com",
                "s3.eu-central-1.amazonaws.com",
                "records.s3.eu-central-1.amazonaws.com",
            },
        ),
        (
            "records",
            "https://fra1.storage.example.net",
            "fra1",
            {"fra1.storage.example.net", "records.fra1.storage.example.net"},
        ),
        (None, "https://fra1.storage.example.net", "fra1", set()),
    ],
)
def test_object_storage_hosts(bucket, endpoint, region, expected):
    hosts = configured_hosts(
        _settings(blob_s3_bucket=bucket, blob_s3_endpoint_url=endpoint, blob_s3_region=region)
    )
    # The endpoint is also a URL setting in its own right.
    assert hosts - ({urlsplit(endpoint).hostname} if endpoint else set()) == expected - (
        {urlsplit(endpoint).hostname} if endpoint else set()
    )


def test_allowed_hosts_is_the_union_the_tripwire_and_the_allowlist_read():
    hosts = allowed_hosts(_settings(smtp_host="smtp.example.com"))
    from app.extensions import extension_outbound_hosts

    assert hosts == FIXED_HOSTS | extension_outbound_hosts() | {"smtp.example.com"}


def test_the_default_settings_name_the_catalogue_and_weather_hosts():
    assert {
        "api.open-meteo.com",
        "static.openfoodfacts.org",
        "openfoodfacts-ds.s3.eu-west-3.amazonaws.com",
        "fdc.nal.usda.gov",
        "www.cms.gov",
    } <= _default_setting_hosts()


def test_importing_the_list_stays_stdlib_only():
    import subprocess
    import sys

    script = (
        "import sys\nfrom app.security import outbound_hosts\n"
        "print([n for n in ('pydantic', 'sqlalchemy', 'app.config') if n in sys.modules])"
    )
    result = subprocess.run(  # noqa: S603 - this interpreter, a literal script
        [sys.executable, "-c", script], cwd=_APP.parent, capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "[]"


def test_proxy_hosts_reads_only_the_variables_that_name_a_proxy():
    hosts = outbound_hosts.proxy_hosts(
        {
            "https": "http://user:secret@Egress.Corp.Example:3128",
            "http": "10.9.9.9:3128",
            "all": "socks5://socks.corp.example:1080",
            "no": "localhost,127.0.0.1",
            "electron_get_use": "1",
        }
    )
    assert hosts == {"egress.corp.example", "10.9.9.9", "socks.corp.example"}
