"""Keyed pseudonyms and MACs, in a key context of their own."""

from __future__ import annotations

import hashlib
import hmac
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from ipaddress import IPv4Address, IPv6Address, ip_network

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.config import get_settings
from app.services.proxy_peers import _canonical_ip
from app.services.secops.constants import HKDF_SALT


@dataclass(frozen=True, repr=False)
class _Keys:
    pseudonym: bytes
    mac: bytes
    key_id: str


@lru_cache(maxsize=2)
def _expand_keys(secret: str) -> _Keys:
    def expand(info: bytes, length: int = 32) -> bytes:
        return HKDF(algorithm=hashes.SHA256(), length=length, salt=HKDF_SALT, info=info).derive(
            secret.encode()
        )

    return _Keys(expand(b"pseudonym"), expand(b"mac"), expand(b"key-id", 8).hex())


def _keys() -> _Keys:
    return _expand_keys(get_settings().jwt_secret.get_secret_value())


def _keyed(context: bytes, value: str) -> bytes:
    message = context + b"\0" + value.encode()
    return hmac.new(_keys().pseudonym, message, hashlib.sha256).digest()


def _prefix(address: IPv4Address | IPv6Address, bits: int) -> str:
    return ip_network(f"{address}/{bits}", strict=False).with_prefixlen


def _normalize_subject(email: str) -> str:
    # app.schemas.normalize_email, kept inline because importing it loads the models.
    return unicodedata.normalize("NFC", email.strip()).lower()


def key_id() -> str:
    return _keys().key_id


def network_keys(ip: str | None) -> tuple[bytes | None, bytes | None]:
    address = _canonical_ip(ip) if ip else None
    if address is None:
        return None, None
    network, coarse = (32, 24) if address.version == 4 else (64, 48)
    return (
        _keyed(b"network", _prefix(address, network)),
        _keyed(b"coarse", _prefix(address, coarse)),
    )


def subject_hash(email: str) -> bytes:
    return _keyed(b"subject", _normalize_subject(email))


def token_hash(ref: str) -> bytes:
    return _keyed(b"token", ref)


def target_hash(ref: str) -> bytes:
    return _keyed(b"target", ref)


def tombstone(entity_key: str) -> str:
    return "erased:" + _keyed(b"tombstone", entity_key)[:16].hex()


def mac(payload: bytes) -> bytes:
    return hmac.new(_keys().mac, payload, hashlib.sha256).digest()


def verify_mac(payload: bytes, tag: bytes) -> bool:
    return hmac.compare_digest(mac(payload), tag)


def network_label(value: bytes) -> str:
    return "net-" + value[:4].hex()
