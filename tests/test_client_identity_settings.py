"""Installation policy validation, including safe migration of the deprecated flag."""

import os
import secrets

import pytest

from app.config import Settings
from tests.auth_settings import AUTH_SETTINGS


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for name in list(os.environ):
        if name.startswith("DM_"):
            monkeypatch.delenv(name)


def production_settings(environment, **overrides):
    return Settings(
        _env_file=None,
        **(
            {
                **AUTH_SETTINGS,
                "environment": environment,
                "jwt_secret": secrets.token_urlsafe(48),
                "kms_backend": "service",
                "tno_mode": "enforce",
                "kms_service_url": "http://kms:8002",
                "kms_service_token": secrets.token_urlsafe(48),
                "master_key": "",
                "auto_create_schema": False,
                "web_base_url": "https://app.example.com",
                "email_backend": "smtp",
                "smtp_host": "smtp.internal",
                "webauthn_rp_id": "example.com",
                "webauthn_origins": "https://app.example.com",
            }
            | overrides
        ),
    )


@pytest.mark.parametrize(("legacy", "expected"), [(False, "direct"), (True, "unverified_proxy")])
def test_development_legacy_never_implies_a_verified_proxy(legacy, expected):
    settings = Settings(
        _env_file=None, trust_proxy_headers=legacy, jwt_secret=secrets.token_urlsafe(48)
    )
    assert settings.effective_client_ip_mode == expected
    settings.validate_for_production()


@pytest.mark.parametrize("environment", ["production", "staging"])
@pytest.mark.parametrize("legacy", [False, True])
def test_unselected_profile_cannot_boot_and_offers_ready_made_choices(environment, legacy):
    settings = production_settings(environment, trust_proxy_headers=legacy)
    with pytest.raises(RuntimeError) as error:
        settings.validate_for_production()
    message = str(error.value)
    assert "plain compose/direct" in message
    assert "DM_CLIENT_IP_MODE=direct" in message
    assert "behind the bundled edge" in message
    assert "DM_CLIENT_IP_MODE=caddy" in message
    assert "DM_TRUSTED_PROXY_PEERS=service:edge" in message
    assert "unverified relay" in message
    assert "DM_CLIENT_IP_MODE=unverified_proxy" in message
    # Each offered choice contains actual env-file lines a self-hoster can paste.
    assert "\n    DM_CLIENT_IP_MODE=direct\n" in message
    assert "\n    DM_CLIENT_IP_MODE=caddy\n    DM_TRUSTED_PROXY_PEERS=service:edge\n" in message
    assert "\n    DM_CLIENT_IP_MODE=unverified_proxy" in message
    if legacy:
        assert (
            "DM_TRUST_PROXY_HEADERS=true requires DM_CLIENT_IP_MODE and DM_TRUSTED_PROXY_PEERS; use unverified_proxy for an unverified relay."
            in message
        )
    else:
        assert "DM_CLIENT_IP_MODE must be selected explicitly" in message


@pytest.mark.parametrize("environment", ["production", "staging"])
def test_legacy_true_with_explicit_direct_cannot_silence_upgrade_warning(environment):
    settings = production_settings(environment, client_ip_mode="direct", trust_proxy_headers=True)
    with pytest.raises(RuntimeError, match="DM_TRUST_PROXY_HEADERS=true"):
        settings.validate_for_production()


@pytest.mark.parametrize("environment", ["production", "staging"])
@pytest.mark.parametrize(
    ("mode", "peers", "legacy"),
    [
        ("direct", [], False),
        ("unverified_proxy", [], False),
        ("unverified_proxy", [], True),
        ("caddy", ["service:edge"], True),
        ("app_platform", ["172.18.0.9/32"], True),
        ("caddy", ["172.18.0.9"], False),
        ("app_platform", ["service:edge.internal"], False),
    ],
)
def test_explicit_profiles_boot_with_safe_legacy_migration(environment, mode, peers, legacy):
    settings = production_settings(
        environment, client_ip_mode=mode, trusted_proxy_peers=peers, trust_proxy_headers=legacy
    )
    settings.validate_for_production()
    assert settings.effective_client_ip_mode == mode


@pytest.mark.parametrize("environment", ["development", "staging", "production"])
@pytest.mark.parametrize(
    ("mode", "peers"),
    [
        ("caddy", []),
        ("app_platform", []),
        ("direct", ["172.18.0.9"]),
        ("unverified_proxy", ["service:edge"]),
        (None, ["172.18.0.9"]),
    ],
)
def test_mode_peer_contradictions_are_always_invalid(environment, mode, peers):
    with pytest.raises(ValueError):
        Settings(
            _env_file=None, environment=environment, client_ip_mode=mode, trusted_proxy_peers=peers
        )


@pytest.mark.parametrize("environment", ["development", "staging", "production"])
def test_tailnet_is_reserved_but_never_verified(environment):
    with pytest.raises(
        ValueError, match="Verified tailnet ingress is deferred; select unverified_proxy."
    ):
        Settings(_env_file=None, environment=environment, client_ip_mode="tailnet")


@pytest.mark.parametrize(
    "peers",
    [
        ["*"],
        ["0.0.0.0/0"],
        ["::/0"],
        ["10.0.0.0/8"],
        ["172.16.0.0/12"],
        ["192.168.0.0/16"],
        ["100.64.0.0/10"],
        ["fc00::/7"],
        ["fd7a:115c:a1e0::/48"],
        ["fe80::/10"],
        ["service:*.internal"],
        ["100.64.0.0/11", "100.96.0.0/11"],
        ["10.0.0.0/9", "10.128.0.0/9"],
        ["fc00::/8", "fd00::/8"],
        ["::ffff:10.0.0.0/104"],
        ["0.0.0.0/1", "128.0.0.0/1"],
        ["::/1", "8000::/1"],
        ["172.16.0.0/13", "172.24.0.0/13"],
        ["fd7a:115c:a1e0::/49", "fd7a:115c:a1e0:8000::/49"],
    ],
)
def test_broad_or_wildcard_peer_unions_are_invalid(peers):
    with pytest.raises(ValueError):
        Settings(_env_file=None, client_ip_mode="app_platform", trusted_proxy_peers=peers)


@pytest.mark.parametrize(
    "peer",
    [
        "edge",
        "edge.example.com",
        "service:edge.example.com",
        "service:edge..internal",
        "service:-edge",
        "service:edge-",
        "service:edge_name",
        "service:",
        "service:edge:8000",
        "service:edge/internal",
        "http://edge:8000",
        "172.18.0.9:8000",
        "[fd00::9]:8000",
        "fe80::9%eth0",
        "fe80::9%eth0/128",
        "172.18.0.9/24",
        "2001:db8::1/64",
        "2001:db8:::1",
        "",
        7,
    ],
)
def test_malformed_or_non_internal_peers_are_invalid(peer):
    with pytest.raises(ValueError):
        Settings(_env_file=None, client_ip_mode="caddy", trusted_proxy_peers=[peer])


@pytest.mark.parametrize(
    "peers",
    [
        ["172.18.0.9"],
        ["172.18.0.0/24"],
        ["fd00::9/128"],
        ["fd00:1::/64"],
        ["service:edge"],
        ["service:edge.internal"],
        ["service:api.edge.internal"],
        ["::ffff:172.18.0.9/128"],
        ["172.18.0.9", "fd00::9", "service:edge"],
    ],
)
def test_narrow_explicit_peers_are_valid(peers):
    settings = Settings(_env_file=None, client_ip_mode="caddy", trusted_proxy_peers=peers)
    assert settings.effective_client_ip_mode == "caddy"


def test_comma_separated_environment_and_python_list_are_equivalent(monkeypatch):
    monkeypatch.setenv("DM_CLIENT_IP_MODE", "caddy")
    monkeypatch.setenv(
        "DM_TRUSTED_PROXY_PEERS", "172.18.0.9/32, service:edge.internal, fd00::9/128"
    )
    settings = Settings(_env_file=None)
    assert settings.trusted_proxy_peers == ["172.18.0.9/32", "service:edge.internal", "fd00::9/128"]
    Settings(_env_file=None, trusted_proxy_peers=list(settings.trusted_proxy_peers))


@pytest.mark.parametrize("peers", ["172.18.0.9,", ",172.18.0.9", "172.18.0.9,,fd00::9"])
def test_blank_peer_entries_do_not_silently_disappear(peers):
    with pytest.raises(ValueError):
        Settings(_env_file=None, client_ip_mode="caddy", trusted_proxy_peers=peers)


def test_unknown_mode_is_invalid():
    with pytest.raises(ValueError):
        Settings(_env_file=None, client_ip_mode="automatic")
