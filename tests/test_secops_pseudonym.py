"""Keyed pseudonyms and MACs: context, normalisation and key rotation."""

import hashlib
import hmac

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from pydantic import SecretStr

from app.config import get_settings
from app.schemas import normalize_email
from app.services.ratelimit import ClientIdentity, network_bucket
from app.services.secops import pseudonym
from app.services.secops.constants import HKDF_SALT
from app.services.secops.pseudonym import (
    key_id,
    mac,
    network_keys,
    network_label,
    subject_hash,
    target_hash,
    token_hash,
    tombstone,
    verify_mac,
)


@pytest.fixture
def other_secret(monkeypatch):
    def rotate():
        monkeypatch.setattr(get_settings(), "jwt_secret", SecretStr("a-rotated-signing-secret"))

    return rotate


def test_ipv4_network_is_slash_32_coarse_slash_24():
    first = network_keys("1.2.3.4")
    second = network_keys("1.2.3.5")
    assert first[0] != second[0]
    assert first[1] == second[1]
    assert network_keys("1.2.4.4")[1] != first[1]


def test_ipv6_network_is_slash_64_coarse_slash_48():
    first = network_keys("2001:db8:1:2::1")
    assert first[0] == network_keys("2001:db8:1:2::2")[0]
    third = network_keys("2001:db8:1:3::1")
    assert third[0] != first[0]
    assert third[1] == first[1]
    assert network_keys("2001:db8:2:2::1")[1] != first[1]


def test_mapped_ipv4_hashes_as_ipv4():
    assert network_keys("::ffff:1.2.3.4") == network_keys("1.2.3.4")
    mapped = network_keys("::ffff:1.2.3.4")
    other = network_keys("::ffff:9.9.9.9")
    assert mapped[0] != other[0]
    assert mapped[1] != other[1]


def test_unverified_is_none():
    assert network_keys(None) == (None, None)
    assert network_keys("") == (None, None)
    assert network_keys("not-an-ip") == (None, None)


def test_network_and_coarse_are_32_byte_and_distinct():
    network, coarse = network_keys("1.2.3.4")
    assert len(network) == len(coarse) == 32
    assert network != coarse


def test_context_is_separate_from_the_rate_limit_key():
    """Outputs always differ, because the messages do, so only the keys can show a shared key."""
    rate_limit_key = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b"dossiermd/client-identity/v1",
        info=b"dossiermd/network-bucket/v1",
    ).derive(get_settings().jwt_secret.get_secret_value().encode())
    expected = hmac.new(rate_limit_key, b"ipv4:1.2.3.4/32", hashlib.sha256).hexdigest()
    assert network_bucket(ClientIdentity("1.2.3.4", "direct", True)) == f"v1:{expected}"

    keys = pseudonym._keys()
    assert rate_limit_key not in (keys.pseudonym, keys.mac)
    assert HKDF_SALT == b"dossiermd/secops/v1"


def test_subject_is_normalised():
    assert subject_hash(" A@x.test ") == subject_hash("a@x.test")
    assert subject_hash("a@x.test") != subject_hash("b@x.test")
    assert len(subject_hash("a@x.test")) == 32


@pytest.mark.parametrize("raw", [" A@X.test ", "é@x.test", "STRASSE@x.test", "İ@x.test"])
def test_subject_normalises_as_the_login_schema_does(raw):
    """Erasure recomputes this from the stored address, which went through normalize_email."""
    assert subject_hash(raw) == subject_hash(normalize_email(raw))
    assert pseudonym._normalize_subject(raw) == normalize_email(raw)


def test_each_hash_has_its_own_context():
    value = "1.2.3.4"
    hashes = {
        subject_hash(value),
        token_hash(value),
        target_hash(value),
        network_keys(value)[0],
        network_keys(value)[1],
    }
    assert len(hashes) == 5


def test_token_and_target_are_stable_keyed_32_bytes(other_secret):
    token = token_hash("dmk_0123456789ab")
    target = target_hash("family-id")
    assert token == token_hash("dmk_0123456789ab")
    assert target == target_hash("family-id")
    assert len(token) == len(target) == 32
    other_secret()
    assert token_hash("dmk_0123456789ab") != token
    assert target_hash("family-id") != target


def test_key_id_changes_with_the_secret(other_secret):
    before = key_id()
    assert len(before) == 16
    assert int(before, 16) >= 0
    assert key_id() == before
    other_secret()
    assert key_id() != before


def test_mac_round_trip_and_tamper(other_secret):
    tag = mac(b"mute:rule:entity")
    assert len(tag) == 32
    assert verify_mac(b"mute:rule:entity", tag)
    assert not verify_mac(b"mute:rule:other", tag)
    assert not verify_mac(b"mute:rule:entity", tag[:-1] + bytes([tag[-1] ^ 1]))
    assert not verify_mac(b"mute:rule:entity", b"")
    other_secret()
    assert not verify_mac(b"mute:rule:entity", tag)


def test_mac_key_is_not_the_pseudonym_key():
    assert mac(b"a@x.test") != subject_hash("a@x.test")


def test_tombstone_is_one_way_and_stable():
    user = "6f1d1f50-7c39-4d0b-8a0e-0f2d9f6f1a11"
    mark = tombstone(user)
    prefix, digest = mark.split(":")
    assert prefix == "erased"
    assert len(digest) == 32
    assert digest == digest.lower()
    assert int(digest, 16) >= 0
    assert user not in mark
    assert tombstone(user) == mark
    assert tombstone(user + "0") != mark


def test_network_label():
    value = bytes(range(32))
    assert network_label(value) == "net-00010203"
