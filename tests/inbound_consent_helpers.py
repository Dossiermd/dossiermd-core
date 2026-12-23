"""Fictional Email-in authority for real backup/export round trips; never auto-grants consent."""

import datetime as dt
import uuid

from sqlalchemy import func, select

from app import db
from app.models.document import Document, DocumentType, ParseStatus, ScanStatus
from app.models.inbound_mail import InboundAddress, InboundMessage, InboundStatus, InboundVia
from app.models.user import User
from app.security.field_aad import field_aad
from app.security.principal import Principal
from app.services.inbound_mail.addresses import format_address, hash_token
from tests.device_transport import open_family_cipher

VERSION = "fictional-receipt-v1"
DIGEST = "e" * 64
TOKEN = "abcdefghjkmn"
WRAP = "fictional-wrapped-address"
DOC_BYTES = b"Fictional filed Email document remains readable."
NOW = dt.datetime(2026, 10, 19, 12, tzinfo=dt.UTC)
SENTINELS = (VERSION, DIGEST, TOKEN, WRAP)


async def seed_inbound_state(
    token, family_id, member_id, *, current=True, file_document=True, capability=TOKEN
):
    """One current receipt, one legacy binding, staging and a normal filed Email document."""
    from app.config import get_settings

    async with db.SessionLocal() as session:
        from app.security.tokens import decode_token

        user_id = uuid.UUID(decode_token(token, expected_type="access")["sub"])
        family_id = uuid.UUID(str(family_id))
        user = await session.get(User, user_id)
        rows = []
        for enabled in (False, True):
            address_id = uuid.uuid4()
            row = InboundAddress(
                id=address_id,
                user_id=user_id,
                family_id=family_id,
                token_hash=hash_token(capability) if enabled else uuid.uuid4().hex * 2,
                token_wrapped=WRAP,
                slug="fictional",
                enabled=enabled,
                processor_consent_version=VERSION if enabled and current else None,
                processor_consented_at=NOW if enabled and current else None,
                processor_policy_digest=DIGEST if enabled and current else None,
            )
            session.add(row)
            rows.append(row)
        await session.flush()
        session.add(
            InboundMessage(
                family_id=family_id,
                owner_user_id=user_id,
                address_id=rows[-1].id,
                via=InboundVia.cli,
                dedup_hash="f" * 64,
                received_at=NOW,
                expires_at=NOW + dt.timedelta(days=30),
                status=InboundStatus.held,
                raw_ciphertext=b"fictional-staging-ciphertext",
                raw_storage_backend="db",
            )
        )
        doc_id = None
        if file_document:
            doc_id = uuid.uuid4()
            async with open_family_cipher(
                session, family_id, Principal.worker("fixture"), reason="fictional filed Email"
            ) as cipher:
                session.add(
                    Document(
                        id=doc_id,
                        family_id=family_id,
                        member_id=uuid.UUID(str(member_id)),
                        filename="email-2026-10-19.eml",
                        content_type="message/rfc822",
                        document_type=DocumentType.email,
                        size_bytes=len(DOC_BYTES),
                        content_ciphertext=cipher.encrypt(
                            DOC_BYTES, context=field_aad("document", doc_id, "content_ciphertext")
                        ),
                        parse_status=ParseStatus.parsed,
                        scan_status=ScanStatus.not_scanned,
                    )
                )
        await session.commit()
        return user, format_address("fictional", capability, get_settings()), doc_id


def assert_no_authority_bytes(payload):
    if isinstance(payload, str):
        payload = payload.encode()
    for sentinel in SENTINELS:
        assert sentinel.encode() not in payload
    for name in (
        "processor_consent_version",
        "processor_consented_at",
        "processor_policy_digest",
        "token_wrapped",
    ):
        assert name.encode() not in payload


async def assert_restore_has_no_inbound_authority(session, user, old_address):
    from app.api.inbound_address import _out
    from app.services.inbound_mail.receive import receive_message

    assert await session.scalar(select(func.count()).select_from(InboundAddress)) == 0
    assert (await _out(session, user)).address is None
    result = await receive_message(
        session,
        None,
        b"Subject: fictional\r\n\r\nFictional",
        [old_address],
        InboundVia.cli,
        now=NOW,
    )
    assert result.accepted == 0 and result.dropped == 1
