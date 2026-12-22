"""Decoder-child-only image algorithm. No configuration, database, or key imports."""

from __future__ import annotations

import io
from typing import Any

#: Decoded-pixel ceiling, checked from the header BEFORE decoding. Mirrors the DICOM
#: preview worker's guard: "a decoded frame past this is a denial-of-service dressed as a scan".
MAX_PIXELS = 25_000_000


def _sanitize(data: bytes, max_px: int) -> tuple[bytes, int, int]:
    from PIL import Image, ImageOps

    if not data or len(data) > 5 * 1024**2 or not 1 <= max_px <= 1024:
        raise ValueError("image limit")

    # Pillow's own bomb guard, as a second line to our explicit header check.
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS

    with Image.open(io.BytesIO(data)) as probe:
        width, height = probe.size
        if min(width, height) <= 0 or width * height > MAX_PIXELS:
            raise ValueError("image too large to decode")

    with Image.open(io.BytesIO(data)) as opened:
        # Honour the EXIF orientation tag, then discard EXIF: exif_transpose returns a NEW
        # image whose pixels are already rotated, so nothing is lost by dropping the metadata.
        image = ImageOps.exif_transpose(opened) or opened.copy()
        if image.mode not in ("RGB", "L"):
            image = image.convert("RGB")
        if max(image.width, image.height) > max_px:
            image.thumbnail((max_px, max_px), Image.Resampling.LANCZOS)
        buffer = io.BytesIO()
        # No `exif=` argument and no ICC profile: the output carries no metadata at all.
        image.save(buffer, format="JPEG", quality=85, optimize=True)
        if buffer.tell() > 4 * 1024**2:
            raise ValueError("image output limit")
        return buffer.getvalue(), image.width, image.height


# --- Full-resolution metadata strip (share-link and public-API egress) ----------

#: The one Pillow decoder tried for each format the parent names.
_PIL_FORMATS = {
    "jpeg": "JPEG",
    "png": "PNG",
    "webp": "WEBP",
    "gif": "GIF",
    "bmp": "BMP",
    "tiff": "TIFF",
}


def _bare(image: Any) -> Any:
    """The pixels (and palette) only. ``info`` is where Pillow keeps EXIF, XMP, comments, PNG
    text chunks and the like, and several encoders read it as a default, so it is emptied
    except for the transparency the picture needs to look the same."""
    bare = image.copy()
    bare.info = {key: bare.info[key] for key in ("transparency",) if key in bare.info}
    return bare


def _strip(data: bytes, image_format: str) -> tuple[bytes, int, int]:
    """Re-encode ``data`` in the same format and at the same pixel size with no metadata.

    EXIF orientation is applied to the pixels first, so the picture does not turn once the
    tag is gone. EXIF (and with it GPS and maker notes), XMP, IPTC/Photoshop blocks, comments
    and PNG text never reach the encoder; only the ICC colour profile and the pixel density
    are passed on. An animated image refuses (a share is never a partial copy); a multi-page
    TIFF keeps every page. JPEG keeps its own quantisation tables, so quality does not drop.
    HEIC is not decoded: ``strip_heif`` copies the coded picture into a new, bare container.
    """
    from PIL import Image, ImageOps, JpegImagePlugin

    from parser_runner.contract import (
        STRIP_MAX_INPUT_BYTES,
        STRIP_MAX_OUTPUT_BYTES,
        STRIP_MAX_PAGES,
        STRIP_MAX_PIXELS,
    )
    from parser_runner.file_previews import metadata_free
    from parser_runner.heif import strip_heif

    if image_format == "heif":
        return strip_heif(data)
    pil_format = _PIL_FORMATS.get(image_format)
    if pil_format is None or not data or len(data) > STRIP_MAX_INPUT_BYTES:
        raise ValueError("image limit")
    Image.MAX_IMAGE_PIXELS = STRIP_MAX_PIXELS

    with Image.open(io.BytesIO(data), formats=(pil_format,)) as opened:
        # A phone JPEG often opens as MPO (a second, preview picture after the first): only
        # the primary picture is the photo the person shared.
        pages = 1 if opened.format == "MPO" else getattr(opened, "n_frames", 1)
        if not 1 <= pages <= STRIP_MAX_PAGES or (pages > 1 and image_format != "tiff"):
            raise ValueError("animated or too many pages")
        frames, pixels = [], 0
        for index in range(pages):
            opened.seek(index)
            width, height = opened.size
            pixels += width * height
            if min(width, height) <= 0 or pixels > STRIP_MAX_PIXELS:
                raise ValueError("image too large to decode")
            frames.append(_bare(ImageOps.exif_transpose(opened)))
        opened.seek(0)
        options: dict[str, Any] = {}
        icc = opened.info.get("icc_profile")
        if icc and image_format in ("jpeg", "png", "webp", "tiff"):
            options["icc_profile"] = icc
        dpi = opened.info.get("dpi")
        if dpi and image_format in ("jpeg", "png", "tiff"):
            options["dpi"] = tuple(round(float(value)) for value in dpi)
        if image_format == "jpeg":
            tables = getattr(opened, "quantization", None)
            if tables:
                options["qtables"] = [tables[key] for key in sorted(tables)]
                sampling = JpegImagePlugin.get_sampling(opened)
                if sampling >= 0:
                    options["subsampling"] = sampling
            else:
                options["quality"] = 95
        elif image_format == "webp":
            head = data[12:4096]
            if b"VP8L" in head and b"VP8 " not in head:
                options["lossless"] = True
            else:
                options["quality"] = 90
        elif image_format == "tiff":
            options["compression"] = (
                "group4" if all(frame.mode == "1" for frame in frames) else "tiff_lzw"
            )

    first, rest = frames[0], frames[1:]
    if rest:
        options.update(save_all=True, append_images=rest)
    buffer = io.BytesIO()
    first.save(buffer, format=pil_format, **options)
    output = buffer.getvalue()
    if len(output) > STRIP_MAX_OUTPUT_BYTES or not metadata_free(output, image_format):
        raise ValueError("image output limit")
    return output, first.width, first.height
