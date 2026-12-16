"""Fixed inventory operation; stdin/stdout are the only parent capabilities."""

import hashlib
import json
import resource
import struct
import sys

from app.backup.inventory import (
    inventory_zip,
    iter_decoded_member,
    iter_legacy_json,
    read_bounded_json,
)
from app.backup.limits import BackupLimits, BackupValidationError, DecodeBudget
from restore_runner.graph import check_graph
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
    head = source.read(2)
    source.seek(0)
    budget = DecodeBudget(limits.max_decoded_bytes)
    inventory = inventory_zip(source, limits) if head == b"PK" else None
    names = {entry.name for entry in inventory.entries} - {"manifest.json"} if inventory else set()
    if inventory:
        entry = next(e for e in inventory.entries if e.name == "manifest.json")
        chunks = iter_decoded_member(source, entry, budget)
    else:

        def legacy_chunks():
            for raw in iter_legacy_json(source, limits):
                budget.consume(len(raw))
                yield raw

        chunks = legacy_chunks()
    manifest = read_bounded_json(
        chunks, max_bytes=limits.max_manifest_bytes, max_depth=limits.max_json_depth
    )
    check_graph(manifest, names, config["descriptor"])
    digest = hashlib.sha256()
    manifest_budget = DecodeBudget(limits.max_manifest_bytes)
    for fragment in json.JSONEncoder(separators=(",", ":"), allow_nan=False).iterencode(manifest):
        raw = fragment.encode("utf-8")
        manifest_budget.consume(len(raw))
        for offset in range(0, len(raw), 65536):
            chunk = raw[offset : offset + 65536]
            digest.update(chunk)
            send(b"M", chunk)
    count = 0
    if inventory:
        for entry in inventory.entries:
            if entry.name == "manifest.json":
                continue
            send(b"B", json.dumps({"name": entry.name, "size": entry.decoded_bytes}).encode())
            member_hash = hashlib.sha256()
            for raw in iter_decoded_member(source, entry, budget):
                member_hash.update(raw)
                digest.update(raw)
                send(b"D", raw)
            send(b"E", member_hash.digest())
            count += 1
    send(b"F", json.dumps({"sha256": digest.hexdigest(), "members": count}).encode())
    kind, data = receive()
    if kind != b"A" or data:
        raise BackupValidationError()


def main():
    resource.setrlimit(resource.RLIMIT_AS, (2147483648, 2147483648))
    resource.setrlimit(resource.RLIMIT_CPU, (300, 300))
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
