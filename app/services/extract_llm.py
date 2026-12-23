"""The LLM **second reader** over a document's extracted text.

The deterministic regexes in ``extract.py`` are the floor and stay exactly as they are. This
module runs a schema-constrained LLM over the SAME text and *merges* the two readings, so the
supervised review gets a union with provenance instead of one opinion:

* found by both → ``source="both"``, high confidence
* regex only    → unchanged from today (``source="regex"``)
* LLM only      → ``source="llm"``, lower confidence, default-excluded by the review UI
* disagreement  → ``conflict`` names both values and the row sorts to the top

**Why a second reader and not a replacement.** The regexes have deterministic, unit-tested
semantics; an LLM swapped in for them would regress quietly and nobody would notice. A union
can only ever *add* candidates, and every candidate still passes through confirm-before-save.

**Why this is a separate module from ``extract.py``.** ``extract.py`` is imported into the
parser sandbox child, which must stay free of ``app.config``, network access and secrets (see
``sandbox.py``). Anything that talks to the AI service therefore cannot live there.

**Egress rule (binding).** Identical to the RAG indexer and the voice LLM tier: the second
reader runs only when the AI service is in-deployment, or the operator has explicitly enabled
external AI. Document text is Tier-1 PHI — ``parse_document`` already refuses to read a
Tier-2 (``exclude_from_processing``) document at all, so nothing excluded reaches here.
"""

from __future__ import annotations

import logging
from uuid import UUID

from app.config import get_settings
from app.services.ai_egress import _is_external_host, ai_service_client
from app.services.extract import Candidate, LabCandidate
from app.services.parser_limits import MAX_SECOND_READER_BYTES
from parser_runner.algorithms import (  # noqa: F401 -- legacy pure helper exports
    AGREED_CONFIDENCE,
    LLM_ONLY_CONFIDENCE,
    REGEX_ONLY_CONFIDENCE,
    _coerce_labs,
    _coerce_measurements,
    _find_source_line,
    merge_labs,
    merge_measurements,
)

logger = logging.getLogger("mm.extract_llm")

#: Cap on document text sent for a second read. Long documents are truncated rather than
#: refused — the regexes already covered the whole thing; this is the *additional* pass.
MAX_TEXT_CHARS = 24_000


def llm_second_read_enabled() -> bool:
    """Whether the second reader may run at all (same PHI-egress rule as embeddings)."""
    s = get_settings()
    if not s.ai_service_url:
        return False
    return s.ai_external_enabled or not _is_external_host(s.ai_service_url)


async def second_read(
    text: str, *, family_id: UUID, wait: bool = False
) -> tuple[list[Candidate], list[LabCandidate]]:
    """Stream bounded raw model data; validate and locate provenance in the runner."""
    from app.services.parser_algorithms import second_read_candidates_isolated

    if not text.strip() or not llm_second_read_enabled():
        return [], []
    s = get_settings()
    client = await ai_service_client(s.ai_extract_timeout)
    if client is None:
        return [], []
    try:
        async with client:
            async with client.stream(
                "POST",
                f"{s.ai_service_url.rstrip('/')}/extract-entities",
                json={"text": text[:MAX_TEXT_CHARS]},
                headers={"Accept-Encoding": "identity"},
            ) as resp:
                resp.raise_for_status()
                if resp.headers.get("content-encoding", "identity").lower() != "identity":
                    return [], []
                payload = bytearray()
                async for chunk in resp.aiter_raw(chunk_size=65536):
                    if len(payload) + len(chunk) > MAX_SECOND_READER_BYTES:
                        return [], []
                    payload.extend(chunk)
    except Exception:  # noqa: BLE001 -- network failure is optional; never log response text
        logger.debug("second reader unavailable")
        return [], []
    result = await second_read_candidates_isolated(
        text, bytes(payload), family_id=family_id, wait=wait
    )
    return list(result.measurements), list(result.labs)
