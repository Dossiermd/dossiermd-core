"""The names on a person link, for families that hold their own keys.

Such a family's names open only with its own keys, so the other family could not see who a link
is about. When a person is offered or confirmed, that person's name is sealed once to the other
family's public vault key, on the link itself. It is written once and never follows a rename: the
name someone confirmed stays the name they see.
"""

from __future__ import annotations

import logging
import unicodedata

from cryptography.exceptions import InvalidTag
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit import ActorType
from app.models.family import FamilyMember
from app.models.family_key import FamilyKey
from app.models.member_link import MemberLink
from app.security.boundary import (
    CUSTODY_TNO_V3,
    open_family_cipher,
    open_public_family_cipher,
)
from app.security.envelope import FamilyCipher
from app.security.principal import Principal
from app.services.members import readable_name

logger = logging.getLogger(__name__)

# Marks that reorder text on screen, so a name could read as another one.
_REORDERING = frozenset({"LRE", "RLE", "LRO", "RLO", "PDF", "LRI", "RLI", "FSI", "PDI"})
# Letters and symbols that draw nothing: the Hangul fillers, the empty Braille cell and the
# musical null notehead.
_BLANK = frozenset("\u115f\u1160\u3164\uffa0\u2800\U0001d159")


def shown_name(name: str) -> str:
    """The name without control and text-reordering characters; "" when nothing in it shows."""
    kept = "".join(
        c
        for c in name
        if unicodedata.category(c) != "Cc" and unicodedata.bidirectional(c) not in _REORDERING
    ).strip()
    # Joiners and accents stay inside a real name, but a name of only such marks would look blank.
    shows = any(unicodedata.category(c)[0] not in "CZM" and c not in _BLANK for c in kept)
    return kept if shows else ""


async def seal_link_name(
    session: AsyncSession, link: MemberLink, member: FamilyMember, name: str
) -> bool:
    """Put ``member``'s name on the link for the other family. The caller holds both families'
    locks. False when that family's allowance for unread one-way writes is used up: nothing is
    written then, and the 428 stays here, because it names a family the caller has no keys for."""
    if not member.display_name_ciphertext:
        return True  # stored in clear: read from the person's own row
    column = "a_name_ciphertext" if member.family_id == link.a_family_id else "b_name_ciphertext"
    reader = link.other_family(member.family_id)
    custody = await session.scalar(
        select(FamilyKey.custody_mode).where(FamilyKey.family_id == reader)
    )
    text, context = shown_name(name), link.aad_context(column)
    if custody != CUSTODY_TNO_V3:
        async with open_family_cipher(
            session,
            reader,
            Principal(ActorType.system, "member-link"),
            reason="seal a linked person's name",
        ) as cipher:
            setattr(link, column, cipher.encrypt_str(text, context=context))
        return True
    try:
        async with open_public_family_cipher(session, reader, outsider=True) as sealer:
            setattr(link, column, sealer.encrypt_str(text, context=context))
    except HTTPException as exc:
        if exc.status_code != 428:
            raise
        return False
    return True


def open_link_name(
    cipher: FamilyCipher | None, link: MemberLink, member: FamilyMember | None
) -> str | None:
    """The other family's person's name with the reading family's cipher, or None when it can't
    be read. A name still in a one-way batch raises the usual 428, so the device sends its key."""
    if member is None:
        return None
    if (clear := readable_name(member)) is not None:
        return shown_name(clear) or None
    column = "a_name_ciphertext" if member.family_id == link.a_family_id else "b_name_ciphertext"
    blob = getattr(link, column)
    if blob is None or cipher is None:
        return None
    try:
        return cipher.decrypt_str(blob, context=link.aad_context(column)) or None
    except (InvalidTag, KeyError):
        logger.warning("a linked person's name could not be opened: link=%s", link.id)
        return None


def forget_link_names(link: MemberLink) -> None:
    """A link that ended keeps no names."""
    link.a_name_ciphertext = None
    link.b_name_ciphertext = None
