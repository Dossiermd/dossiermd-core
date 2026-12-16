"""Test-only trace of container runtime cleanup, printed to stdout so pytest shows it for a failure.

A hosted-runner cleanup that ends in ``parser_unavailable`` names no step. Each line records the
docker subcommand, its time and its outcome, and each cgroup check: never arguments or output.
"""

import sys
import time
from pathlib import Path

from parser_runner import runtime


def trace_runtime(monkeypatch) -> None:
    command = runtime.ContainerRuntime._command
    populated = runtime._cgroup_populated

    async def traced_command(self, *args):
        started = time.monotonic()
        try:
            result = await command(self, *args)
        except BaseException as exc:
            print(
                f"[runtime-trace] docker {args[0]} {type(exc).__name__} after {time.monotonic() - started:.3f}s"
                f" (limit {self.command_timeout_seconds}s)"
            )
            raise
        print(f"[runtime-trace] docker {args[0]} ok {time.monotonic() - started:.3f}s")
        return result

    def traced_populated(path):
        try:
            value = populated(path)
        except BaseException as exc:
            print(f"[runtime-trace] cgroup populated {type(exc).__name__}")
            raise
        print(f"[runtime-trace] cgroup populated {value}")
        return value

    unavailable = runtime.unavailable

    def traced_unavailable():
        # Where parser_unavailable is decided, and the type of any exception being handled there
        # (the runtime raises it ``from None``): source position and type name only.
        caller = sys._getframe(1)
        handled = sys.exception()
        origin = ""
        if handled is not None:
            # Innermost repository frame of the handled exception: where our code raised or read,
            # not where it was caught (the standard library below it, e.g. pathlib, names nothing).
            root = Path(runtime.__file__).resolve().parents[1]
            tb, found = handled.__traceback__, None
            while tb is not None:
                if Path(tb.tb_frame.f_code.co_filename).resolve().is_relative_to(root):
                    found = tb
                tb = tb.tb_next
            if found is not None:
                origin = (
                    f" raised at {Path(found.tb_frame.f_code.co_filename).name}:{found.tb_lineno}"
                )
        print(
            f"[runtime-trace] unavailable at {Path(caller.f_code.co_filename).name}:{caller.f_lineno}"
            + (f" handling {type(handled).__name__}{origin}" if handled is not None else "")
        )
        return unavailable()

    monkeypatch.setattr(runtime.ContainerRuntime, "_command", traced_command)
    monkeypatch.setattr(runtime, "_cgroup_populated", traced_populated)
    monkeypatch.setattr(runtime, "unavailable", traced_unavailable)
