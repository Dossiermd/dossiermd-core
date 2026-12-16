"""Protect secret-bearing Linux parents before settings or key imports."""

import ctypes
import sys


def assert_parent_protected() -> None:
    if sys.platform != "linux":
        return
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(3, 0, 0, 0, 0) != 0:
        raise RuntimeError("Parent process protection unavailable")


def protect_parent_process() -> None:
    if sys.platform != "linux":
        return
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(4, 0, 0, 0, 0) != 0:
        raise RuntimeError("Parent process protection unavailable")
    assert_parent_protected()
