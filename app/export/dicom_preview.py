"""Bounded archive previews through the restricted runner. Originals remain the record."""

from uuid import UUID

from app.services import parser_client
from app.services.file_safety import SIGNATURE_BYTES, classify_file
from parser_runner.contract import ParserFailure, UploadPart
from parser_runner.file_previews import PreviewResult, preview_header

PREVIEW_MAX_PX = 1024
PREVIEW_BATCH_SLICES = 32
PREVIEW_BATCH_BYTES = 64 * 1024 * 1024
MAX_SOURCE_BYTES = 25 * 1024 * 1024
BATCH_TIMEOUT_SECONDS = 120.0
SNIFF_HEAD_BYTES = 132


def sniff_dicom(head: bytes, filename: str, content_type: str) -> bool:
    return classify_file(filename, content_type, head[:SIGNATURE_BYTES]).preview_kind == "dicom"


async def rasterize_dicom_batch_sandboxed(
    slices: list[bytes],
    *,
    family_id: UUID,
    max_px: int = PREVIEW_MAX_PX,
    timeout: float = BATCH_TIMEOUT_SECONDS,
) -> list[PreviewResult]:
    results = [PreviewResult(skipped="preview rendering is unavailable") for _ in slices]
    batch: list[int] = []
    total = 0

    for index, data in enumerate(slices):
        if len(data) > MAX_SOURCE_BYTES:
            results[index] = PreviewResult(skipped="file larger than 25 MB")
            continue
        if batch and (
            len(batch) == PREVIEW_BATCH_SLICES or total + len(data) > PREVIEW_BATCH_BYTES
        ):
            rendered = await _render_batch(
                [slices[i] for i in batch], family_id=family_id, max_px=max_px, timeout=timeout
            )
            for i, value in zip(batch, rendered, strict=True):
                results[i] = value
            batch.clear()
            total = 0
        batch.append(index)
        total += len(data)
    if batch:
        rendered = await _render_batch(
            [slices[i] for i in batch], family_id=family_id, max_px=max_px, timeout=timeout
        )
        for i, value in zip(batch, rendered, strict=True):
            results[i] = value
    return results


async def _render_batch(
    batch: list[bytes], *, family_id: UUID, max_px: int, timeout: float
) -> tuple[PreviewResult, ...]:
    try:
        header = preview_header(
            family_id, "dicom_preview", count=len(batch), max_px=max_px, timeout=timeout
        )
        async with parser_client.ParserClient.reserve(
            parser_client.get_parser_client(), header, wait=False
        ) as reservation:
            rendered = await parser_client.ClientReservation.execute(
                reservation,
                tuple(UploadPart(raw, "application/dicom", "slice.dcm") for raw in batch),
            )
        if (
            isinstance(rendered, tuple)
            and len(rendered) == len(batch)
            and all(isinstance(r, PreviewResult) for r in rendered)
        ):
            return rendered
    except ParserFailure:
        pass
    return tuple(PreviewResult(skipped="preview rendering is unavailable") for _ in batch)
