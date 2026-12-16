"""Minimal, valid DICOM Part-10 slices for tests (no pydicom needed to author them).

A copy of the hosted demo's slice writer, so the core's DICOM tests (previews, the
parser runtime, the file-safety corpus) need nothing from the hosted extension.
Uncompressed Explicit VR Little Endian, MONOCHROME2, synthetic pixels, deterministic.
"""

from __future__ import annotations

import math
import struct

# Explicit VR Little Endian — in the viewer's UNCOMPRESSED set (dicom.ts).
_TRANSFER_SYNTAX = b"1.2.840.10008.1.2.1"
# MR Image Storage — a plausible SOP class for the "MRI" collection.
_SOP_CLASS_MR = b"1.2.840.10008.5.1.4.1.1.4"
# Fixed root for deterministic per-slice SOP Instance UIDs (fabricated).
_UID_ROOT = "1.2.826.0.1.3680043.10.demo"


def _even(b: bytes) -> bytes:
    """DICOM values are even-length; pad strings with a trailing space, others with NUL."""
    return b if len(b) % 2 == 0 else b + b"\x00"


def _even_str(s: str) -> bytes:
    raw = s.encode("ascii")
    return raw if len(raw) % 2 == 0 else raw + b" "


def _elem(group: int, element: int, vr: bytes, value: bytes) -> bytes:
    """One Explicit VR Little Endian data element.

    Short-form VRs carry a 2-byte length; OB/OW/etc. carry 2 reserved bytes + a 4-byte
    length. We only emit US/UI/CS/OW here.
    """
    value = _even(value)
    tag = struct.pack("<HH", group, element)
    if vr in (b"OB", b"OW", b"OF", b"SQ", b"UT", b"UN"):
        return tag + vr + b"\x00\x00" + struct.pack("<I", len(value)) + value
    return tag + vr + struct.pack("<H", len(value)) + value


def _pixels(rows: int, cols: int, slice_index: int, n_slices: int) -> bytes:
    """8-bit MONOCHROME2 pixels: a radial gradient + a bright Gaussian blob that sweeps
    across the stack — visibly volumetric when scrolled, entirely synthetic."""
    cx, cy = cols / 2.0, rows / 2.0
    max_r = math.hypot(cx, cy)
    # Blob travels a diagonal path and breathes in size across the slices.
    frac = slice_index / max(1, n_slices - 1)
    bx = cols * (0.30 + 0.40 * frac)
    by = rows * (0.60 - 0.30 * frac)
    b_sigma = cols * (0.06 + 0.05 * math.sin(math.pi * frac))
    out = bytearray(rows * cols)
    two_sigma2 = 2.0 * b_sigma * b_sigma
    for y in range(rows):
        for x in range(cols):
            r = math.hypot(x - cx, y - cy)
            base = 90.0 * (1.0 - r / max_r)  # soft radial falloff
            d2 = (x - bx) ** 2 + (y - by) ** 2
            blob = 150.0 * math.exp(-d2 / two_sigma2)
            v = int(base + blob)
            out[y * cols + x] = 0 if v < 0 else 255 if v > 255 else v
    return bytes(out)


def build_slice(rows: int, cols: int, slice_index: int, n_slices: int) -> bytes:
    """One complete DICOM Part-10 file (preamble + DICM + file-meta + dataset)."""
    px = _pixels(rows, cols, slice_index, n_slices)
    sop_instance = f"{_UID_ROOT}.{slice_index + 1}"

    # --- Dataset (Explicit VR LE) — pixel-description tags the rasteriser reads ---
    ds = b"".join(
        [
            _elem(0x0008, 0x0060, b"CS", b"MR"),  # Modality
            _elem(0x0020, 0x0013, b"IS", _even_str(str(slice_index + 1))),  # InstanceNumber
            _elem(0x0028, 0x0002, b"US", struct.pack("<H", 1)),  # SamplesPerPixel
            _elem(0x0028, 0x0004, b"CS", _even_str("MONOCHROME2")),  # Photometric
            _elem(0x0028, 0x0010, b"US", struct.pack("<H", rows)),  # Rows
            _elem(0x0028, 0x0011, b"US", struct.pack("<H", cols)),  # Columns
            _elem(0x0028, 0x0100, b"US", struct.pack("<H", 8)),  # BitsAllocated
            _elem(0x0028, 0x0101, b"US", struct.pack("<H", 8)),  # BitsStored
            _elem(0x0028, 0x0102, b"US", struct.pack("<H", 7)),  # HighBit
            _elem(0x0028, 0x0103, b"US", struct.pack("<H", 0)),  # PixelRepresentation
            _elem(0x7FE0, 0x0010, b"OW", px),  # PixelData
        ]
    )

    # --- File Meta group (0002), Explicit VR LE, with a computed group length ---
    meta_body = b"".join(
        [
            _elem(0x0002, 0x0002, b"UI", _even(_SOP_CLASS_MR)),  # MediaStorage SOP Class
            _elem(0x0002, 0x0003, b"UI", _even(sop_instance.encode("ascii"))),  # SOP Instance
            _elem(0x0002, 0x0010, b"UI", _even(_TRANSFER_SYNTAX)),  # TransferSyntax
        ]
    )
    meta = _elem(0x0002, 0x0000, b"UL", struct.pack("<I", len(meta_body))) + meta_body

    return b"\x00" * 128 + b"DICM" + meta + ds
