# tests/test_inbound_trust.py
"""Email in: sender classification with OUR OWN DKIM verification (real signatures)."""

from __future__ import annotations

import base64
from email.message import EmailMessage

import dkim
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)

from app.models.inbound_mail import SenderTrust
from app.services.inbound_mail import trust
from app.services.inbound_mail.trust import DnsTemporaryError, aligned, classify, from_address

TO = "maya-abcdefghjkmn@in.test"
CONFIRMED = {"maya@example.com"}


@pytest.fixture(scope="module")
def keypair() -> tuple[bytes, bytes]:
    # 1024 bits is dkimpy's minimum and keeps the test fast; never a production key.
    key = rsa.generate_private_key(public_exponent=65537, key_size=1024)  # noqa: S505
    pem = key.private_bytes(Encoding.PEM, PrivateFormat.TraditionalOpenSSL, NoEncryption())
    pub = base64.b64encode(
        key.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    )
    return pem, pub


@pytest.fixture(autouse=True)
def _no_retry_delay(monkeypatch) -> None:
    monkeypatch.setattr(trust, "_RETRY_DELAY_SECONDS", 0.0)


def _message(from_: str = "Maya <maya@example.com>", body: str = "See attached.\n") -> bytes:
    m = EmailMessage()
    m["From"] = from_
    m["To"] = TO
    m["Subject"] = "Fwd: results"
    m["Date"] = "Tue, 29 Sep 2026 10:00:00 +0000"
    m.set_content(body)
    return m.as_bytes()


def _sign(raw: bytes, pem: bytes, domain: str = "example.com", *, length: bool = False) -> bytes:
    header = dkim.sign(
        raw,
        b"sel",
        domain.encode(),
        pem,
        include_headers=[b"from", b"to", b"subject", b"date"],
        length=length,
    )
    return header + raw


def _dns(pub: bytes, calls: list[bytes] | None = None):
    def lookup(name: bytes, timeout: int = 5) -> bytes:
        if calls is not None:
            calls.append(name)
        return b"v=DKIM1; k=rsa; p=" + pub

    return lookup


@pytest.mark.asyncio
async def test_confirmed_sender_with_aligned_dkim_is_trusted(keypair) -> None:
    pem, pub = keypair
    calls: list[bytes] = []
    result = await classify(_sign(_message(), pem), CONFIRMED, dnsfunc=_dns(pub, calls))
    assert result.trust is SenderTrust.trusted
    assert (result.from_address, result.dkim_domain) == ("maya@example.com", "example.com")
    assert calls == [b"sel._domainkey.example.com."]


@pytest.mark.asyncio
async def test_parent_domain_signature_is_aligned(keypair) -> None:
    pem, pub = keypair
    raw = _sign(_message(from_="maya@mail.example.com"), pem, domain="example.com")
    result = await classify(raw, {"maya@mail.example.com"}, dnsfunc=_dns(pub))
    assert result.trust is SenderTrust.trusted


@pytest.mark.asyncio
async def test_tampered_body_is_unverified(keypair) -> None:
    pem, pub = keypair
    signed = _sign(_message(body="Blood pressure 120/80\n"), pem)
    tampered = signed.replace(b"120/80", b"180/80")
    result = await classify(tampered, CONFIRMED, dnsfunc=_dns(pub))
    assert result.trust is SenderTrust.unverified and result.dkim_domain is None


@pytest.mark.asyncio
async def test_misaligned_signer_is_unverified(keypair) -> None:
    pem, pub = keypair
    raw = _sign(_message(), pem, domain="bulk-mailer.example.net")
    result = await classify(raw, CONFIRMED, dnsfunc=_dns(pub))
    assert result.trust is SenderTrust.unverified


@pytest.mark.asyncio
async def test_unsigned_mail_claiming_a_trusted_sender_is_unverified(keypair) -> None:
    _pem, pub = keypair
    result = await classify(_message(), CONFIRMED, dnsfunc=_dns(pub))
    assert result.trust is SenderTrust.unverified


@pytest.mark.asyncio
async def test_sender_not_on_the_list_is_unknown_without_any_dns(keypair) -> None:
    pem, _pub = keypair
    calls: list[bytes] = []

    def never(name: bytes, timeout: int = 5) -> bytes:
        calls.append(name)
        raise AssertionError("no DNS lookup for an unknown sender")

    raw = _sign(_message(from_="clinic@hospital.example"), pem)
    result = await classify(raw, CONFIRMED, dnsfunc=never)
    assert result.trust is SenderTrust.unknown
    assert result.from_address == "clinic@hospital.example"
    assert calls == []


@pytest.mark.asyncio
async def test_dns_temporary_error_retries_then_unverified(keypair) -> None:
    pem, _pub = keypair
    calls: list[bytes] = []

    def flaky(name: bytes, timeout: int = 5) -> bytes:
        calls.append(name)
        raise DnsTemporaryError("SERVFAIL")

    result = await classify(_sign(_message(), pem), CONFIRMED, dnsfunc=flaky)
    assert result.trust is SenderTrust.unverified
    assert len(calls) == 3  # DKIM_DNS_ATTEMPTS


@pytest.mark.asyncio
async def test_dns_recovers_on_retry(keypair) -> None:
    pem, pub = keypair
    attempts: list[int] = []

    def recovers(name: bytes, timeout: int = 5) -> bytes:
        attempts.append(1)
        if len(attempts) == 1:
            raise DnsTemporaryError("timeout")
        return b"v=DKIM1; k=rsa; p=" + pub

    result = await classify(_sign(_message(), pem), CONFIRMED, dnsfunc=recovers)
    assert result.trust is SenderTrust.trusted


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (b"From: Maya <Maya@Example.COM>\r\n\r\nx", "maya@example.com"),
        (b"From: maya@example.com\r\n\r\nx", "maya@example.com"),
        (b"From: a@example.com, b@example.com\r\n\r\nx", None),
        (b"Subject: no sender\r\n\r\nx", None),
        (b"From: <<<\r\n\r\nx", None),
    ],
)
def test_from_address(raw: bytes, expected: str | None) -> None:
    assert from_address(raw) == expected


@pytest.mark.parametrize(
    ("from_domain", "d", "expected"),
    [
        ("example.com", "example.com", True),
        ("mail.example.com", "example.com", True),
        # A child domain never signs for its parent: a subdomain owner is not the sender.
        ("example.com", "mail.example.com", False),
        ("EXAMPLE.com.", "example.COM", True),
        ("example.com", "example.org", False),
        ("notexample.com", "example.com", False),
        ("example.com", "com", False),
        ("", "example.com", False),
    ],
)
def test_aligned(from_domain: str, d: str, expected: bool) -> None:
    assert aligned(from_domain, d) is expected


@pytest.mark.parametrize(
    "headers",
    [
        b"From: maya@example.com\r\nFrom: invalid",
        b"From: maya@example.com, invalid",
        b"From: Group: maya@example.com;",
        b"From: maya@example.com\x00",
    ],
    ids=["duplicate-from", "invalid-second-mailbox", "group-from", "nul-from"],
)
def test_ambiguous_or_malformed_from_is_rejected(headers: bytes) -> None:
    assert from_address(headers + b"\r\n\r\nx") is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mutation",
    [
        "empty-length",
        "short-identity",
        "huge-timestamp",
        "duplicate-domain",
        "bad-canonicalization",
        "missing-header-list",
        "non-ascii-domain",
    ],
)
async def test_hostile_dkim_tags_classify_without_raising(keypair, mutation) -> None:
    pem, pub = keypair
    raw = _sign(_message(), pem)
    replacements = {
        "empty-length": (b"v=1;", b"v=1; l=;"),
        "short-identity": (b"i=@example.com;", b"i=example.com;"),
        "huge-timestamp": (b"v=1;", b"v=1; x=" + b"9" * 5000 + b";"),
        "duplicate-domain": (b"d=example.com;", b"d=example.com; d=example.net;"),
        "bad-canonicalization": (b"c=relaxed/simple;", b"c=bad/bad;"),
        "missing-header-list": (b"h=from", b"z=from"),
        "non-ascii-domain": (b"d=example.com;", b"d=exam\xffple.com;"),
    }
    before, after = replacements[mutation]
    assert before in raw
    result = await classify(raw.replace(before, after, 1), CONFIRMED, dnsfunc=_dns(pub))
    assert result.trust is SenderTrust.unverified
    assert result.dkim_domain is None


@pytest.mark.asyncio
async def test_invalid_dns_key_never_logs_mail_or_key(keypair, caplog) -> None:
    import logging

    pem, _pub = keypair
    raw = _sign(_message(), pem)
    with caplog.at_level(logging.DEBUG):
        result = await classify(raw, CONFIRMED, dnsfunc=_dns(b"invalid-key"))
    assert result.trust is SenderTrust.unverified
    assert not [
        record
        for record in caplog.records
        if record.name == "dkimpy" or record.name.startswith(trust.__name__)
    ]


@pytest.mark.asyncio
async def test_malformed_signature_does_not_hide_a_later_valid_signature(keypair) -> None:
    pem, pub = keypair
    raw = b"DKIM-Signature: v=1; d=example.com; l=;\r\n" + _sign(_message(), pem)
    result = await classify(raw, CONFIRMED, dnsfunc=_dns(pub))
    assert result.trust is SenderTrust.trusted
    assert result.dkim_domain == "example.com"


@pytest.mark.asyncio
async def test_forged_authentication_results_are_ignored(keypair) -> None:
    _pem, pub = keypair
    raw = b"Authentication-Results: test; dkim=pass header.d=example.com\r\n" + _message()
    result = await classify(raw, CONFIRMED, dnsfunc=_dns(pub))
    assert result.trust is SenderTrust.unverified


@pytest.mark.asyncio
async def test_missing_dns_key_is_unverified_without_retries(keypair) -> None:
    pem, _pub = keypair
    calls: list[bytes] = []

    def absent(name: bytes, timeout: int = 5) -> None:
        calls.append(name)
        return None

    result = await classify(_sign(_message(), pem), CONFIRMED, dnsfunc=absent)
    assert result.trust is SenderTrust.unverified
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_whitespace_in_signing_domain_is_not_repaired_into_alignment(keypair) -> None:
    pem, pub = keypair
    raw = _sign(_message(), pem, domain="e xample.com")
    result = await classify(raw, CONFIRMED, dnsfunc=_dns(pub))
    assert result.trust is SenderTrust.unverified
    assert result.dkim_domain is None


@pytest.mark.asyncio
async def test_signature_that_does_not_cover_from_cannot_trust_sender(keypair) -> None:
    pem, pub = keypair
    raw = _message()
    signer = dkim.DKIM(raw)
    signer.sign(b"sel", b"example.com", pem)
    fields = list(signer.signature_fields.items())
    fields = [(k, b"to:subject:date" if k == b"h" else v) for k, v in fields]
    header = signer.gen_header(
        fields,
        (b"to", b"subject", b"date"),
        dkim.CanonicalizationPolicy.from_c_value(b"relaxed/simple"),
        b"DKIM-Signature",
        dkim.parse_pem_private_key(pem),
    )
    signed = b"DKIM-Signature: " + header + raw
    # dkimpy accepts this cryptographically valid but RFC-invalid signature.
    assert dkim.DKIM(signed).verify(dnsfunc=_dns(pub))
    result = await classify(signed, CONFIRMED, dnsfunc=_dns(pub))
    assert result.trust is SenderTrust.unverified


@pytest.mark.asyncio
async def test_all_signature_indices_are_checked_for_alignment(keypair) -> None:
    pem, pub = keypair
    raw = _sign(_sign(_message(), pem), pem, domain="other.example.net")
    calls: list[bytes] = []
    assert trust.valid_dkim_domains(raw, _dns(pub)) == ["other.example.net", "example.com"]
    result = await classify(raw, CONFIRMED, dnsfunc=_dns(pub, calls))
    assert result.trust is SenderTrust.trusted
    assert result.dkim_domain == "example.com"
    assert calls == [b"sel._domainkey.other.example.net.", b"sel._domainkey.example.com."]


@pytest.mark.asyncio
async def test_malformed_signature_exception_does_not_hide_valid_signature(keypair) -> None:
    pem, pub = keypair
    raw = _sign(_sign(_message(), pem), pem).replace(b"v=1;", b"v=1; l=;", 1)
    result = await classify(raw, CONFIRMED, dnsfunc=_dns(pub))
    assert result.trust is SenderTrust.trusted
    assert result.dkim_domain == "example.com"


def test_sync_verifier_propagates_temporary_dns_failure(keypair) -> None:
    pem, _pub = keypair

    def unavailable(name: bytes, timeout: int = 5) -> bytes:
        raise DnsTemporaryError("temporary")

    with pytest.raises(DnsTemporaryError):
        trust.valid_dkim_domains(_sign(_message(), pem), unavailable)


@pytest.mark.asyncio
async def test_dns_verification_runs_outside_the_event_loop(keypair) -> None:
    import threading

    pem, pub = keypair
    event_loop_thread = threading.get_ident()
    lookup_threads: list[int] = []

    def lookup(name: bytes, timeout: int = 5) -> bytes:
        lookup_threads.append(threading.get_ident())
        return b"v=DKIM1; k=rsa; p=" + pub

    result = await classify(_sign(_message(), pem), CONFIRMED, dnsfunc=lookup)
    assert result.trust is SenderTrust.trusted
    assert lookup_threads and event_loop_thread not in lookup_threads


@pytest.mark.asyncio
async def test_default_resolver_uses_only_selector_txt_and_joins_chunks(
    keypair, monkeypatch
) -> None:
    import dns.resolver
    from dns.rdata import from_text

    pem, pub = keypair
    queries: list[tuple[str, str, float]] = []

    def resolve(name: str, record_type: str, *, lifetime: float):
        queries.append((name, record_type, lifetime))
        return [from_text("IN", "TXT", '"v=DKIM1; k=rsa; " "p=' + pub.decode("ascii") + '"')]

    monkeypatch.setattr(dns.resolver, "resolve", resolve)
    result = await classify(_sign(_message(), pem), CONFIRMED)
    assert result.trust is SenderTrust.trusted
    assert queries == [("sel._domainkey.example.com", "TXT", 5.0)]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["nxdomain", "no-answer", "servfail", "timeout"])
async def test_default_resolver_distinguishes_absence_from_temporary_failure(
    keypair, monkeypatch, kind
) -> None:
    import dns.exception
    import dns.resolver

    pem, _pub = keypair
    errors = {
        "nxdomain": dns.resolver.NXDOMAIN,
        "no-answer": dns.resolver.NoAnswer,
        "servfail": dns.resolver.NoNameservers,
        "timeout": dns.exception.Timeout,
    }
    attempts: list[int] = []

    def resolve(name: str, record_type: str, *, lifetime: float):
        attempts.append(1)
        raise errors[kind]()

    monkeypatch.setattr(dns.resolver, "resolve", resolve)
    result = await classify(_sign(_message(), pem), CONFIRMED)
    assert result.trust is SenderTrust.unverified
    assert len(attempts) == (3 if kind in {"servfail", "timeout"} else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("append_body", [False, True], ids=["original-body", "appended-body"])
async def test_length_limited_signature_cannot_grant_trust(keypair, append_body) -> None:
    pem, pub = keypair
    raw = _sign(_message(), pem, length=True)
    if append_body:
        raw += b"Unauthenticated added text.\r\n"
    assert dkim.DKIM(raw).verify(dnsfunc=_dns(pub))
    calls: list[bytes] = []
    result = await classify(raw, CONFIRMED, dnsfunc=_dns(pub, calls))
    assert result.trust is SenderTrust.unverified
    assert result.dkim_domain is None
    assert calls == []


def test_sibling_subdomains_are_not_aligned() -> None:
    # Alignment deliberately keeps parent/subdomain alignment without a public-suffix dependency.
    assert not aligned("clinic.example.com", "mailer.example.com")
    assert not aligned("mailer.example.com", "clinic.example.com")


@pytest.mark.asyncio
async def test_confirmed_sender_with_sibling_signer_is_unverified(keypair) -> None:
    pem, pub = keypair
    raw = _sign(_message(from_="maya@clinic.example.com"), pem, domain="mailer.example.com")
    result = await classify(raw, {"maya@clinic.example.com"}, dnsfunc=_dns(pub))
    assert result.trust is SenderTrust.unverified
    assert result.dkim_domain is None


@pytest.mark.asyncio
@pytest.mark.parametrize("temporary_first", [False, True], ids=["valid-first", "temporary-first"])
async def test_temporary_dns_failure_does_not_discard_another_verified_signature(
    keypair, temporary_first
) -> None:
    pem, pub = keypair
    domains = ["example.com", "transient.example.net"]
    if not temporary_first:
        domains.reverse()
    raw = _message()
    for domain in domains:
        raw = _sign(raw, pem, domain=domain)
    calls: list[bytes] = []

    def lookup(name: bytes, timeout: int = 5) -> bytes:
        calls.append(name)
        if name == b"sel._domainkey.transient.example.net.":
            raise DnsTemporaryError("temporary")
        return b"v=DKIM1; k=rsa; p=" + pub

    result = await classify(raw, CONFIRMED, dnsfunc=lookup)
    assert result.trust is SenderTrust.trusted
    assert result.dkim_domain == "example.com"
    assert calls.count(b"sel._domainkey.example.com.") == 1
    assert calls.count(b"sel._domainkey.transient.example.net.") == 3


@pytest.mark.asyncio
async def test_each_signature_has_its_own_dns_retries(keypair) -> None:
    pem, pub = keypair
    # From mail.example.com: both the domain itself and its parent may sign for it.
    message = _message(from_="Maya <maya@mail.example.com>")
    raw = _sign(_sign(message, pem), pem, domain="mail.example.com")
    calls: list[bytes] = []

    def lookup(name: bytes, timeout: int = 5) -> bytes:
        calls.append(name)
        if calls.count(name) < 3:
            raise DnsTemporaryError("temporary")
        return b"v=DKIM1; k=rsa; p=" + pub

    result = await classify(raw, {"maya@mail.example.com"}, dnsfunc=lookup)
    assert result.trust is SenderTrust.trusted
    assert result.dkim_domain == "mail.example.com"
    assert calls.count(b"sel._domainkey.mail.example.com.") == 3
    assert calls.count(b"sel._domainkey.example.com.") == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("temporary", [False, True], ids=["verified", "temporary-dns"])
async def test_many_signatures_stay_within_signature_and_dns_budgets(keypair, temporary) -> None:
    pem, pub = keypair
    message = _message()
    signature = _sign(message, pem)[: -len(message)]
    raw = signature * 30 + message
    calls: list[bytes] = []

    def lookup(name: bytes, timeout: int = 5) -> bytes:
        calls.append(name)
        if temporary:
            raise DnsTemporaryError("temporary")
        return b"v=DKIM1; k=rsa; p=" + pub

    result = await classify(raw, CONFIRMED, dnsfunc=lookup)
    assert len(calls) <= 15  # At most 5 signatures × 3 attempts.
    assert len(calls) == (15 if temporary else 5)
    assert result.trust is (SenderTrust.unverified if temporary else SenderTrust.trusted)


@pytest.mark.asyncio
async def test_valid_aligned_signature_after_first_five_is_ignored(keypair) -> None:
    pem, pub = keypair
    message = _message()
    misaligned_signature = _sign(message, pem, domain="other.example.net")[: -len(message)]
    raw = misaligned_signature * 5 + _sign(message, pem)
    calls: list[bytes] = []
    result = await classify(raw, CONFIRMED, dnsfunc=_dns(pub, calls))
    assert result.trust is SenderTrust.unverified
    assert result.dkim_domain is None
    assert calls == [b"sel._domainkey.other.example.net."] * 5


@pytest.mark.asyncio
async def test_invalid_headers_count_toward_signature_limit(keypair) -> None:
    pem, pub = keypair
    raw = b"DKIM-Signature: invalid\r\n" * 5 + _sign(_message(), pem)
    calls: list[bytes] = []
    result = await classify(raw, CONFIRMED, dnsfunc=_dns(pub, calls))
    assert result.trust is SenderTrust.unverified
    assert calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "prefix",
    [
        # The stdlib parser ends the header block at CR CR LF; dkimpy reads on to the
        # signed From of an account the attacker holds at the same domain.
        b"From: maya@example.com\r\r\n",
        b"X-Pad: x\rFrom: maya@example.com\r\r\n",
    ],
)
async def test_bare_cr_header_differential_cannot_borrow_a_signed_from(keypair, prefix) -> None:
    pem, pub = keypair
    signed = _sign(_message(from_="Mallory <mallory@example.com>"), pem)
    raw = prefix + signed
    assert from_address(raw) == "maya@example.com"  # What the stdlib view claims.
    result = await classify(raw, CONFIRMED, dnsfunc=_dns(pub))
    assert result.trust is SenderTrust.unverified
    assert result.dkim_domain is None


@pytest.mark.asyncio
async def test_trust_requires_dkim_to_see_the_same_single_from(keypair) -> None:
    """The From the trust check reads must be the From dkimpy verified, and the only one."""
    pem, pub = keypair
    signed = _sign(_message(), pem)
    assert trust.valid_dkim_domains(signed, _dns(pub), sender="maya@example.com") == ["example.com"]
    assert trust.valid_dkim_domains(signed, _dns(pub), sender="other@example.com") == []
    bare_cr = signed.replace(b"Subject: Fwd: results", b"Subject: Fwd:\rresults", 1)
    assert trust.valid_dkim_domains(bare_cr, _dns(pub), sender="maya@example.com") == []
