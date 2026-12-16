"""Bounded length-prefixed frames; no archive, phrase, path or executable RPC."""

import struct
from typing import BinaryIO

from app.backup.limits import MAX_FRAME_BYTES, BackupValidationError

OPERATION = "backup_restore_inventory_v1"


def frame(kind: bytes, payload: bytes) -> bytes:
    length = len(payload) + 1
    if len(kind) != 1 or length > MAX_FRAME_BYTES:
        raise BackupValidationError("input_limit_exceeded")
    return struct.pack("!I", length) + kind + payload


def read_frame(stream: BinaryIO) -> tuple[bytes, bytes]:
    raw = stream.read(4)
    if len(raw) != 4:
        raise BackupValidationError()
    length = struct.unpack("!I", raw)[0]
    if length > MAX_FRAME_BYTES:
        raise BackupValidationError("input_limit_exceeded")
    if not length:
        raise BackupValidationError()
    raw = stream.read(length)
    if len(raw) != length:
        raise BackupValidationError()
    return raw[:1], raw[1:]


def write_frame(stream: BinaryIO, kind: bytes, payload: bytes) -> None:
    stream.write(frame(kind, payload))
    stream.flush()
