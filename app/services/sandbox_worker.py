"""Fresh container child. Pure protocol and extraction imports only."""

from __future__ import annotations

import asyncio
import contextlib
import os
import resource
import sys
from collections.abc import Iterator

from parser_runner.contract import (
    META_MAX,
    ExtractionCoverage,
    FrameReader,
    Operation,
    ParsedDocument,
    ParserCode,
    ParserFailure,
    decode_header,
    encode_preparation,
    encode_protection,
    encode_result,
    frame,
    metadata,
    read_parts,
    request_wire_limit,
)


def apply_limits() -> None:
    resource.setrlimit(resource.RLIMIT_AS, (2 * 1024**3, 2 * 1024**3))
    resource.setrlimit(resource.RLIMIT_CPU, (60, 60))
    resource.setrlimit(resource.RLIMIT_FSIZE, (256 * 1024**2, 256 * 1024**2))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


async def run(source, output) -> None:
    """Also exercised with bounded in-memory pipes by protocol unit tests."""
    reader = FrameReader(source)
    header = decode_header(await reader.read_frame(maximum=META_MAX))
    reader.total_max = request_wire_limit(header)
    parts = await read_parts(reader, header)
    part = parts[0]
    # No captured StringIO: noisy parsers can otherwise allocate without bound.
    with open(os.devnull, "w") as noise, contextlib.redirect_stdout(noise):
        if header.operation == Operation.document_extract:
            from app.services.extract import extract_with_coverage, has_text_layer, rasterize_pages

            text, coverage = extract_with_coverage(part.content_type, part.name_hint, part.data)
            pages = ()
            if header.want_pages and not has_text_layer(
                part.content_type, part.name_hint, part.data
            ):
                pages = tuple(
                    rasterize_pages(
                        part.content_type,
                        part.name_hint,
                        part.data,
                        max_pages=header.max_pages,
                        output_bytes=header.limits.result_bytes - len(text.encode()) - META_MAX,
                    )
                )
            result = ParsedDocument(text, pages, ExtractionCoverage(**coverage))
            encoded = encode_result(result, maximum=header.limits.result_bytes)
        elif header.operation in (Operation.image_sanitize, Operation.dicom_preview):
            from parser_runner.file_previews import PreviewResult, SanitizedImage, encode_previews

            def previews():
                max_px = (header.algorithm_options or {})["max_px"]
                for source in parts:
                    if header.operation == Operation.image_sanitize:
                        from app.services.image_worker import _sanitize

                        try:
                            yield SanitizedImage(*_sanitize(source.data, max_px))
                        except Exception:
                            yield PreviewResult(skipped="image cannot be sanitized")
                    else:
                        from app.export.dicom_preview_worker import _render, _Skip

                        try:
                            yield _render(source.data, max_px)
                        except _Skip as exc:
                            yield PreviewResult(skipped=str(exc))
                        except ImportError:
                            yield PreviewResult(skipped="preview rendering is unavailable")
                        except Exception:
                            yield PreviewResult(skipped="unreadable DICOM")

            encoded = encode_previews(previews(), header)
        elif header.operation == Operation.image_strip:
            from parser_runner.file_previews import PreviewResult, StrippedImage, encode_previews

            def stripped() -> Iterator[StrippedImage | PreviewResult]:
                from app.services.image_worker import _strip

                image_format = (header.algorithm_options or {})["format"]
                try:
                    data, width, height = _strip(part.data, image_format)
                except Exception:
                    yield PreviewResult(skipped="image cannot be sanitized")
                else:
                    yield StrippedImage(data, image_format, width, height)

            encoded = encode_previews(stripped(), header)
        elif header.operation == Operation.candidates:
            from parser_runner.algorithms import candidate_operation, encode_algorithm_result

            encoded = encode_algorithm_result(
                candidate_operation(
                    part.data.decode("utf-8"),
                    parts[1].data if len(parts) == 2 else None,
                    **(header.algorithm_options or {}),
                ),
                header,
            )
        elif header.operation in (Operation.voice_member, Operation.voice_parse):
            from parser_runner.algorithms import encode_algorithm_result, voice_operation

            encoded = encode_algorithm_result(voice_operation(part.data, header.operation), header)
        elif header.operation == Operation.health_import:
            from app.services.health_import import parse_health
            from app.services.import_issues import ParsedImportIssue
            from parser_runner.algorithms import encode_health

            issues: list[ParsedImportIssue] = []
            encoded = encode_health(
                parse_health(
                    part.data,
                    format=(header.algorithm_options or {}).get("format"),
                    max_unpacked_bytes=header.limits.output_total_bytes,
                    max_files=header.limits.max_files,
                    issues=issues,
                ),
                header,
            )
        elif header.operation == Operation.route_import:
            from app.services.route_import import parse_route_file
            from parser_runner.algorithms import encode_route

            encoded = encode_route(parse_route_file("route", part.data), header)
        elif header.operation == Operation.protection_probe:
            from app.services.zip_decode import probe_protection

            encoded = encode_protection(
                probe_protection(
                    part.data, content_type=part.content_type, name_hint=part.name_hint
                )
            )
        elif header.operation == Operation.upload_prepare:
            from app.services.zip_decode import ZipBudget, prepare_upload

            prepared = prepare_upload(
                parts,
                budget=ZipBudget(
                    header.limits.max_files,
                    header.limits.output_total_bytes,
                    header.limits.output_file_bytes,
                ),
                preserve_protected=header.preserve_protected,
            )
            encoded = encode_preparation(prepared, header)
        else:
            raise ParserFailure(ParserCode.invalid_request)
        for chunk in encoded:
            output.write(chunk)
    output.flush()


def main() -> int:
    apply_limits()
    # Native-library writes to fd 1 also go to /dev/null. Only the saved pipe
    # descriptor emits frames, and it is never inherited by parser descendants.
    protocol_fd = os.dup(1)
    os.set_inheritable(protocol_fd, False)
    with open(os.devnull, "wb") as noise:
        os.dup2(noise.fileno(), 1)
    with os.fdopen(protocol_fd, "wb") as output:

        async def source():
            while chunk := sys.stdin.buffer.read(65536):
                yield chunk

        try:
            asyncio.run(run(source(), output))
        except ParserFailure as exc:
            output.write(frame(metadata({"type": "failure", "code": exc.code.value})))
        except Exception:
            output.write(
                frame(metadata({"type": "failure", "code": ParserCode.invalid_request.value}))
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
