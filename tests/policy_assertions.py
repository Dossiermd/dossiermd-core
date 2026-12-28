"""Test-local observations at real policy effect seams; never inspect payloads."""

import sys
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import wraps

import httpx

from tests.edition import MODULE_PREFIXES


@dataclass
class EffectCounts:
    boundary_opens: int = 0
    kms_unwraps: int = 0
    vendor_calls: int = 0
    email_sends: int = 0
    forbidden_decrypts: int = 0
    blob_loads: int = 0
    tokens: int = 0
    password_work: int = 0
    mail_bodies: int = 0
    extraction_calls: int = 0
    # Everything opened but a name; a caller that expects none asserts it, ``assert_zero`` doesn't.
    content_decrypts: int = field(default=0, compare=False)

    def assert_zero(self):
        assert self == EffectCounts()


# A name a signed-in person's own request shows. Families that hold their own keys seal it, so
# opening it is a decrypt; it is not the content these tests guard.
_NAME_COLUMNS = (b"filename_ciphertext", b"display_name_ciphertext")


def is_name(context):
    return isinstance(context, bytes) and context.rpartition(b"|")[2] in _NAME_COLUMNS


def row_of(context):
    """The row part (``label:id``) of a column-bound field context (``label:id|column``):
    a forbidden row stays forbidden whichever of its columns a decrypt names."""
    if isinstance(context, bytes) and b"|" in context:
        return context.rsplit(b"|", 1)[0]
    return context


def _names_of(function):
    for name, module in tuple(sys.modules.items()):
        if name.startswith(MODULE_PREFIXES) and module is not None:
            for key, value in tuple(vars(module).items()):
                if value is function:
                    yield module, key


@contextmanager
def _alias_patch(monkeypatch):
    """Patch a function under every name it was imported as. A module first imported while the
    patch is active takes the replacement as its own, so the end gives it the original back."""
    replaced = []

    def aliases(original, replacement):
        for module, key in _names_of(original):
            patch.setattr(module, key, replacement)
        replaced.append((original, replacement))

    try:
        with monkeypatch.context() as patch:
            yield patch, aliases
    finally:
        for original, replacement in reversed(replaced):
            for module, key in _names_of(replacement):
                setattr(module, key, original)


@contextmanager
def no_policy_effects(monkeypatch, *, forbidden_contexts=(), only_when=None):
    """``only_when``: a zero-argument predicate; forbidden decrypts count only while it is true
    (a race test names its operation, so a concurrent writer's own decrypts are not charged)."""
    from app.security import boundary
    from app.security.envelope import FamilyCipher
    from app.security.kms import get_kms
    from app.services import documents, email, share_link

    counts = EffectCounts()
    with _alias_patch(monkeypatch) as (patch, aliases):
        original = boundary.open_family_cipher

        @asynccontextmanager
        async def opened(*args, **kwargs):
            counts.boundary_opens += 1
            async with original(*args, **kwargs) as cipher:
                yield cipher

        aliases(original, opened)
        kms = get_kms()
        # Patch the INSTANCE the boundary calls: an earlier test's monkeypatch of
        # `kms.unwrap_async` leaves the bound method behind as an instance attribute, which would
        # shadow a class-level patch and count nothing.
        unwrap = kms.unwrap_async

        async def unwrapped(*args, **kwargs):
            counts.kms_unwraps += 1
            return await unwrap(*args, **kwargs)

        patch.setattr(kms, "unwrap_async", unwrapped)
        send = httpx.AsyncClient.send

        async def sent(self, request, *args, **kwargs):
            # The in-process HTTP client drives the app; it is not an external effect.
            if not isinstance(self._transport, httpx.ASGITransport):
                counts.vendor_calls += 1
            return await send(self, request, *args, **kwargs)

        patch.setattr(httpx.AsyncClient, "send", sent)
        depth = ContextVar("policy_email_depth", default=0)

        def mail_wrapper(fn):
            @wraps(fn)
            async def mailed(*args, **kwargs):
                if depth.get() == 0:
                    counts.email_sends += 1
                token = depth.set(depth.get() + 1)
                try:
                    return await fn(*args, **kwargs)
                finally:
                    depth.reset(token)

            return mailed

        for fn in (email.send_email, email.send_link_email):
            aliases(fn, mail_wrapper(fn))
        decrypt = FamilyCipher.decrypt

        def decrypted(self, *args, **kwargs):
            context = kwargs.get("context")
            if not is_name(context):
                counts.content_decrypts += 1
            if (
                row_of(context) in forbidden_contexts
                and not is_name(context)
                and (only_when is None or only_when())
            ):
                counts.forbidden_decrypts += 1
            return decrypt(self, *args, **kwargs)

        patch.setattr(FamilyCipher, "decrypt", decrypted)

        def observe_async(fn, field):
            @wraps(fn)
            async def observed(*args, **kwargs):
                setattr(counts, field, getattr(counts, field) + 1)
                return await fn(*args, **kwargs)

            aliases(fn, observed)

        def observe_sync(fn, field):
            @wraps(fn)
            def observed(*args, **kwargs):
                setattr(counts, field, getattr(counts, field) + 1)
                return fn(*args, **kwargs)

            aliases(fn, observed)

        observe_async(documents.load_document_blob, "blob_loads")
        observe_async(email.mark_email_body, "mail_bodies")
        observe_sync(share_link.generate_share_password, "tokens")
        observe_sync(share_link.hash_password, "password_work")
        # Every admitted share/report/intake/schedule hash goes through this lane.
        observe_async(share_link.hash_share_password_async, "password_work")
        observe_sync(share_link.check_share_password, "password_work")
        from app.api import documents as document_api

        # Previews no longer import an extractor; count the service's own one.
        observe_async(documents.extract_text_isolated, "extraction_calls")
        observe_async(document_api.review_candidates_isolated, "extraction_calls")
        observe_sync(document_api.load_llm_candidates, "extraction_calls")
        yield counts


@dataclass
class PhotoEffects:
    effects: EffectCounts
    photo_reads: int = 0
    vision_calls: int = 0

    def assert_zero(self):
        self.effects.assert_zero()
        assert self.photo_reads == 0
        assert self.vision_calls == 0


@contextmanager
def no_photo_policy_effects(monkeypatch):
    from app.services import food_estimate, meal_photo

    with no_policy_effects(monkeypatch) as effects, _alias_patch(monkeypatch) as (_, aliases):
        counts = PhotoEffects(effects)
        read = meal_photo.read_meal_photo
        vision = food_estimate.vision_items

        async def photo_read(*args, **kwargs):
            counts.photo_reads += 1
            return await read(*args, **kwargs)

        async def vision_called(*args, **kwargs):
            counts.vision_calls += 1
            return await vision(*args, **kwargs)

        aliases(read, photo_read)
        aliases(vision, vision_called)
        yield counts


async def key_unwrap_rows(session, *, family_id, actor_id):
    from sqlalchemy import select

    from app.models.audit import AuditAction, AuditLog

    return set(
        (
            await session.execute(
                select(AuditLog.id, AuditLog.reason).where(
                    AuditLog.family_id == family_id,
                    AuditLog.actor_id == str(actor_id),
                    AuditLog.action == AuditAction.key_unwrap,
                )
            )
        ).all()
    )


async def assert_no_new_key_unwrap(session, *, family_id, actor_id, baseline_rows):
    assert await key_unwrap_rows(session, family_id=family_id, actor_id=actor_id) == baseline_rows
