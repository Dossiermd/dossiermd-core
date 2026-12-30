"""AI assistant — ask questions about your own records (local RAG), with persisted,
device-synced conversations.

Flow: index the records added or edited since the last question, retrieve the most relevant
chunks from the family's encrypted vector store (audited, Tier-2 excluded), then ask the
swappable AI microservice (ai/) for a grounded answer over *only* those chunks. If the service
has no model, or can't be reached, the answer is put together from the matching records instead
(``rag/excerpts.py``) — so the feature works with zero model setup.

Conversations are stored as `AssistantThread` + `AssistantMessage` (title + message content +
citations are Tier-1, encrypted under the family DEK), so chat history follows the user across
web + Android instead of living in volatile client state. A thread can be scoped to one
`member_id`, which narrows retrieval to that person's data.

PHI boundary: retrieval decrypts inside the crypto boundary; the sidecar and any console-saved
forwarding target are classified before context is sent. External hosts require
DM_AI_EXTERNAL_ENABLED and a fixed disclosure audit. Sidecar env defaults are deployer-trusted.
"""

from __future__ import annotations

import asyncio
import datetime
import json
import logging
import time
import urllib.parse
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import httpx
from cryptography.exceptions import InvalidTag
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.background import BackgroundTask

from app import db
from app.audit.log import record_audit
from app.config import get_settings
from app.db import get_session
from app.deps import (
    CurrentUser,
    get_current_user,
    get_redis,
    refresh_current_user,
    require_flag,
)
from app.models.assistant import AssistantMessage, AssistantThread
from app.models.audit import ActorType, AuditAction
from app.models.family import FamilyMember
from app.models.family_key import FamilyKey
from app.models.user import User
from app.observability.metrics import METRICS
from app.rag.excerpts import MODEL_DID_NOT_ANSWER, MODEL_STOPPED, excerpt_answer
from app.rag.indexer import refresh_records
from app.rag.retrieval import (
    PreparedRetrievalQuery,
    RetrievedChunk,
    prepare_retrieval_query,
    retrieve_prepared,
)
from app.rag.structured import gather_structured_context
from app.realtime import publish_change
from app.schemas import RenderPreferencesOut
from app.security.boundary import open_family_cipher, validate_family_cipher
from app.security.envelope import FamilyCipher
from app.security.grant_context import peek_vault_bundle_for_family
from app.security.kms import KMSBusy
from app.security.locks import acquire_family_crypto_lock, acquire_family_crypto_read_lock
from app.security.principal import Principal
from app.security.tno_metadata import hydrate_member_names_with_cipher
from app.services.ai_egress import ai_service_client, egress_verdict, validate_ai_base_url
from app.services.assistant_threads import (
    UNAVAILABLE_MESSAGE,
    list_author_threads,
    load_author_thread,
    lock_assistant_access,
    record_thread_dependencies,
    selected_subjects,
    unavailable,
)
from app.services.feature_flags import PolicyAction
from app.services.instance_settings import get_ai_chat_config
from app.services.key_change import queue_reindex, reindex_ticket_for
from app.services.measurement import require_keys_to_replace
from app.services.members import get_member
from app.services.ratelimit import ai_rate_limit
from app.services.render_preferences import render_dates, render_preferences_for_user

router = APIRouter(prefix="/families/{family_id}/assistant", tags=["assistant"])
logger = logging.getLogger(__name__)

#: How ai/main.py's /chat and /chat/stream say that no model is set up there.
NO_CHAT_MODEL_STATUS = 409


class ChatMessage(BaseModel):
    role: str  # "user" | "assistant"
    content: str = Field(max_length=8000)


class Citation(BaseModel):
    source: str
    kind: str  # "record" | "document"
    source_id: uuid.UUID


class AssistantRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    # Compatibility field: authorized threads use only stored, provenance-checked history.
    history: list[ChatMessage] = Field(
        default=[],
        max_length=50,
        description=(
            "Nonempty history without an authorized thread_id is refused with 409 "
            "conversation_history_unavailable. With thread_id, caller history is ignored."
        ),
    )
    thread_id: uuid.UUID | None = None
    member_id: uuid.UUID | None = None


class AssistantResponse(BaseModel):
    answer: str
    citations: list[Citation]
    used_context: bool
    thread_id: uuid.UUID


class MessageOut(BaseModel):
    id: uuid.UUID
    role: str
    content: str
    citations: list[Citation] = []
    sent_at: datetime.datetime


class ThreadSummary(BaseModel):
    id: uuid.UUID
    title: str
    member_id: uuid.UUID | None
    member_name: str | None = None
    message_count: int
    updated_at: datetime.datetime


class ThreadDetail(BaseModel):
    id: uuid.UUID
    title: str
    member_id: uuid.UUID | None
    member_name: str | None = None
    messages: list[MessageOut]


class ThreadCreate(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    member_id: uuid.UUID | None = None


class ThreadRename(BaseModel):
    title: str = Field(min_length=1, max_length=200)


class _Excerpts:
    """The answer for this question without a model, and the chunks the answer in hand cites:
    all that were retrieved, or only the quoted ones once the excerpts are used."""

    def __init__(
        self, question: str, chunks: list[RetrievedChunk], user: User, *, own_lists: bool
    ) -> None:
        self.cited = chunks
        self._question = question
        self._chunks = chunks
        self._own_lists = own_lists
        self.preferences = render_preferences_for_user(user)

    def answer(self) -> str:
        """The normal answer where no model is set up."""
        text, self.cited = excerpt_answer(
            self._question, self._chunks, self.preferences, own_lists=self._own_lists
        )
        return text

    def fallback(self, *, model_failed: bool) -> str:
        """The answer when the sidecar gave none, counted so the operator can see it.
        ``model_failed``: a model is known to be set up, so the person is told as well."""
        METRICS.incr("assistant_fallback_total")
        return f"{MODEL_DID_NOT_ANSWER}\n\n{self.answer()}" if model_failed else self.answer()


#: Nobody answered, so whether the sidecar has a model of its own is unknown. A slow answer is
#: not among these: without a model the sidecar says so at once.
_NOT_REACHED = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)


async def _excerpts(
    session: AsyncSession,
    family_id: uuid.UUID,
    tid: uuid.UUID,
    question: str,
    chunks: list[RetrievedChunk],
    user: User,
) -> _Excerpts:
    subject = await session.scalar(
        select(AssistantThread.member_id).where(AssistantThread.id == tid)
    )
    people: int | None = 1
    if subject is None:
        people = await session.scalar(
            select(func.count())
            .select_from(FamilyMember)
            .where(FamilyMember.family_id == family_id)
        )
    await session.commit()  # nothing stays open while a model writes
    return _Excerpts(question, chunks, user, own_lists=(people or 0) > 1)


def _model_chosen(ai_config: dict[str, str | None]) -> bool:
    """An operator picked a model in the console. Unset, the sidecar's own setting decides."""
    return ai_config.get("provider") not in (None, "", "extractive")


@dataclass(frozen=True)
class _Allowed:
    """A permitted AI call. ``pinned`` are the provider addresses the gate classified as
    internal; the sidecar connects only to them, so a DNS answer that changes after the check
    cannot send the context elsewhere. Empty: no override, or an external host
    the deployment allows."""

    pinned: tuple[str, ...] = ()


async def _allow_ai_chat(
    ai_config: dict[str, str | None],
    session: AsyncSession,
    family_id: uuid.UUID,
    principal: Principal,
) -> _Allowed | None:
    """Guard the sidecar and saved forwarding host; audit disclosures before the HTTP call."""
    settings = get_settings()
    try:
        service_url = validate_ai_base_url(settings.ai_service_url)
        base_url = validate_ai_base_url(ai_config.get("base_url") or "")
    except ValueError:
        logger.warning("Assistant AI call refused: invalid target URL")
        return None
    external_hosts: set[str] = set()
    service_verdict = await egress_verdict(service_url)
    if service_verdict.blocked:
        logger.warning("Assistant AI call refused: the AI service address cannot be used")
        return None
    if service_verdict.external:
        external_hosts.add(urllib.parse.urlsplit(service_url).hostname or "unknown")
    pinned: tuple[str, ...] = ()
    # Without an override, the sidecar uses its deployer-trusted env default.
    if ai_config.get("provider") != "extractive" and base_url:
        verdict = await egress_verdict(base_url)  # resolved once, then pinned
        if verdict.blocked:
            logger.warning("Assistant AI call refused: the provider address cannot be used")
            return None
        if verdict.external:
            external_hosts.add(urllib.parse.urlsplit(base_url).hostname or "unknown")
        pinned = verdict.addresses
    if external_hosts and not settings.ai_external_enabled:
        logger.warning("Assistant AI call refused: external AI is disabled")
        return None
    for _host in sorted(external_hosts):
        await record_audit(
            session,
            actor_type=principal.actor_type,
            actor_id=principal.actor_id,
            action=AuditAction.rag_query,
            family_id=family_id,
            reason="external_ai_disclosure",
        )
    if external_hosts:
        await session.commit()
    return _Allowed(pinned)


async def _ai_chat(
    question: str,
    chunks: list[RetrievedChunk],
    history: list[ChatMessage],
    ai_config: dict[str, str | None],
    *,
    session: AsyncSession,
    family_id: uuid.UUID,
    principal: Principal,
    excerpts: _Excerpts,
    authorize: Callable[[], Awaitable[None]] | None = None,
) -> str:
    settings = get_settings()
    METRICS.incr("assistant_chat_total")
    if not settings.ai_service_url or ai_config.get("provider") == "extractive":
        return excerpts.answer()
    allowed = await _allow_ai_chat(ai_config, session, family_id, principal)
    if allowed is None:
        return excerpts.fallback(model_failed=_model_chosen(ai_config))
    if authorize is not None:
        await authorize()
    payload = _ai_payload(question, chunks, history, ai_config, pinned=allowed.pinned)
    t0 = time.perf_counter()
    client = await ai_service_client(settings.ai_request_timeout)
    if client is None:
        return excerpts.fallback(model_failed=_model_chosen(ai_config))
    try:
        async with client:
            resp = await client.post(f"{settings.ai_service_url.rstrip('/')}/chat", json=payload)
            if resp.status_code == NO_CHAT_MODEL_STATUS:
                return excerpts.answer()
            resp.raise_for_status()
            answer = resp.json()["answer"]
        METRICS.observe("assistant_latency_ms", (time.perf_counter() - t0) * 1000)
        return answer
    except _NOT_REACHED:
        return excerpts.fallback(model_failed=_model_chosen(ai_config))
    except Exception:  # noqa: BLE001 — degrade to excerpts rather than 5xx the user
        # The failure is counted, so the operator can SEE silent degradation (an unawaited
        # bug once kept this path failing unnoticed).
        return excerpts.fallback(model_failed=True)


def _ai_payload(
    question: str,
    chunks: list[RetrievedChunk],
    history: list[ChatMessage],
    ai_config: dict[str, str | None],
    *,
    pinned: tuple[str, ...] = (),
) -> dict:
    return {
        "question": question,
        "context": [
            {"text": c.text, "source": f"[{i}] {c.source}"} for i, c in enumerate(chunks, 1)
        ],
        "history": [m.model_dump() for m in history][-6:],
        "provider": ai_config.get("provider"),
        "base_url": ai_config.get("base_url") or None,
        # The addresses the egress gate checked: the sidecar connects only to these.
        "pinned_addresses": list(pinned) or None,
        "model": ai_config.get("model") or None,
        # Cap the generated answer so a runaway/very-long completion can't burn unbounded cost.
        "max_tokens": get_settings().ai_max_tokens,
    }


async def _stream_answer(
    question: str,
    chunks: list[RetrievedChunk],
    history: list[ChatMessage],
    ai_config: dict[str, str | None],
    *,
    session: AsyncSession,
    family_id: uuid.UUID,
    principal: Principal,
    excerpts: _Excerpts,
    authorize: Callable[[], Awaitable[None]] | None = None,
) -> AsyncIterator[str]:
    """Yield the answer as text deltas. Falls back to the excerpts in one piece when there is no
    model, or it is unreachable or returns nothing — so streaming always produces an answer."""
    settings = get_settings()
    METRICS.incr("assistant_chat_total")
    if not settings.ai_service_url or ai_config.get("provider") == "extractive":
        yield excerpts.answer()
        return
    allowed = await _allow_ai_chat(ai_config, session, family_id, principal)
    if allowed is None:
        yield excerpts.fallback(model_failed=_model_chosen(ai_config))
        return
    if authorize is not None:
        await authorize()
    url = f"{settings.ai_service_url.rstrip('/')}/chat/stream"
    payload = _ai_payload(question, chunks, history, ai_config, pinned=allowed.pinned)
    t0 = time.perf_counter()
    client = await ai_service_client(120.0)
    if client is None:
        yield excerpts.fallback(model_failed=_model_chosen(ai_config))
        return
    got = False
    try:
        async with client:
            async with client.stream("POST", url, json=payload) as resp:
                if resp.status_code == NO_CHAT_MODEL_STATUS:
                    yield excerpts.answer()
                    return
                resp.raise_for_status()
                async for text in resp.aiter_text():
                    if text:
                        got = True
                        yield text
        if not got:
            yield excerpts.fallback(model_failed=True)
        else:
            METRICS.observe("assistant_latency_ms", (time.perf_counter() - t0) * 1000)
    except Exception as exc:  # noqa: BLE001 — degrade to excerpts rather than break the stream
        if got:
            METRICS.incr("assistant_fallback_total")
            yield f"\n\n{MODEL_STOPPED}"
            return
        yield excerpts.fallback(
            model_failed=not isinstance(exc, _NOT_REACHED) or _model_chosen(ai_config)
        )


class AssistantStatus(BaseModel):
    configured: bool  # an AI service URL is set
    reachable: bool  # the AI service answered /health
    chat_provider: str  # effective provider (admin override or service default), or "extractive"
    embed_model: str | None = None


@router.get("/status", response_model=AssistantStatus)
async def status_(
    family_id: uuid.UUID,
    _flag: CurrentUser = Depends(require_flag("assistant")),
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> AssistantStatus:
    await _locked_access(session, family_id, current, write=False)
    settings = get_settings()
    cfg = await get_ai_chat_config(session)
    if not settings.ai_service_url:
        return AssistantStatus(configured=False, reachable=False, chat_provider="extractive")
    await session.commit()  # health I/O owns no family lock or pooled transaction
    # The same pinned, egress-checked client the chat itself uses: a sidecar that nothing may
    # be sent to is not reachable for this page either.
    client = await ai_service_client(5)
    try:
        if client is None:
            raise RuntimeError("ai service refused by the egress check")
        async with client:
            resp = await client.get(f"{settings.ai_service_url.rstrip('/')}/health")
            resp.raise_for_status()
            health = resp.json()
        result = AssistantStatus(
            configured=True,
            reachable=True,
            chat_provider=cfg.get("provider") or health.get("chat_provider", "extractive"),
            embed_model=health.get("embed_model"),
        )
    except Exception:  # noqa: BLE001
        result = AssistantStatus(
            configured=True, reachable=False, chat_provider=cfg.get("provider") or "extractive"
        )
    await _locked_access(session, family_id, current, write=False)
    return result


# --- conversation persistence -------------------------------------------------------------


def _citations_json(citations: list[Citation]) -> str:
    return json.dumps(
        [{"source": c.source, "kind": c.kind, "source_id": str(c.source_id)} for c in citations]
    )


def _citations_from_json(raw: str | None) -> list[Citation]:
    if not raw:
        return []
    try:
        return [Citation(**c) for c in json.loads(raw)]
    except Exception:  # noqa: BLE001 — tolerate older/garbled rows rather than 500 the list
        return []


async def _member_name(
    session: AsyncSession, cipher: FamilyCipher, member_id: uuid.UUID | None
) -> str | None:
    if member_id is None:
        return None
    m = await session.get(FamilyMember, member_id)
    if m is None:
        return None
    try:
        hydrate_member_names_with_cipher(cipher, m)
    except InvalidTag:  # a damaged name must not take the conversations with it
        return None
    return m.display_name


async def _validate_member(
    session: AsyncSession, family_id: uuid.UUID, member_id: uuid.UUID | None
) -> None:
    if member_id is None:
        return
    await get_member(session, family_id, member_id, named=False)


@router.get(
    "/threads",
    response_model=list[ThreadSummary],
    responses={404: {"description": "Current family access is unavailable."}},
)
async def list_threads(
    family_id: uuid.UUID,
    _flag: CurrentUser = Depends(require_flag("assistant")),
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> list[ThreadSummary]:
    await _locked_access(session, family_id, current, write=False)
    threads = await list_author_threads(session, family_id=family_id, user_id=current.user_id)
    if not threads:
        return []
    counts: dict[uuid.UUID, int] = dict(
        (
            await session.execute(
                select(AssistantMessage.thread_id, func.count())
                .where(AssistantMessage.thread_id.in_([t.id for t in threads]))
                .group_by(AssistantMessage.thread_id)
            )
        ).all()
    )
    out: list[ThreadSummary] = []
    async with open_family_cipher(
        session, family_id, current.principal, reason="list assistant threads", for_write=False
    ) as cipher:
        names = {
            member_id: await _member_name(session, cipher, member_id)
            for member_id in {t.member_id for t in threads}
        }
        for t in threads:
            # b"" = an untitled thread an older /chat/stream committed before failing.
            title = (
                cipher.decrypt_str(t.title_ciphertext, context=t.aad_context("title_ciphertext"))
                if t.title_ciphertext
                else "New conversation"
            )
            out.append(
                ThreadSummary(
                    id=t.id,
                    title=title,
                    member_id=t.member_id,
                    member_name=names.get(t.member_id),
                    message_count=int(counts.get(t.id, 0)),
                    updated_at=t.updated_at,
                )
            )
    return out


@router.post(
    "/threads",
    response_model=ThreadSummary,
    status_code=status.HTTP_201_CREATED,
    responses={
        404: {"description": "Current family write access or selected person is unavailable."}
    },
)
async def create_thread(
    family_id: uuid.UUID,
    req: ThreadCreate,
    _flag: CurrentUser = Depends(require_flag("assistant", action=PolicyAction("write"))),
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> ThreadSummary:
    await _locked_access(session, family_id, current, write=True)
    await _validate_member(session, family_id, req.member_id)
    thread = AssistantThread(
        family_id=family_id,
        created_by=current.user.id,
        member_id=req.member_id,
        title_ciphertext=b"",
    )
    session.add(thread)
    await session.flush()
    await record_thread_dependencies(
        session,
        thread=thread,
        member_ids=await selected_subjects(session, family_id=family_id, member_id=req.member_id),
        sources=(),
        complete=True,
        initial=True,
    )
    title = (req.title or "New conversation").strip()[:200]
    async with open_family_cipher(
        session, family_id, current.principal, reason="create assistant thread"
    ) as cipher:
        thread.title_ciphertext = cipher.encrypt_str(
            title, context=thread.aad_context("title_ciphertext")
        )
        member_name = await _member_name(session, cipher, thread.member_id)
    await session.commit()
    await session.refresh(thread)  # onupdate expires updated_at; reload before reading it
    await publish_change(redis, family_id, "assistant-threads")
    return ThreadSummary(
        id=thread.id,
        title=title,
        member_id=thread.member_id,
        member_name=member_name,
        message_count=0,
        updated_at=thread.updated_at,
    )


async def _locked_access(
    session: AsyncSession,
    family_id: uuid.UUID,
    current: CurrentUser,
    *,
    write: bool,
    erase: bool = False,
) -> None:
    if write or erase:
        await acquire_family_crypto_lock(session, family_id, blocking=True)
    else:
        await acquire_family_crypto_read_lock(session, family_id)
    await refresh_current_user(session, current)
    await lock_assistant_access(
        session, family_id=family_id, user_id=current.user_id, write=write, erase=erase
    )


async def _load_thread(
    session: AsyncSession,
    family_id: uuid.UUID,
    thread_id: uuid.UUID,
    current: CurrentUser,
    *,
    write: bool = False,
    for_update: bool = False,
    erase: bool = False,
) -> AssistantThread:
    await _locked_access(session, family_id, current, write=write, erase=erase)
    return await load_author_thread(
        session,
        family_id=family_id,
        thread_id=thread_id,
        user_id=current.user_id,
        for_write=write,
        for_update=for_update,
        for_erase=erase,
    )


@router.get(
    "/threads/{thread_id}",
    response_model=ThreadDetail,
    responses={404: {"description": "Author conversation is unavailable."}},
)
async def get_thread(
    family_id: uuid.UUID,
    thread_id: uuid.UUID,
    _flag: CurrentUser = Depends(require_flag("assistant")),
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> ThreadDetail:
    thread = await _load_thread(session, family_id, thread_id, current)
    rows = (
        (
            await session.execute(
                select(AssistantMessage)
                .where(AssistantMessage.thread_id == thread_id)
                .order_by(AssistantMessage.position)
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .all()
    )
    messages: list[MessageOut] = []
    async with open_family_cipher(
        session, family_id, current.principal, reason="read assistant thread", for_write=False
    ) as cipher:
        member_name = await _member_name(session, cipher, thread.member_id)
        title = (
            cipher.decrypt_str(
                thread.title_ciphertext, context=thread.aad_context("title_ciphertext")
            )
            if thread.title_ciphertext
            else "New conversation"
        )
        for m in rows:
            content = cipher.decrypt_str(
                m.content_ciphertext, context=m.aad_context("content_ciphertext")
            )
            cites_raw = (
                cipher.decrypt_str(
                    m.citations_ciphertext, context=m.aad_context("citations_ciphertext")
                )
                if m.citations_ciphertext
                else None
            )
            messages.append(
                MessageOut(
                    id=m.id,
                    role=m.role,
                    content=content,
                    citations=_citations_from_json(cites_raw),
                    sent_at=m.sent_at,
                )
            )
    return ThreadDetail(
        id=thread.id,
        title=title,
        member_id=thread.member_id,
        member_name=member_name,
        messages=messages,
    )


@router.patch(
    "/threads/{thread_id}",
    response_model=ThreadSummary,
    responses={404: {"description": "Author conversation or current write access is unavailable."}},
)
async def rename_thread(
    family_id: uuid.UUID,
    thread_id: uuid.UUID,
    req: ThreadRename,
    _flag: CurrentUser = Depends(require_flag("assistant", action=PolicyAction("write"))),
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> ThreadSummary:
    thread = await _load_thread(session, family_id, thread_id, current, write=True, for_update=True)
    title = req.title.strip()[:200]
    async with open_family_cipher(
        session, family_id, current.principal, reason="rename assistant thread"
    ) as cipher:
        thread.title_ciphertext = cipher.encrypt_str(
            title, context=thread.aad_context("title_ciphertext")
        )
        member_name = await _member_name(session, cipher, thread.member_id)
    count = int(
        (
            await session.execute(
                select(func.count()).where(AssistantMessage.thread_id == thread_id)
            )
        ).scalar()
        or 0
    )
    await session.commit()
    await session.refresh(thread)  # onupdate expires updated_at; reload before reading it
    await publish_change(redis, family_id, "assistant-threads")
    return ThreadSummary(
        id=thread.id,
        title=title,
        member_id=thread.member_id,
        member_name=member_name,
        message_count=count,
        updated_at=thread.updated_at,
    )


@router.delete(
    "/threads/{thread_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={404: {"description": "Author conversation or current write access is unavailable."}},
)
async def delete_thread(
    family_id: uuid.UUID,
    thread_id: uuid.UUID,
    _flag: CurrentUser = Depends(require_flag("assistant", action=PolicyAction("erase"))),
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> None:
    thread = await _load_thread(
        session, family_id, thread_id, current, write=True, for_update=True, erase=True
    )
    # Without this family's keys a stored row is never deleted (428 ``vault_locked``). Checked
    # after the access check: this route takes any login, which must not learn the custody mode.
    await require_keys_to_replace(session, family_id)
    await session.delete(thread)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.assistant_thread_delete,
        family_id=family_id,
        resource=str(thread_id),
    )
    await session.commit()
    await publish_change(redis, family_id, "assistant-threads")


# --- chat (shared between the buffered and streaming endpoints) ----------------------------


async def _chat_preflight(
    session: AsyncSession, family_id: uuid.UUID, current: CurrentUser, req: AssistantRequest
) -> None:
    await _locked_access(session, family_id, current, write=True)
    if req.thread_id is None and req.history:
        raise HTTPException(
            409, {"code": "conversation_history_unavailable", "message": UNAVAILABLE_MESSAGE}
        )
    if req.thread_id is not None:
        try:
            await _load_thread(session, family_id, req.thread_id, current, write=True)
        except HTTPException as exc:
            if exc.status_code == 404 and req.history:
                raise HTTPException(
                    409,
                    {"code": "conversation_history_unavailable", "message": UNAVAILABLE_MESSAGE},
                ) from None
            raise
    await _validate_member(session, family_id, req.member_id)


async def _resolve_chat_thread(
    session: AsyncSession, family_id: uuid.UUID, current: CurrentUser, req: AssistantRequest
) -> AssistantThread:
    await _chat_preflight(session, family_id, current, req)
    if req.thread_id is not None:
        return await _load_thread(
            session, family_id, req.thread_id, current, write=True, for_update=True
        )
    thread = AssistantThread(
        family_id=family_id,
        created_by=current.user_id,
        member_id=req.member_id,
        title_ciphertext=b"",
    )
    session.add(thread)
    await session.flush()
    await record_thread_dependencies(
        session,
        thread=thread,
        member_ids=await selected_subjects(session, family_id=family_id, member_id=req.member_id),
        sources=(),
        complete=True,
        initial=True,
    )
    return thread


async def _prior_messages(session: AsyncSession, thread_id: uuid.UUID) -> list[AssistantMessage]:
    return list(
        (
            await session.execute(
                select(AssistantMessage)
                .where(AssistantMessage.thread_id == thread_id)
                .order_by(AssistantMessage.position)
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .all()
    )


def _dedupe_citations(
    chunks: list[RetrievedChunk], preferences: RenderPreferencesOut
) -> list[Citation]:
    """One citation per source (a record/doc can contribute several chunks)."""
    seen: set[tuple[str, str]] = set()
    out: list[Citation] = []
    for c in chunks:
        key = (c.kind, str(c.source_id))
        if key in seen:
            continue
        seen.add(key)
        out.append(
            Citation(source=render_dates(c.source, preferences), kind=c.kind, source_id=c.source_id)
        )
    return out


def _decrypt_history(cipher: FamilyCipher, prior: list[AssistantMessage]) -> list[ChatMessage]:
    return [
        ChatMessage(
            role=m.role,
            content=cipher.decrypt_str(
                m.content_ciphertext, context=m.aad_context("content_ciphertext")
            ),
        )
        for m in prior
    ]


async def _persist_exchange(
    session: AsyncSession,
    cipher: FamilyCipher,
    thread: AssistantThread,
    next_position: int,
    question: str,
    answer: str,
    citations: list[Citation],
    *,
    name_thread: bool,
) -> None:
    """Encrypt + store the question and answer; title the thread on its first turn."""
    validate_family_cipher(session, thread.family_id, cipher)
    now = datetime.datetime.now(tz=datetime.UTC)
    user_msg = AssistantMessage(
        id=uuid.uuid4(),
        thread_id=thread.id,
        role="user",
        position=next_position,
        sent_at=now,
        content_ciphertext=b"",
    )
    session.add(user_msg)
    user_msg.content_ciphertext = cipher.encrypt_str(
        question, context=user_msg.aad_context("content_ciphertext")
    )

    asst_msg = AssistantMessage(
        id=uuid.uuid4(),
        thread_id=thread.id,
        role="assistant",
        position=next_position + 1,
        sent_at=now,
        content_ciphertext=b"",
    )
    session.add(asst_msg)
    asst_msg.content_ciphertext = cipher.encrypt_str(
        answer, context=asst_msg.aad_context("content_ciphertext")
    )
    if citations:
        asst_msg.citations_ciphertext = cipher.encrypt_str(
            _citations_json(citations), context=asst_msg.aad_context("citations_ciphertext")
        )
    if name_thread:
        derived = question.strip().replace("\n", " ")[:80]
        thread.title_ciphertext = cipher.encrypt_str(
            derived, context=thread.aad_context("title_ciphertext")
        )
    thread.updated_at = now


async def _prepare_exchange(
    session: AsyncSession,
    family_id: uuid.UUID,
    current: CurrentUser,
    req: AssistantRequest,
    thread: AssistantThread,
    query: PreparedRetrievalQuery | None,
) -> tuple[list[RetrievedChunk], list[ChatMessage], dict[str, str | None]]:
    tid = thread.id

    thread = await _load_thread(session, family_id, tid, current, write=True)
    structured = await gather_structured_context(
        session, family_id, current.principal, user_id=current.user_id, member_id=thread.member_id
    )
    vector = await retrieve_prepared(
        session, family_id, query, current.principal, limit=6, member_id=thread.member_id
    )
    chunks = structured + vector
    # Display citations cannot prove provenance. Every production adapter supplies true IDs.
    complete = all(chunk.sources and chunk.subject_member_ids for chunk in chunks)
    sources = tuple(dict.fromkeys(ref for chunk in chunks for ref in chunk.sources))
    subjects = frozenset(mid for chunk in chunks for mid in chunk.subject_member_ids)
    thread = await _load_thread(session, family_id, tid, current, write=True, for_update=True)
    subjects |= await selected_subjects(session, family_id=family_id, member_id=thread.member_id)
    await record_thread_dependencies(
        session, thread=thread, member_ids=subjects, sources=sources, complete=complete
    )
    if not complete:
        await session.commit()
        raise unavailable()
    prior = await _prior_messages(session, tid)
    config = await get_ai_chat_config(session)
    async with open_family_cipher(
        session, family_id, current.principal, reason="assistant chat history", for_write=False
    ) as cipher:
        history = _decrypt_history(cipher, prior)
    await session.commit()  # full dependency union durable before generation; DEK/locks closed
    return chunks, history, config


async def _release_check(
    session: AsyncSession,
    family_id: uuid.UUID,
    tid: uuid.UUID,
    current: CurrentUser,
) -> None:
    await _load_thread(session, family_id, tid, current, write=True)
    await session.commit()


async def _finish_exchange(
    session: AsyncSession,
    family_id: uuid.UUID,
    tid: uuid.UUID,
    current: CurrentUser,
    req: AssistantRequest,
    answer: str,
    citations: list[Citation],
) -> None:
    thread = await _load_thread(session, family_id, tid, current, write=True, for_update=True)
    prior = await _prior_messages(session, tid)
    next_position = prior[-1].position + 1 if prior else 0
    async with open_family_cipher(
        session, family_id, current.principal, reason="assistant chat"
    ) as cipher:
        await _persist_exchange(
            session,
            cipher,
            thread,
            next_position,
            req.question,
            answer,
            citations,
            name_thread=not prior,
        )
    await session.commit()


async def _discard_reservation(
    family_id: uuid.UUID,
    tid: uuid.UUID,
    user_id: uuid.UUID,
) -> None:
    # Only this request's minted ID can be cleaned up, and never a successful later exchange.
    from sqlalchemy import delete, exists

    async with db.SessionLocal() as session:
        await acquire_family_crypto_lock(session, family_id, blocking=True)
        await session.execute(
            delete(AssistantThread).where(
                AssistantThread.id == tid,
                AssistantThread.family_id == family_id,
                AssistantThread.created_by == user_id,
                ~exists(select(AssistantMessage.id).where(AssistantMessage.thread_id == tid)),
            )
        )
        await session.commit()


_CHAT_RESPONSES: dict[int | str, dict[str, Any]] = {
    404: {"description": "Conversation unavailable or current family authority denied."},
    409: {"description": "Caller-provided conversation history has unknown provenance."},
}


async def _index_changed_records(session: AsyncSession, family_id: uuid.UUID, redis: Any) -> None:
    """Put what was just added or edited into this answer; a job with this request's keys
    indexes whatever is too much for one question."""
    if not await refresh_records(session, family_id) or redis is None:
        return
    bundle = peek_vault_bundle_for_family(family_id)
    if bundle is None:
        return
    try:
        # A key change that committed meanwhile queued its own job: leave its ticket in place.
        epoch = await session.scalar(
            select(FamilyKey.key_epoch).where(FamilyKey.family_id == family_id)
        )
        await session.commit()
        if epoch != bundle.key_epoch:
            return
        ticket = await reindex_ticket_for(bundle)
    finally:
        bundle.zeroize()
    if ticket is not None:
        await queue_reindex(redis, family_id, ticket)


@router.post("/chat", response_model=AssistantResponse, responses=_CHAT_RESPONSES)
async def chat(
    family_id: uuid.UUID,
    req: AssistantRequest,
    _flag: CurrentUser = Depends(require_flag("assistant", action=PolicyAction("write"))),
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> AssistantResponse:
    await _chat_preflight(session, family_id, current, req)
    await ai_rate_limit(redis, current.user_id)
    await session.commit()
    await _index_changed_records(session, family_id, redis)
    query = await prepare_retrieval_query(req.question)
    thread = await _resolve_chat_thread(session, family_id, current, req)
    tid = thread.id
    completed = False
    try:
        chunks, history, config = await _prepare_exchange(
            session, family_id, current, req, thread, query
        )
        await _release_check(session, family_id, tid, current)
        excerpts = await _excerpts(session, family_id, tid, req.question, chunks, current.user)
        answer = await _ai_chat(
            req.question,
            chunks,
            history,
            config,
            session=session,
            family_id=family_id,
            principal=current.principal,
            excerpts=excerpts,
            authorize=lambda: _release_check(session, family_id, tid, current),
        )
        citations = _dedupe_citations(excerpts.cited, excerpts.preferences)
        await _finish_exchange(session, family_id, tid, current, req, answer, citations)
        completed = True
        await publish_change(redis, family_id, "assistant-threads")
        await _release_check(session, family_id, tid, current)
        return AssistantResponse(
            answer=answer, citations=citations, used_context=bool(chunks), thread_id=tid
        )
    finally:
        await session.rollback()
        if req.thread_id is None and not completed:
            await asyncio.shield(_discard_reservation(family_id, tid, current.user_id))


def _sse(obj: dict[str, Any]) -> str:
    return f"data: {json.dumps(obj)}\n\n"


@router.post("/chat/stream", responses=_CHAT_RESPONSES)
async def chat_stream(
    family_id: uuid.UUID,
    req: AssistantRequest,
    _flag: CurrentUser = Depends(require_flag("assistant", action=PolicyAction("write"))),
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> StreamingResponse:
    await _chat_preflight(session, family_id, current, req)
    await ai_rate_limit(redis, current.user_id)
    await _chat_preflight(session, family_id, current, req)
    await session.commit()
    await _index_changed_records(session, family_id, redis)
    query = await prepare_retrieval_query(req.question)
    state: dict[str, Any] = {"tid": None, "completed": False}

    async def discard() -> None:
        tid = state["tid"]
        if tid is not None and req.thread_id is None and not state["completed"]:
            await asyncio.shield(_discard_reservation(family_id, tid, current.user_id))

    # The first context/history phase (every initial key unwrap) runs BEFORE the
    # stream sends its headers, in its own short session that commits and closes — so a
    # key-service refusal is the ordinary JSON 503 with Retry-After, and no cipher or
    # transaction is held across model streaming. A conversation 404/409 or another failure
    # keeps its existing in-stream event.
    failure: Exception | None = None
    prepared: tuple[list[RetrievedChunk], list[ChatMessage], dict[str, str | None]] | None = None
    async with db.request_session() as prep_session:
        try:
            thread = await _resolve_chat_thread(prep_session, family_id, current, req)
            state["tid"] = thread.id
            prepared = await _prepare_exchange(prep_session, family_id, current, req, thread, query)
            await _release_check(prep_session, family_id, thread.id, current)
        except KMSBusy:
            await prep_session.rollback()
            await discard()
            raise
        except HTTPException as exc:
            if exc.status_code not in (404, 409):
                await prep_session.rollback()
                await discard()
                raise
            failure = exc
        except Exception as exc:  # noqa: BLE001 — reported in-stream, sanitized, below
            failure = exc
        finally:
            await prep_session.rollback()

    async def gen() -> AsyncIterator[str]:
        try:
            if failure is not None:
                raise failure
            assert prepared is not None  # noqa: S101 - set whenever no failure was recorded
            chunks, history, config = prepared
            tid = state["tid"]
            async with db.request_session() as stream_session:
                try:
                    parts = []
                    excerpts = await _excerpts(
                        stream_session, family_id, tid, req.question, chunks, current.user
                    )
                    async for delta in _stream_answer(
                        req.question,
                        chunks,
                        history,
                        config,
                        session=stream_session,
                        family_id=family_id,
                        principal=current.principal,
                        excerpts=excerpts,
                        authorize=lambda: _release_check(stream_session, family_id, tid, current),
                    ):
                        await _release_check(stream_session, family_id, tid, current)
                        parts.append(delta)
                        yield _sse({"type": "token", "text": delta})
                    answer = "".join(parts)
                    citations = _dedupe_citations(excerpts.cited, excerpts.preferences)
                    await _finish_exchange(
                        stream_session, family_id, tid, current, req, answer, citations
                    )
                    state["completed"] = True
                    await publish_change(redis, family_id, "assistant-threads")
                    await _release_check(stream_session, family_id, tid, current)
                    yield _sse(
                        {
                            "type": "done",
                            "thread_id": str(tid),
                            "citations": [c.model_dump(mode="json") for c in citations],
                        }
                    )
                finally:
                    await stream_session.rollback()
        except HTTPException as exc:
            # The headers are out, so any other refusal is reported here too: the family changed its
            # keys during the answer, for one, and the exchange can't be saved with the old ones.
            yield _sse(
                {
                    "type": "error",
                    "code": "conversation_unavailable",
                    "message": UNAVAILABLE_MESSAGE,
                }
                if exc.status_code in (404, 409)
                else {"type": "error", "message": "Something went wrong answering that."}
            )
        except KMSBusy as busy:
            # A late refusal (persisting the answer after tokens went out): the exchange rolled
            # back, so no "done" and no saved history; the client keeps its draft.
            yield _sse(
                {
                    "type": "error",
                    "code": "kms_busy",
                    "message": "This is busy.",
                    "retry_after": busy.retry_after_seconds,
                }
            )
        except Exception:  # noqa: BLE001 — sanitized transient provider failure
            yield _sse({"type": "error", "message": "Something went wrong answering that."})
        finally:
            await discard()

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        # A stream that never starts (the client left first) still drops its reservation.
        background=BackgroundTask(discard),
    )
