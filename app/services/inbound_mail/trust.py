# app/services/inbound_mail/trust.py
"""Email in — who sent this?

``trusted``    the header From is a CONFIRMED trusted sender of the address owner AND a valid
               full-body DKIM signature's d= equals or is a parent/subdomain of the From domain;
``unverified`` From claims a trusted sender but DKIM is absent / fails / misaligned, or DNS kept
               failing (held, with a spoofing warning);
``unknown``    anything else (held). No DNS lookup is made for an unknown sender.

We verify DKIM OURSELVES over the raw bytes (dkimpy + dnspython), never by trusting a provider's
Authentication-Results header, so the Postmark webhook, IMAP and the CLI behave identically. The
only network traffic this feature makes is the selector-key TXT lookup.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Callable
from email import policy
from email.message import Message
from email.parser import BytesHeaderParser
from itertools import islice
from typing import cast

import dkim
from dkim.util import parse_tag_value

from app.models.inbound_mail import SenderTrust
from app.services.inbound_mail.constants import DKIM_DNS_ATTEMPTS
from app.services.inbound_mail.mime_split import sender_address
from app.services.inbound_mail.types import TrustResult

DnsFunc = Callable[..., bytes | None]

_RETRY_DELAY_SECONDS = 0.5
# Only the first five signature headers are considered, with a message-wide DNS budget.
_MAX_DKIM_SIGNATURES = 5
_MAX_DNS_LOOKUPS = _MAX_DKIM_SIGNATURES * DKIM_DNS_ATTEMPTS
# dkimpy logs attacker-controlled signature tags and key errors, even without debug_content.
# Keep its diagnostics out of application logs without changing the global dkimpy logger.
_DKIM_LOGGER = logging.Logger(__name__ + ".dkim")
_DKIM_LOGGER.disabled = True


class DnsTemporaryError(Exception):
    """The selector key could not be looked up right now (timeout / SERVFAIL)."""


def _default_dnsfunc(name: bytes, timeout: int = 5) -> bytes | None:
    import dns.exception
    import dns.resolver

    try:
        answers = dns.resolver.resolve(
            name.decode("ascii").rstrip("."), "TXT", lifetime=float(timeout)
        )
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
        return None
    except (dns.resolver.NoNameservers, dns.exception.Timeout) as exc:
        raise DnsTemporaryError(type(exc).__name__) from exc
    for rdata in answers:
        return b"".join(rdata.strings)
    return None


def _headers(raw: bytes) -> Message:
    return BytesHeaderParser(policy=policy.default).parsebytes(raw)


def from_address(raw: bytes) -> str | None:
    """The single From address, lower-cased; None when absent, unparseable or several."""
    try:
        return sender_address(_headers(raw))
    except Exception:  # noqa: BLE001 - hostile header
        return None


def aligned(from_domain: str, d: str) -> bool:
    """Alignment: the signer is the From domain or one of its parents. A child domain never
    speaks for its parent (``d=student.uni.example`` does not sign for ``uni.example``):
    whoever controls a subdomain would otherwise pass as the trusted sender. Siblings fail."""
    f = from_domain.strip().lower().rstrip(".")
    s = d.strip().lower().rstrip(".")
    if not f or not s or "." not in s:
        return False
    return f == s or f.endswith("." + s)


def _signature_domain(value: bytes) -> str | None:
    """The d= of one DKIM-Signature header, or None when the header is malformed."""
    try:
        tags = parse_tag_value(value)
        # `l=` permits unauthenticated appended content, even when DKIM verifies.
        if b"l" in tags:
            return None
        # dkimpy's verifier does not enforce RFC 6376's requirement to sign From.
        if b"from" not in re.split(rb"\s*:\s*", tags.get(b"h", b"").lower()):
            return None
        domain = cast(bytes, tags.get(b"d", b"")).decode("ascii").lower()
        if not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)*\.?", domain):
            return None
        return domain
    except Exception:  # noqa: BLE001 - a malformed signature header is simply not valid
        return None


def _dkim_view_matches(headers: list[tuple[bytes, bytes]], sender: str) -> bool:
    """dkimpy must see the same single From the trust check read, with no bare CR anywhere
    in the header block. The stdlib parser treats a bare CR as a line break and dkimpy does
    not, so otherwise one could show a confirmed From while dkimpy verifies another."""
    if any(b"\r" in value.replace(b"\r\n", b"") for _name, value in headers):
        return False
    values = [value for name, value in headers if name.lower() == b"from"]
    if len(values) != 1:
        return False
    return sender_address(_headers(b"From:" + values[0] + b"\r\n")) == sender


def valid_dkim_domains(
    raw: bytes, dnsfunc: DnsFunc | None = None, *, sender: str | None = None
) -> list[str]:
    """Verified full-body domains among the first five signatures, with independent retries.

    With ``sender``, nothing verifies unless dkimpy's own header view has exactly that one
    From and no bare CR. Blocking (DNS and retry delays) — call off the event loop. Raises
    DnsTemporaryError only when no signature verified and at least one exhausted its
    temporary-DNS retries.
    """
    lookup = dnsfunc or _default_dnsfunc
    dns_lookups = 0

    def budgeted_lookup(name: bytes, timeout: int = 5) -> bytes | None:
        nonlocal dns_lookups
        if dns_lookups >= _MAX_DNS_LOOKUPS:
            return None
        dns_lookups += 1
        return lookup(name, timeout=timeout)

    try:
        verifier = dkim.DKIM(raw, logger=_DKIM_LOGGER)
        if sender is not None and not _dkim_view_matches(verifier.headers, sender):
            return []
        # Enumerate the same raw headers dkimpy verifies so the index and d= cannot drift.
        values = islice(
            (value for name, value in verifier.headers if name.lower() == b"dkim-signature"),
            _MAX_DKIM_SIGNATURES,
        )
    except Exception:  # noqa: BLE001
        return []
    domains: list[str] = []
    temporary_failure = False
    for idx, value in enumerate(values):
        domain = _signature_domain(value)
        if domain is None:
            continue
        for attempt in range(1, DKIM_DNS_ATTEMPTS + 1):
            try:
                ok = verifier.verify(idx=idx, dnsfunc=budgeted_lookup)
            except DnsTemporaryError:
                if attempt == DKIM_DNS_ATTEMPTS:
                    temporary_failure = True
                else:
                    time.sleep(_RETRY_DELAY_SECONDS * attempt)
                continue
            except Exception:  # noqa: BLE001 - hostile tags can raise outside DKIMException
                break
            if ok:
                domains.append(domain)
            break
    if not domains and temporary_failure:
        raise DnsTemporaryError("DKIM DNS retries exhausted")
    return domains


async def classify(
    raw: bytes, confirmed: set[str], *, dnsfunc: DnsFunc | None = None
) -> TrustResult:
    sender = from_address(raw)
    if sender is None or sender not in confirmed:
        return TrustResult(SenderTrust.unknown, sender, None)
    from_domain = sender.rsplit("@", 1)[1]
    try:
        domains = await asyncio.to_thread(valid_dkim_domains, raw, dnsfunc, sender=sender)
    except DnsTemporaryError:
        return TrustResult(SenderTrust.unverified, sender, None)
    match = next((d for d in domains if aligned(from_domain, d)), None)
    return TrustResult(SenderTrust.trusted if match else SenderTrust.unverified, sender, match)
