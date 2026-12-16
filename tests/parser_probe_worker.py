"""Fixed test image entrypoint. NEVER copied into the production job image."""

import asyncio
import errno
import json
import os
import resource
import socket
import sys
import time

from app.services.sandbox_worker import apply_limits
from parser_runner.contract import (
    META_MAX,
    FrameReader,
    ParsedDocument,
    decode_header,
    encode_result,
    frame,
    metadata,
    read_parts,
)

_INITIAL_FDS = {
    int(fd) for fd in os.listdir("/proc/self/fd") if os.path.exists("/proc/self/fd/" + fd)
}


async def main():
    async def source():
        while chunk := sys.stdin.buffer.read(65536):
            yield chunk

    reader = FrameReader(source())
    header = decode_header(await reader.read_frame(maximum=META_MAX))
    part = (await read_parts(reader, header))[0]
    data = json.loads(part.data)
    case = data["case"]
    # The control exists only in this fixed test image. Production jobs always
    # apply all limits; controls retain every limit unrelated to their probe.
    if data.get("remove_bound") and case == "memory":
        resource.setrlimit(resource.RLIMIT_AS, (3 * 1024**3, 3 * 1024**3))
        resource.setrlimit(resource.RLIMIT_CPU, (60, 60))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    else:
        apply_limits()
    output = {}
    if case == "secret_boundary":

        def readable(path):
            try:
                with open(path, "rb") as f:
                    f.read(1)
                return True
            except OSError:
                return False

        def connect(target):
            try:
                sock = socket.socket(socket.AF_UNIX if isinstance(target, str) else socket.AF_INET)
                sock.settimeout(0.1)
                sock.connect(target)
                sock.close()
                return True
            except OSError:
                return False

        parent = data["parent_pid"]
        output = {
            "secret_env": any(k.startswith(("DM_", "AWS_", "PG", "VAULT_")) for k in os.environ),
            "parent_environ": readable(f"/proc/{parent}/environ"),
            "parent_memory": readable(f"/proc/{parent}/mem"),
            "secret_mount": readable("/srv/.env"),
            "db": connect(("127.0.0.1", 5432)),
            "kms": connect(("10.0.0.1", 8002)),
            "db_unix": connect("/var/run/postgresql/.s.PGSQL.5432"),
            "engine": connect("/var/run/docker.sock"),
            "external": connect(("1.1.1.1", 443)),
            "inherited_fd": bool(_INITIAL_FDS - {0, 1, 2}),
        }
    elif case == "read_only":
        try:
            with open("/srv/probe-write", "wb") as f:
                f.write(b"x")
            output["writable_root"] = True
        except OSError:
            output["writable_root"] = False
    elif case == "stdout_flood":
        for _ in range(257):
            os.write(1, b"x" * 65536)
        return
    elif case == "truncated_result":
        os.write(1, b'\x00\x00\x00\x10{"type":')
        return
    elif case == "truncated_preparation":
        os.write(
            1,
            frame(
                metadata(
                    {
                        "type": "file",
                        "part_index": 0,
                        "filename": "opaque.txt",
                        "content_type": "text/plain",
                        "size": 4,
                    }
                )
            )
            + frame(b"test"),
        )
        return
    elif case == "stderr_flood":
        for _ in range(2):
            os.write(2, b"x" * 65536)
        output["stderr_written"] = 131072
    elif case == "temp_files":
        written = 0
        try:
            for i in range(257):
                with open("/tmp/part-" + str(i), "wb", buffering=0) as f:  # noqa: S108 -- private capped job tmpfs
                    written += f.write(b"x" * 1048576)
        except OSError as exc:
            output["errno"] = exc.errno
        space = os.statvfs("/tmp")  # noqa: S108 -- measure the actual private mount
        output.update(
            written=written,
            capacity=space.f_blocks * space.f_frsize,
            free=space.f_bavail * space.f_frsize,
        )
    elif case == "memory":
        chunks = []
        try:
            for _ in range(65):
                chunks.append(bytearray(32 * 1024**2))
        except MemoryError:
            output["memory_error"] = True
        output.update(
            allocated=len(chunks) * 32 * 1024**2,
            address_space_limit=resource.getrlimit(resource.RLIMIT_AS)[0],
        )
        chunks.clear()
    elif case == "fork_tree":
        forked = 0
        for _ in range(40):
            try:
                pid = os.fork()
            except OSError as exc:
                assert exc.errno == errno.EAGAIN
                output["errno"] = exc.errno
                break
            if pid == 0:
                time.sleep(125)
                os._exit(0)
            forked += 1
        output["forked"] = forked
    elif case == "cpu_tree":
        # Each child uses <60 CPU seconds; only the aggregate watchdog can
        # terminate this job at 60, before either per-process rlimit fires.
        for _ in range(2):
            if os.fork() == 0:
                start = time.process_time()
                while time.process_time() - start < 31:
                    pass
                os._exit(0)
        os.wait()
        os.wait()
        output["cpu_complete"] = True
    elif case == "held_pipe":
        if os.fork() == 0:
            time.sleep(121)
            os._exit(0)
        os.close(1)
        time.sleep(121)  # descendant holds stdout after the parser closes its copy
        return
    else:
        raise RuntimeError("unknown fixed case")
    from parser_runner.contract import Operation

    if header.operation in (Operation.image_sanitize, Operation.dicom_preview):
        from parser_runner.file_previews import PreviewResult, SanitizedImage, encode_previews

        raw = json.dumps(output).encode()
        result = (
            SanitizedImage(b"\xff\xd8\xff" + raw, 1, 1)
            if header.operation == Operation.image_sanitize
            else PreviewResult(b"\x89PNG\r\n\x1a\n" + raw, 1, 1)
        )
        encoded = encode_previews([result], header)
    else:
        encoded = encode_result(ParsedDocument(json.dumps(output)))
    for chunk in encoded:
        sys.stdout.buffer.write(chunk)
    sys.stdout.buffer.flush()


if __name__ == "__main__":
    asyncio.run(main())
