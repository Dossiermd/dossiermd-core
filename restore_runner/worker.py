"""Fixed inventory operation; stdin/stdout are the only parent capabilities."""

import hashlib
import json
import resource
import struct
import sys

from app.backup.inventory import (
    RowLines,
    inventory_zip,
    iter_decoded_member,
    read_bounded_json,
    table_member,
)
from app.backup.limits import BackupLimits, BackupValidationError, DecodeBudget
from restore_runner.graph import check_manifest, check_row
from restore_runner.protocol import OPERATION, read_frame, write_frame


class RangeSource:
    def __init__(self, size, receive, send):
        self.size, self.receive, self.send, self.position = size, receive, send, 0

    def tell(self):
        return self.position

    def seek(self, offset, whence=0):
        self.position = offset + (self.position if whence == 1 else self.size if whence == 2 else 0)
        if not 0 <= self.position <= self.size:
            raise BackupValidationError()
        return self.position

    def read(self, size):
        if size < 0 or size > 65536:
            raise BackupValidationError()
        size = min(size, self.size - self.position)
        if not size:
            return b""
        self.send(b"R", struct.pack("!QQ", self.position, size))
        kind, raw = self.receive()
        if kind != b"D" or len(raw) != size:
            raise BackupValidationError()
        self.position += size
        return raw


def run(receive, send):
    limits = BackupLimits()
    kind, raw = receive()
    if kind != b"J":
        raise BackupValidationError()
    config = read_bounded_json([raw], max_bytes=limits.max_frame_bytes - 1, max_depth=64)
    if config.get("operation") == "backup_restore_runtime_probe_v1":
        from restore_runner.probe import probe

        probe(config, send)
        return
    if (
        set(config) != {"operation", "size", "descriptor"}
        or config["operation"] != OPERATION
        or type(config["size"]) is not int
        or config["size"] < 0
    ):
        raise BackupValidationError()
    source = RangeSource(config["size"], receive, send)
    budget = DecodeBudget(limits.max_decoded_bytes)
    inventory = inventory_zip(source, limits)
    entries = {entry.name: entry for entry in inventory.entries}
    raw = b"".join(iter_decoded_member(source, entries.pop("manifest.json"), budget))
    descriptor = config["descriptor"]
    tables = check_manifest(
        read_bounded_json(
            [raw], max_bytes=limits.max_manifest_bytes, max_depth=limits.max_json_depth
        ),
        descriptor,
    )
    digest = hashlib.sha256()
    for offset in range(0, len(raw), 65536):
        digest.update(raw[offset : offset + 65536])
        send(b"M", raw[offset : offset + 65536])
    count = len(entries)

    def forward(entry, schema=None):
        send(b"B", json.dumps({"name": entry.name, "size": entry.decoded_bytes}).encode())
        member_hash = hashlib.sha256()
        lines = RowLines(limits)
        for chunk in iter_decoded_member(source, entry, budget):
            if schema is not None:
                for row in lines.feed(chunk):
                    check_row(row, schema)
            member_hash.update(chunk)
            digest.update(chunk)
            send(b"D", chunk)
        lines.finish()
        send(b"E", member_hash.digest())

    # The parent admits rows as they arrive, so parents come before children, then files.
    for table in tables:
        if (entry := entries.pop(table_member(table), None)) is None:
            raise BackupValidationError()
        forward(entry, descriptor[table])
    for entry in entries.values():
        forward(entry)
    send(b"F", json.dumps({"sha256": digest.hexdigest(), "members": count}).encode())
    kind, data = receive()
    if kind != b"A" or data:
        raise BackupValidationError()


def main():
    resource.setrlimit(resource.RLIMIT_AS, (2147483648, 2147483648))
    resource.setrlimit(resource.RLIMIT_CPU, (900, 900))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_FSIZE, (268435456, 268435456))

    def receive():
        return read_frame(sys.stdin.buffer)

    def send(kind, data):
        write_frame(sys.stdout.buffer, kind, data)

    try:
        run(receive, send)
    except BackupValidationError as exc:
        send(b"X", exc.code.encode("ascii"))
        receive()  # Keep accounting available until the parent kills/reaps the job.
        return 1
    except (OSError, ValueError, TypeError, KeyError, MemoryError):
        send(b"X", b"invalid_backup")
        receive()
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
