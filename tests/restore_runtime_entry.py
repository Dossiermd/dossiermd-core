"""Measured subprocess entrypoint: actual runner or actual CLI, observer only."""

import asyncio
import json
import os
import sys
import traceback
from pathlib import Path


def main():
    entrypoint, source_path, observation_path = sys.argv[1:]
    observation = {"unwrap_calls": 0, "kdf_calls": 0, "kms_wrap_calls": 0}
    observation_file = Path(observation_path)

    def publish():
        temporary = observation_file.with_suffix(".part")
        temporary.write_text(json.dumps(observation))
        temporary.replace(observation_file)

    def profile(frame, event, arg):
        filename, name = frame.f_code.co_filename, frame.f_code.co_name
        if event == "call":
            key = None
            if filename.endswith("/security/opaque.py"):
                key = {
                    "unwrap_recovery_v4": "unwrap_calls",
                    "derive_recovery_key": "kdf_calls",
                }.get(name)
            if filename.endswith("/security/kms.py") and name in {"wrap", "wrap_async"}:
                key = "kms_wrap_calls"
            if key:
                observation[key] += 1
                publish()
            # Inside the "call" branch: as a later elif it could never run (a CI lane once read
            # every refusal as "success"). Exact class, so another __init__ in limits.py never counts.
            if (
                filename.endswith("/backup/limits.py")
                and frame.f_code.co_qualname == "BackupValidationError.__init__"
            ):
                observation["refusal_code"] = frame.f_locals.get("code", "invalid_backup")
        elif (
            event == "return"
            and filename.endswith("/parser_runner/runtime.py")
            and name == "_measure"
        ):
            state = frame.f_locals["state"]
            observation.update(state.measurements)
            if state.cgroup_path is not None:
                observation["cgroup_path"] = str(state.cgroup_path)
            publish()
        elif (
            event == "return"
            and filename.endswith("/backup/runner.py")
            and name == "receive_inventory"
        ):
            local = frame.f_locals
            if "manifest" in local:
                observation["parent_manifest_output_bytes"] = len(local["manifest"])
            if "aggregate" in local:
                observation["parent_aggregate_output_bytes"] = local["aggregate"].used
            extents = local.get("extents", {})
            observation["completed_blob_members"] = len(extents)
            publish()

    def failure_chain(exc):
        # Test-only: each exception's type, code and source line, never its message text.
        chain, seen = [], set()
        while exc is not None and id(exc) not in seen and len(chain) < 8:
            seen.add(id(exc))
            frames = traceback.extract_tb(exc.__traceback__)
            ours = [f for f in frames if "/app/" in f.filename or "/parser_runner/" in f.filename]
            site = (ours or frames)[-1] if frames else None
            code = getattr(exc, "code", None)
            code = getattr(code, "value", code)
            chain.append(
                f"{type(exc).__name__}({code if isinstance(code, str) else ''})"
                f" at {Path(site.filename).name}:{site.lineno}"
                if site
                else type(exc).__name__
            )
            exc = exc.__context__
        return chain

    publish()
    sys.setprofile(profile)
    import threading

    threading.setprofile(profile)

    async def run():
        if entrypoint == "cli":
            from app import cli

            args = cli.build_parser().parse_args(
                [
                    "restore",
                    "--in",
                    source_path,
                    "--recovery-code",
                    os.environ.get(
                        "DM_TEST_RECOVERY_CODE",
                        "abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon art",
                    ),
                ]
            )
            await cli._restore(args)
        else:
            from app.backup.limits import BackupValidationError
            from app.backup.runner import prepare_backup_restore

            try:
                with open(source_path, "rb") as source:
                    async with await prepare_backup_restore(source):
                        pass
            except (BackupValidationError, OSError, TimeoutError):
                print("error: backup restore failed.", file=sys.stderr)
                raise SystemExit(1) from None

    try:
        asyncio.run(run())
    except BaseException as exc:
        observation["failure_chain"] = failure_chain(exc)
        raise
    finally:
        sys.setprofile(None)
        threading.setprofile(None)
        publish()


if __name__ == "__main__":
    main()
