"""Async document broker adapter and legacy helpers for unmigrated workers.

Documents never launch local processes. The legacy env/rlimit helpers below still
serve image/MIME/DICOM workers pending their separately owned migration.
"""

from __future__ import annotations

import os
import resource
from uuid import UUID

from parser_runner.contract import ExtractionCoverage as ExtractionCoverage
from parser_runner.contract import (
    Operation,
    ParsedDocument,
    ParserCode,
    ParserFailure,
    UploadPart,
)

#: Environment the child is allowed to see. Everything else — every DM_* secret, every cloud
#: credential — is dropped. TESSDATA_PREFIX is needed by tesseract for OCR language data.
_ENV_ALLOWLIST = ("PATH", "LANG", "LC_ALL", "TESSDATA_PREFIX", "TMPDIR", "PYTHONPATH")

#: Address space cap. Generous enough for OCR on a large scan, tight enough that a
#: decompression bomb dies instead of taking the host down.
_RLIMIT_AS_BYTES = 2 * 1024 * 1024 * 1024
#: CPU seconds inside the child (SIGXCPU). The wall clock below is the outer backstop.
_RLIMIT_CPU_SECONDS = 60
#: Temp files: tesseract writes intermediates, so this can't be zero.
_RLIMIT_FSIZE_BYTES = 256 * 1024 * 1024


def _apply_limits() -> None:  # pragma: no cover - runs in the child, post-fork/pre-exec
    resource.setrlimit(resource.RLIMIT_AS, (_RLIMIT_AS_BYTES, _RLIMIT_AS_BYTES))
    resource.setrlimit(resource.RLIMIT_CPU, (_RLIMIT_CPU_SECONDS, _RLIMIT_CPU_SECONDS))
    resource.setrlimit(resource.RLIMIT_FSIZE, (_RLIMIT_FSIZE_BYTES, _RLIMIT_FSIZE_BYTES))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))  # no core dumps of parsed PHI
    os.setsid()  # own process group, so a timeout kill takes the whole tree (tesseract too)


def _child_env() -> dict[str, str]:
    env = {k: os.environ[k] for k in _ENV_ALLOWLIST if k in os.environ}
    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    # Belt and braces: even if something leaks in, tell the child's own settings loader there
    # is no key. It should never construct a KMS anyway — sandbox_worker imports nothing that
    # touches app.config.
    env["DM_KMS_BACKEND"] = "none"
    # Pin every native thread pool to ONE thread. This is essential, not tuning: RapidOCR's
    # ONNX Runtime backend reserves a large VIRTUAL arena per worker thread, and on a 16-core
    # host that reservation blows straight through RLIMIT_AS — the child dies with SIGSEGV and
    # OCR silently degrades to "" for every scan. Measured: default/2/4 threads need a 4 GiB
    # RLIMIT_AS, 1 thread runs inside the existing 2 GiB with NO speed loss (1.6s vs 1.4s on a
    # 20-line page) because the models are small and the prod worker has 1 vCPU anyway. Keeping
    # the address-space cap tight matters more than nominal parallelism here — it is what stops
    # a decompression bomb. RESIDENT memory is unaffected either way (~110 MB for a full page).
    for _var in ("OMP_NUM_THREADS", "ORT_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
        env[_var] = "1"
    return env


async def parse_document_sandboxed_async(
    content_type: str,
    filename: str,
    data: bytes,
    *,
    family_id: UUID,
    reservation=None,
    want_pages: bool = False,
    max_pages: int = 8,
) -> ParsedDocument:
    from app.config import get_settings
    from app.services.parser_client import extraction_reservation

    if not get_settings().parser_sandbox:
        raise ParserFailure(ParserCode.parser_unavailable)
    if reservation is None:
        async with extraction_reservation(
            family_id, want_pages=want_pages, max_pages=max_pages
        ) as owned:
            return await parse_document_sandboxed_async(
                content_type,
                filename,
                data,
                family_id=family_id,
                reservation=owned,
                want_pages=want_pages,
                max_pages=max_pages,
            )
    if (
        reservation.header.operation != Operation.document_extract
        or reservation.header.family_id != family_id
        or reservation.header.want_pages != want_pages
        or reservation.header.max_pages != max_pages
    ):
        raise ParserFailure(ParserCode.invalid_request)
    from app.services.parser_client import ClientReservation

    result = await ClientReservation.execute(
        reservation, (UploadPart(data, content_type, filename),)
    )
    if not isinstance(result, ParsedDocument):
        raise ParserFailure(ParserCode.parser_unavailable)
    return result
