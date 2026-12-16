"""Embedding backends.

Default is a deterministic local stub so the system runs end-to-end with no
model download and no network access — which is exactly the privacy posture we
want by default. Swap in a real *local* model (e.g. sentence-transformers,
llama.cpp embeddings, Ollama) by implementing :class:`Embedder` and wiring it in
``get_embedder``. PHI must not leave the deployment unless
``DM_AI_EXTERNAL_ENABLED`` is explicitly turned on.
"""

from __future__ import annotations

import abc
import asyncio
import hashlib
import logging
import struct
from itertools import batched

from app.config import get_settings
from app.services.ai_egress import _is_external_host, ai_client_for

logger = logging.getLogger(__name__)

#: Texts per call to the ai sidecar's /embed, which refuses more than 256.
EMBED_BATCH = 64

# The stub/default embedder's identifier. Legacy chunks (NULL embedder_id) are treated
# as belonging to the stub space, so retrieval still surfaces pre-versioning data ONLY
# while the active embedder is the stub — see retrieval.py.
STUB_IDENTIFIER = "stub-v1"


class Embedder(abc.ABC):
    @property
    @abc.abstractmethod
    def dim(self) -> int: ...

    @property
    @abc.abstractmethod
    def identifier(self) -> str:
        """Stable id of the model+dimension producing these vectors. Stamped on every
        chunk (Tier-0) so an embedder swap is detectable: vectors from different
        embedders are incomparable, so mixing them silently corrupts retrieval."""
        ...

    @abc.abstractmethod
    def embed(self, text: str) -> list[float]: ...

    def embed_many(self, texts: list[str]) -> list[list[float]]:
        """Embed a batch. Default maps :meth:`embed`; remote backends override to batch."""
        return [self.embed(t) for t in texts]

    # Async variants for callers inside an asyncio/SQLAlchemy context (indexer, retrieval) —
    # a remote backend MUST do its HTTP I/O without blocking the event loop. Defaults are
    # fine for local backends (no I/O).
    async def aembed(self, text: str) -> list[float]:
        return self.embed(text)

    async def aembed_many(self, texts: list[str]) -> list[list[float]]:
        return self.embed_many(texts)


class StubEmbedder(Embedder):
    """Hash-based deterministic pseudo-embedding. NOT semantically meaningful.

    Placeholder so the pipeline is exercisable. Replace before relying on
    retrieval quality.
    """

    def __init__(self, dim: int) -> None:
        self._dim = dim

    @property
    def dim(self) -> int:
        return self._dim

    @property
    def identifier(self) -> str:
        return STUB_IDENTIFIER

    def embed(self, text: str) -> list[float]:
        out: list[float] = []
        counter = 0
        while len(out) < self._dim:
            digest = hashlib.sha256(f"{counter}:{text}".encode()).digest()
            for i in range(0, len(digest) - 3, 4):
                if len(out) >= self._dim:
                    break
                (raw,) = struct.unpack("<I", digest[i : i + 4])
                out.append((raw / 0xFFFFFFFF) * 2 - 1)  # in [-1, 1]
            counter += 1
        return out


class EmbeddingUnavailable(RuntimeError):
    """The remote embedding service could not produce vectors."""


class RemoteEmbedder(Embedder):
    """Calls the swappable AI microservice (ai/) ``POST /embed``.

    Failure handling is asymmetric by design:

    * **Index time** (the batch methods, used by the indexer): raise
      :class:`EmbeddingUnavailable` so the ARQ job fails visibly and retries later —
      silently indexing stub vectors would permanently poison the store (real query
      vectors never match hash-stub index vectors).
    * **Query time** (the single-text methods, used by retrieval): fall back to a
      :class:`StubEmbedder` (same dim) with a loud warning, so a request never
      hard-fails just because the AI sidecar is down — that query degrades, the app
      keeps working, and no bad vector is persisted.
    """

    def __init__(self, base_url: str, dim: int, timeout: float, model: str = "") -> None:
        self._base_url = base_url
        self._url = base_url.rstrip("/") + "/embed"
        self._dim = dim
        self._timeout = timeout
        self._model = model or "default"
        self._fallback = StubEmbedder(dim)

    @property
    def dim(self) -> int:
        return self._dim

    @property
    def identifier(self) -> str:
        # model + dim: a swap of either produces an incomparable vector space.
        return f"remote:{self._model}@{self._dim}"

    def _post(self, texts: list[str]) -> list[list[float]] | None:
        # The sync API (no event loop running) goes through the same pinned async path.
        return asyncio.run(self._apost(texts))

    def embed(self, text: str) -> list[float]:
        # Query path: degrade with a clear warning, never hard-fail the request.
        vectors = self._post([text])
        if vectors:
            return vectors[0]
        logger.warning("remote embedder down — answering this query with the stub embedding")
        return self._fallback.embed(text)

    def embed_many(self, texts: list[str]) -> list[list[float]]:
        # Index path: NEVER silently store stub vectors — fail the job instead.
        if not texts:
            return []
        vectors = self._post(texts)
        if vectors is None:
            raise EmbeddingUnavailable(
                "remote embedding service unavailable — refusing to index stub vectors"
            )
        return vectors

    def _check(self, vectors: list[list[float]] | None) -> list[list[float]] | None:
        if vectors and len(vectors[0]) != self._dim:
            logger.warning("AI embed dim mismatch")
            return None
        return vectors

    async def _apost(self, texts: list[str]) -> list[list[float]] | None:
        # Chunk text goes only to the address the egress check resolved (no DNS rebinding).
        client = await ai_client_for(self._base_url, self._timeout)
        if client is None:
            logger.warning("remote embedder refused: the AI service address may not be used")
            return None
        try:
            vectors: list[list[float]] = []
            async with client:
                # ↔ ai/main.py EmbedRequest: the sidecar takes a bounded batch per call.
                for batch in batched(texts, EMBED_BATCH):
                    resp = await client.post(self._url, json={"texts": list(batch)})
                    resp.raise_for_status()
                    vectors.extend(resp.json()["vectors"])
            return self._check(vectors)
        except Exception as exc:  # noqa: BLE001 — callers decide degrade vs raise
            logger.warning("remote embedder unavailable (%s)", exc)
            return None

    async def aembed_many(self, texts: list[str]) -> list[list[float]]:
        # Index path (the RAG indexer): fail visibly rather than poison the store.
        if not texts:
            return []
        vectors = await self._apost(texts)
        if vectors is None:
            raise EmbeddingUnavailable(
                "remote embedding service unavailable — refusing to index stub vectors"
            )
        return vectors

    async def aembed(self, text: str) -> list[float]:
        # Query path (retrieval): degrade with a clear warning, never hard-fail.
        vectors = await self._apost([text])
        if vectors:
            return vectors[0]
        logger.warning("remote embedder down — answering this query with the stub embedding")
        return self._fallback.embed(text)


def get_embedder() -> Embedder:
    settings = get_settings()
    if settings.embedding_backend == "remote" and settings.ai_service_url:
        # PHI-egress guard: a remote embedder may only point OFF the deployment when the
        # operator has explicitly enabled external AI. An in-deployment ai service (the
        # default `http://ai:8001`) is always allowed; an external host without the flag is
        # refused (falls back to the local stub) so chunk text can't silently leave.
        if not settings.ai_external_enabled and _is_external_host(settings.ai_service_url):
            logger.warning(
                "embedding_backend=remote targets an external host but DM_AI_EXTERNAL_ENABLED "
                "is off — refusing to egress PHI; using the local stub embedder instead."
            )
            return StubEmbedder(settings.embedding_dim)
        return RemoteEmbedder(
            settings.ai_service_url,
            settings.embedding_dim,
            settings.ai_request_timeout,
            getattr(settings, "embedding_model", ""),
        )
    return StubEmbedder(settings.embedding_dim)
