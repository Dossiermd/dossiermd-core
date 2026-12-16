"""Decoder-child-only DICOM algorithm. Fixed public reasons never echo source values."""

from __future__ import annotations

from typing import Any

from parser_runner.file_previews import PreviewResult

#: Transfer syntaxes we can decode here: pydicom's own handlers (native + RLE) plus
#: Pillow's JPEG. Everything else — JPEG-LS, JPEG 2000, lossless JPEG — needs a decoder
#: this deployment does not ship, and receives a fixed unsupported-syntax reason.
_SUPPORTED_SYNTAXES = frozenset(
    {
        "1.2.840.10008.1.2",  # Implicit VR Little Endian
        "1.2.840.10008.1.2.1",  # Explicit VR Little Endian
        "1.2.840.10008.1.2.1.99",  # Deflated Explicit VR Little Endian
        "1.2.840.10008.1.2.2",  # Explicit VR Big Endian
        "1.2.840.10008.1.2.5",  # RLE Lossless
        "1.2.840.10008.1.2.4.50",  # JPEG Baseline 8-bit
    }
)

#: A decoded frame past this is a denial-of-service dressed as a scan; the source file is
#: still exported whole, only the thumbnail is declined.
_MAX_PIXELS = 25_000_000


class _Skip(Exception):
    """A slice we deliberately did not render, carrying the reason the viewer shows."""


def _to_uint8(arr: Any) -> Any:
    """8-bit view of a decoded frame — pass-through when it already is one.

    Values that have been through the modality/VOI LUTs are in the file's own real-world
    range, so the last step is a plain min/max window. Data that is *already* 8-bit is left
    exactly as stored: stretching it would invent contrast the file never had.
    """
    if arr.dtype == "uint8":
        return arr
    low, high = float(arr.min()), float(arr.max())
    if high <= low:
        return (arr * 0).astype("uint8")
    return ((arr - low) * (255.0 / (high - low))).astype("uint8")


def _render(data: bytes, max_px: int) -> PreviewResult:
    """One slice → a PNG payload, or :class:`_Skip` with the reason there is none."""
    import io

    from PIL import Image
    from pydicom import dcmread
    from pydicom.pixels import apply_modality_lut, apply_voi_lut, pixel_array

    if len(data) > 25 * 1024**2:
        raise _Skip("file larger than 25 MB")
    if not 1 <= max_px <= 1024:
        raise _Skip("invalid image dimensions")
    try:
        # force=False: a file without the Part-10 preamble is not a DICOM we should be
        # guessing the encoding of — say so instead.
        ds = dcmread(io.BytesIO(data))
        syntax = str(ds.file_meta.TransferSyntaxUID)
    except Exception as exc:
        raise _Skip("unreadable DICOM") from exc

    if syntax not in _SUPPORTED_SYNTAXES:
        raise _Skip("unsupported transfer syntax")

    try:
        rows, columns = int(ds.Rows), int(ds.Columns)
        samples = int(ds.get("SamplesPerPixel", 1))
        photometric = str(ds.get("PhotometricInterpretation", "") or "").upper()
    except Exception as exc:
        raise _Skip("unreadable DICOM") from exc

    if min(rows, columns) <= 0:
        raise _Skip("invalid image dimensions")
    if samples not in (1, 3):
        raise _Skip("invalid samples per pixel")
    if rows * columns > _MAX_PIXELS:
        raise _Skip(f"image larger than {_MAX_PIXELS // 1_000_000} megapixels")
    if photometric not in (
        {"MONOCHROME1", "MONOCHROME2"} if samples == 1 else {"RGB", "YBR_FULL", "YBR_FULL_422"}
    ):
        # The stored values are indices into a colour lookup table, so rendering them as
        # greys would be a picture of the indices rather than of the scan. Say so instead.
        raise _Skip("unsupported photometric interpretation")

    try:
        # index=0: a multi-frame study decodes its FIRST frame only — a still is what the
        # viewer shows, and decoding 400 frames to throw 399 away is the expensive way to
        # get it.
        frame = pixel_array(ds, index=0)
        if samples == 3:
            # Colour (ultrasound, endoscopy): pixel_array has already brought YBR to RGB.
            mode = "RGB"
        else:
            frame = apply_voi_lut(apply_modality_lut(frame, ds), ds)
            mode = "L"
        pixels = _to_uint8(frame)
        if mode == "L" and photometric == "MONOCHROME1":
            # MONOCHROME1 stores minimum-is-white; PNG doesn't, so invert rather than ship
            # an X-ray with its blacks and whites swapped.
            pixels = 255 - pixels
        image = Image.fromarray(pixels, mode=mode)
        if max(image.width, image.height) > max_px:
            image.thumbnail((max_px, max_px), Image.Resampling.LANCZOS)
        buffer = io.BytesIO()
        image.save(buffer, format="PNG", optimize=True)
    except Exception as exc:
        raise _Skip("unreadable DICOM") from exc

    if buffer.tell() > 4 * 1024**2:
        raise _Skip("preview output limit reached")
    return PreviewResult(buffer.getvalue(), image.width, image.height)
