"""Synthetic processor metadata: unavailable is a supported, fail-closed state."""

import dataclasses
import hashlib
import json
import subprocess
import sys

import pytest

from app import extensions
from app.config import Settings
from app.services.inbound_mail.policy import processor_policy, processor_policy_digest

DISCLOSURE = (
    "Forwarded emails go to Example Mail in the EU before they reach DossierMD. Example Mail "
    "keeps its own copy for 7 days. Turning Email in off here does not delete that copy."
)


def policy_settings(**overrides: object) -> Settings:
    values = dict(
        deployment_kind="self_hosted",
        deployment_region="eu",
        inbound_address_domain="in.eu.example.test",
        inbound_local_prefix="",
        inbound_processor_id="example-mail",
        inbound_processing_region="eu",
        inbound_provider_retention_days=7,
        inbound_processor_policy_version="2026-10-19-example-r7-v1",
        inbound_processor_route_id="postmark:123:inbound",
        inbound_processor_privacy_url="https://example.test/privacy#email-in-processor",
        inbound_processor_disclosure=DISCLOSURE,
    )
    return Settings(_env_file=None, **(values | overrides))


@pytest.mark.parametrize("days", [0, 7, 45])
def test_policy_shows_the_configured_disclosure_and_retention(days, monkeypatch):
    monkeypatch.setattr(extensions, "loaded_extensions", lambda: ())
    policy = processor_policy(policy_settings(inbound_provider_retention_days=days))
    assert policy is not None
    assert policy.processing_region == "eu"
    assert policy.retention_days == days
    assert policy.disclosure == DISCLOSURE
    assert len(processor_policy_digest(policy)) == 64


@pytest.mark.parametrize("days", [None, -1])
def test_unattested_retention_is_unavailable(days):
    assert processor_policy(policy_settings(inbound_provider_retention_days=days)) is None


@pytest.mark.parametrize("region", [None, "", "us", "home", "home rack 2", "x" * 64])
def test_the_deployment_region_is_any_operator_label_or_none(region, monkeypatch):
    monkeypatch.setattr(extensions, "loaded_extensions", lambda: ())
    policy = processor_policy(policy_settings(deployment_region=region))
    assert policy is not None
    assert policy.deployment_region == (region or "")
    assert processor_policy(policy_settings(deployment_region="x" * 65)) is None


def test_an_extension_decides_the_disclosure(monkeypatch):
    seen = []

    def decide(settings, processor, via, region, days, disclosure):
        seen.append((processor, via, region, days, disclosure))
        return None if days == 45 else f"Rendered for {days} days."

    fake = extensions.Extension(
        api_version=extensions.EXTENSION_API_VERSION, inbound_disclosure=decide
    )
    monkeypatch.setattr(extensions, "loaded_extensions", lambda: (("fake", fake),))
    policy = processor_policy(policy_settings())
    assert policy is not None and policy.disclosure == "Rendered for 7 days."
    assert seen == [("example-mail", "postmark", "eu", 7, DISCLOSURE)]
    assert processor_policy(policy_settings(inbound_provider_retention_days=45)) is None


@pytest.mark.parametrize(
    "field",
    [
        "inbound_processor_id",
        "inbound_processing_region",
        "inbound_processor_policy_version",
        "inbound_processor_route_id",
        "inbound_processor_privacy_url",
        "inbound_address_domain",
        "inbound_processor_disclosure",
    ],
)
@pytest.mark.parametrize("value", ["", "   "])
def test_missing_metadata_does_not_prevent_boot_but_has_no_policy(field, value):
    assert processor_policy(policy_settings(**{field: value})) is None


@pytest.mark.parametrize(
    "changes",
    [
        {"inbound_processor_privacy_url": "http://example.test/privacy"},
        {"inbound_processor_privacy_url": "https://user:pass@example.test/privacy"},
        {"inbound_processor_privacy_url": "https:///privacy"},
        {"inbound_processor_privacy_url": "https://example.test:bad/privacy"},
        {"inbound_processor_route_id": "postmark:password@host:inbound"},
        {"inbound_address_domain": "user@host"},
        {"inbound_local_prefix": "bad prefix"},
    ],
)
def test_invalid_policy_is_unavailable(changes):
    assert processor_policy(policy_settings(**changes)) is None


@pytest.mark.parametrize(
    "field,limit",
    [
        ("inbound_processor_id", 80),
        ("inbound_processing_region", 64),
        ("inbound_processor_policy_version", 64),
        ("inbound_processor_route_id", 128),
        ("inbound_processor_privacy_url", 2048),
        ("inbound_processor_disclosure", 2000),
    ],
)
def test_policy_bounds_are_off_states(field, limit):
    assert processor_policy(policy_settings(**{field: "x" * (limit + 1)})) is None


@pytest.mark.parametrize("via", ["imap", "cli"])
def test_self_host_requires_complete_operator_claims(via):
    settings = policy_settings(
        inbound_processor_id=f"operator-{via}",
        inbound_processing_region="local",
        inbound_provider_retention_days=0,
        inbound_processor_route_id=f"{via}:synthetic-v1",
        inbound_processor_disclosure="",
    )
    assert processor_policy(settings) is None
    settings.inbound_processor_disclosure = "Operator’s policy — local; no upstream copy."
    policy = processor_policy(settings)
    assert policy is not None
    assert policy.processor == f"operator-{via}"
    assert policy.via == via
    assert policy.disclosure == settings.inbound_processor_disclosure
    assert "Postmark" not in policy.disclosure


def test_digest_covers_every_field_and_is_stable_across_processes():
    policy = processor_policy(policy_settings())
    assert policy is not None
    original = dataclasses.asdict(policy)
    canonical = json.dumps(original, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    expected = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    assert processor_policy_digest(policy) == expected
    for name, value in original.items():
        changed = value + 1 if isinstance(value, int) else value + "!é"
        assert processor_policy_digest(dataclasses.replace(policy, **{name: changed})) != expected
    code = (
        "from app.services.inbound_mail.policy import ProcessorPolicy, processor_policy_digest; "
        f"print(processor_policy_digest(ProcessorPolicy(**{original!r})))"
    )
    result = subprocess.run(  # noqa: S603 -- fixed interpreter and synthetic metadata
        [sys.executable, "-c", code],
        check=True,
        text=True,
        capture_output=True,
    )
    assert result.stdout.strip() == expected


def test_normalization_and_transport_secrets_do_not_change_policy():
    settings = policy_settings()
    baseline = processor_policy(settings)
    settings.inbound_address_domain = " IN.EU.EXAMPLE.TEST "
    settings.inbound_local_prefix = " HEALTH+ "
    normalized = processor_policy(settings)
    assert normalized.domain == "in.eu.example.test" and normalized.local_prefix == "health+"
    assert processor_policy_digest(normalized) != processor_policy_digest(baseline)
    settings.inbound_local_prefix = ""
    settings.inbound_postmark_user = "SECRET-user"
    settings.inbound_postmark_password = "SECRET-password"
    settings.inbound_imap_password = "SECRET-imap"
    assert processor_policy(settings) == baseline
    assert "SECRET" not in json.dumps(dataclasses.asdict(baseline))
    assert "country" not in dataclasses.asdict(baseline)
    assert "locale" not in dataclasses.asdict(baseline)


def test_empty_environment_retention_reads_as_unset(monkeypatch):
    monkeypatch.setenv("DM_INBOUND_PROVIDER_RETENTION_DAYS", "")
    assert Settings(_env_file=None).inbound_provider_retention_days is None


def test_unicode_policy_digest_is_frozen_and_ignores_account_locale():
    from dataclasses import FrozenInstanceError

    settings = policy_settings(
        inbound_processor_id="operator-cli",
        inbound_processing_region="local",
        inbound_provider_retention_days=0,
        inbound_processor_route_id="cli:synthetic-v1",
        inbound_processor_disclosure="Operator’s policy — rétention: 0; no upstream copy.",
    )
    policy = processor_policy(settings)
    assert policy is not None
    canonical = json.dumps(
        dataclasses.asdict(policy), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    assert processor_policy_digest(policy) == hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    assert (
        processor_policy(settings.model_copy(update={"country": "US", "locale": "en-US"})) == policy
    )
    assert (
        processor_policy(settings.model_copy(update={"country": "GB", "locale": "ne-NP"})) == policy
    )
    with pytest.raises(FrozenInstanceError):
        policy.version = "changed"
