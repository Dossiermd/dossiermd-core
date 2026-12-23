"""Family-bound restricted-runner image sanitizer; unavailable means refuse the upload.

Also the egress cleaner for images leaving to a third party (share links, the public API):
full resolution, same format, no metadata, fail closed."""

from uuid import UUID

from app.services import parser_client
from app.services.file_safety import SIGNATURE_BYTES
from parser_runner.contract import (
    STRIP_FORMATS,
    STRIP_MAX_INPUT_BYTES,
    ParserCode,
    ParserFailure,
    UploadPart,
)
from parser_runner.file_previews import (
    MAX_IMAGE_BYTES,
    SanitizedImage,
    StrippedImage,
    metadata_free,
    preview_header,
    strip_header,
)
from parser_runner.file_previews import image_format as file_image_format

DEFAULT_MAX_PX = 1024
TIMEOUT_SECONDS = 30.0
#: The authenticated refusal for an image whose metadata cannot be removed.
IMAGE_METADATA_UNREMOVABLE = "image_metadata_unremovable"


async def sanitize_image_sandboxed_async(
    data: bytes,
    *,
    family_id: UUID,
    max_px: int = DEFAULT_MAX_PX,
    timeout: float = TIMEOUT_SECONDS,
) -> SanitizedImage | None:
    if not data or len(data) > MAX_IMAGE_BYTES:
        return None
    try:
        header = preview_header(family_id, "image_sanitize", max_px=max_px, timeout=timeout)
        async with parser_client.ParserClient.reserve(
            parser_client.get_parser_client(), header, wait=False
        ) as reservation:
            result = await parser_client.ClientReservation.execute(
                reservation, (UploadPart(data, "application/octet-stream", "image.bin"),)
            )
        if isinstance(result, tuple) and len(result) == 1 and isinstance(result[0], SanitizedImage):
            return result[0]
    except ParserFailure:
        pass
    return None


class ImageNotCleanable(Exception):
    """An image whose metadata could not be removed; it must not leave at all.

    ``failure`` is the runner's own refusal when the sandbox itself could not take the job
    (busy, unavailable, timed out, malformed reply): a caller that may say so answers with its
    retryable shape. None means the image itself cannot be cleaned (an unsupported format such
    as AVIF, an animation, too large, undecodable): never retryable.
    """

    def __init__(self, failure: ParserFailure | None = None):
        super().__init__(failure.code.value if failure is not None else "image_not_cleanable")
        self.failure = failure

    @property
    def busy(self) -> bool:
        return self.failure is not None and self.failure.code == ParserCode.parser_busy


async def clean_image_for_egress(data: bytes, *, family_id: UUID, wait: bool = False) -> bytes:
    """The bytes a third party may receive: an image with no EXIF/GPS, XMP, IPTC, maker notes
    or comments, at full resolution and in its own format; anything that is not an image is
    returned untouched. Raises ``ImageNotCleanable`` rather than ever returning an image that
    still carries its metadata.

    Runs the decoder in the family-bound sandbox (no secrets in the child) and re-checks the
    child's output structure here. Call it AFTER the reading transaction has committed: the
    sandbox must never run under crypto or egress locks. ``wait`` queues for a busy sandbox
    instead of refusing.
    """
    image_format = file_image_format(data[:SIGNATURE_BYTES])
    if image_format is None:
        return data
    if image_format not in STRIP_FORMATS or len(data) > STRIP_MAX_INPUT_BYTES:
        raise ImageNotCleanable()
    try:
        header = strip_header(family_id, image_format)
        async with parser_client.ParserClient.reserve(
            parser_client.get_parser_client(), header, wait=wait
        ) as reservation:
            result = await parser_client.ClientReservation.execute(
                reservation, (UploadPart(data, "application/octet-stream", "image.bin"),)
            )
    except ParserFailure as exc:
        # Only the sandbox's own unavailability is the caller's retryable answer; a refused
        # request or output (an image the child would not or could not clean) is final.
        transient = exc.code in (ParserCode.parser_busy, ParserCode.parser_unavailable)
        raise ImageNotCleanable(exc if transient else None) from None
    if (
        isinstance(result, tuple)
        and len(result) == 1
        and isinstance(result[0], StrippedImage)
        and result[0].format == image_format
        and metadata_free(result[0].data, image_format)
    ):
        return result[0].data
    raise ImageNotCleanable()
