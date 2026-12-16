"""`app.services.email.web_base_url()` — the one source of truth every outward-facing link is
built from (invites, share links, report links, password reset, the OAuth redirect).

This is a SEPARATE implementation from `Settings.validate_for_production()` (`app/config.py`,
covered in `tests/test_security_hardening.py`): that guard stops a misconfigured production
server from *starting*; this function is what stops it from *minting a localhost link* if it
somehow starts anyway (or from a code path that doesn't run through `validate_for_production`,
like a worker job — tracked as an issue). Neither test suite exercises the other.

`get_settings()` is `@lru_cache`'d, so these tests never replace the function itself (a
monkeypatched replacement could easily leak into another test via the cache). Instead they
mutate attributes on the one cached `Settings` singleton via `monkeypatch.setattr(...,
raising=False)` — the established pattern elsewhere in this suite (see e.g. `test_admin.py`,
`test_search.py`) — which pytest reverts automatically at the end of each test.
"""

from __future__ import annotations

import pytest

from app.config import get_settings
from app.services import email as email_module


def _configure(monkeypatch, *, environment: str, web_base_url: str, public_base_url: str) -> None:
    s = get_settings()
    monkeypatch.setattr(s, "environment", environment, raising=False)
    monkeypatch.setattr(s, "web_base_url", web_base_url, raising=False)
    monkeypatch.setattr(s, "public_base_url", public_base_url, raising=False)


def test_development_unconfigured_falls_back_to_localhost(monkeypatch) -> None:
    _configure(monkeypatch, environment="development", web_base_url="", public_base_url="")
    assert email_module.web_base_url() == "http://localhost:7401"


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_staging_and_production_unconfigured_raise(monkeypatch, environment: str) -> None:
    _configure(monkeypatch, environment=environment, web_base_url="", public_base_url="")
    with pytest.raises(RuntimeError, match="DM_WEB_BASE_URL"):
        email_module.web_base_url()


def test_configured_value_is_returned_with_trailing_slash_stripped(monkeypatch) -> None:
    _configure(
        monkeypatch,
        environment="production",
        web_base_url="https://app.example.com/",
        public_base_url="",
    )
    assert email_module.web_base_url() == "https://app.example.com"


def test_configured_public_base_url_is_the_fallback(monkeypatch) -> None:
    """`web_base_url` wins when both are set; `public_base_url` covers it when unset."""
    _configure(
        monkeypatch,
        environment="production",
        web_base_url="",
        public_base_url="https://public.example.com/",
    )
    assert email_module.web_base_url() == "https://public.example.com"


def test_whitespace_only_value_is_treated_as_unconfigured(monkeypatch) -> None:
    """A bare `DM_WEB_BASE_URL=" "` is truthy — without stripping it would pass the `if
    configured:` check and mint a broken link built from whitespace."""
    _configure(monkeypatch, environment="production", web_base_url="   ", public_base_url="  ")
    with pytest.raises(RuntimeError, match="DM_WEB_BASE_URL"):
        email_module.web_base_url()


@pytest.mark.parametrize("backend,host", [("console", ""), ("smtp", " ")])
def test_hosted_sender_cannot_bypass_startup(monkeypatch, backend, host):
    s = get_settings()
    monkeypatch.setattr(s, "deployment_kind", "hosted", raising=False)
    monkeypatch.setattr(s, "environment", "production")
    monkeypatch.setattr(s, "email_backend", backend)
    monkeypatch.setattr(s, "smtp_host", host)
    email_module.get_email_sender.cache_clear()
    try:
        with pytest.raises(RuntimeError):
            email_module.get_email_sender()
    finally:
        email_module.get_email_sender.cache_clear()


def test_smtp_certificate_failure_sends_neither_auth_nor_message(monkeypatch):
    import ssl
    from unittest.mock import MagicMock

    smtp = MagicMock()
    smtp.delivery_uncertain = False

    def reject(*, context):
        assert context.check_hostname is True
        assert context.verify_mode == ssl.CERT_REQUIRED
        raise ssl.SSLCertVerificationError("untrusted relay")

    smtp.starttls.side_effect = reject
    factory = MagicMock()
    factory.return_value.__enter__.return_value = smtp
    monkeypatch.setattr(email_module, "_SMTP", factory)
    sender = email_module.SMTPEmailSender(
        host="smtp.example.test",
        port=587,
        username="credential",
        password="secret",
        use_tls=True,
        from_addr="a@example.test",
    )
    with pytest.raises(email_module.MailTransportError) as exc:
        sender._send_sync("b@example.test", "subject", "body")
    assert exc.value.error_type == "SSLCertVerificationError"
    smtp.login.assert_not_called()
    smtp.send_message.assert_not_called()


@pytest.mark.parametrize("reply_kind", ["continuation_lines", "partial_line"])
def test_smtp_reply_cannot_dribble_past_the_send_deadline(monkeypatch, reply_kind):
    import io
    import smtplib

    clock = [0.0]
    monkeypatch.setattr(email_module.time, "monotonic", lambda: clock[0])

    class SlowReader(io.RawIOBase):
        def readable(self):
            return True

        def readinto(self, buffer):
            return wire.recv_into(buffer)

    class SlowSocket:
        timeout = 15
        closed = False

        def settimeout(self, timeout):
            self.timeout = timeout

        def recv_into(self, buffer):
            if self.timeout < 10:
                clock[0] += self.timeout
                raise TimeoutError("private relay")
            clock[0] += 10
            chunk = (
                b"250 done\r\n"
                if clock[0] >= 400
                else (b"250-more\r\n" if reply_kind == "continuation_lines" else b"2")
            )
            buffer[: len(chunk)] = chunk
            return len(chunk)

        def makefile(self, *args):
            return io.BufferedReader(SlowReader())

        def close(self):
            self.closed = True

    wire = SlowSocket()
    smtp = email_module._SMTP()
    smtp.sock = wire
    with pytest.raises(smtplib.SMTPServerDisconnected):
        smtp.getreply()
    assert clock[0] <= 300
    assert wire.closed


@pytest.mark.parametrize("failure", ["untrusted", "hostname", "expired", "no_starttls", None])
def test_openssl_smtp_tls_handshake_precedes_auth_and_mail(monkeypatch, tmp_path, failure):
    """SSL MemoryBIO exercises real OpenSSL verification without socket permissions."""
    import datetime
    import ssl

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "smtp.example.test")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=2))
        .not_valid_after(now + datetime.timedelta(days=-1 if failure == "expired" else 1))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName("smtp.example.test")]), critical=False
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = tmp_path / "relay.pem", tmp_path / "relay.key"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(cert_path, key_path)
    make_context = ssl.create_default_context

    def verifying_context():
        context = make_context()
        if failure != "untrusted":
            context.load_verify_locations(cafile=str(cert_path))
        return context

    monkeypatch.setattr(email_module.ssl, "create_default_context", verifying_context)
    commands = []

    class Relay:
        delivery_uncertain = False

        def __init__(self, host, port, timeout):
            self.host = host

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def starttls(self, *, context):
            if failure == "no_starttls":
                raise email_module.smtplib.SMTPNotSupportedError("STARTTLS unavailable")
            commands.append("STARTTLS")
            client_in, client_out = ssl.MemoryBIO(), ssl.MemoryBIO()
            server_in, server_out = ssl.MemoryBIO(), ssl.MemoryBIO()
            client = context.wrap_bio(client_in, client_out, server_hostname=self.host)
            server = server_context.wrap_bio(server_in, server_out, server_side=True)
            for _ in range(10):
                try:
                    client.do_handshake()
                    return
                except ssl.SSLWantReadError:
                    pass
                if client_out.pending:
                    server_in.write(client_out.read())
                try:
                    server.do_handshake()
                except ssl.SSLWantReadError:
                    pass
                if server_out.pending:
                    client_in.write(server_out.read())
            raise AssertionError("TLS handshake did not complete")

        def login(self, *args):
            commands.append("AUTH")

        def send_message(self, message):
            commands.append("MAIL")

    monkeypatch.setattr(email_module, "_SMTP", Relay)
    sender = email_module.SMTPEmailSender(
        host="wrong.example.test" if failure == "hostname" else "smtp.example.test",
        port=587,
        username="account",
        password="secret",
        use_tls=True,
        from_addr="a@example.com",
    )
    if failure:
        error = (
            email_module.smtplib.SMTPNotSupportedError
            if failure == "no_starttls"
            else ssl.SSLCertVerificationError
        )
        with pytest.raises(email_module.MailTransportError) as exc:
            sender._send_sync("b@example.com", "subject", "body")
        assert exc.value.error_type == error.__name__
        assert "AUTH" not in commands and "MAIL" not in commands
    else:
        sender._send_sync("b@example.com", "subject", "body")
        assert commands == ["STARTTLS", "AUTH", "MAIL"]
