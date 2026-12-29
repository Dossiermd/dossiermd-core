"""Reads of one family run together: a GET takes the family's crypto lock in shared mode.

``watch_reads`` runs around every test (``tests/conftest.py``). A GET or HEAD that waits for
the exclusive lock fails the test that sent it, unless one of the functions below asked for it
or the read folds waiting one-way batches.
"""

from __future__ import annotations

import contextlib
import sys
from collections.abc import Iterator

from app.security import locks
from app.security.grant_context import current_request_method

#: (file, function) -> why this read holds up the family's other requests.
EXCLUSIVE_READS = {
    ("app/services/breakglass.py", "resolve_request"): "releases an emergency link that is due",
    ("app/services/recent_auth.py", "lock_egress_binding"): "a full export uses up a confirmation",
    ("app/api/data.py", "download_export"): "a full export uses up a confirmation",
    ("app/export/portable.py", "build_portable_archive"): "copies the whole family at one revision",
}


@contextlib.contextmanager
def watch_reads(monkeypatch) -> Iterator[set[str]]:
    found: set[str] = set()
    wait = locks._wait_unless_keys_change

    async def watched(session, family_id, lock):
        if lock == "pg_advisory_xact_lock" and current_request_method() in ("GET", "HEAD"):
            chain = []
            frame = sys._getframe(1)
            while frame is not None:
                path = frame.f_code.co_filename
                if frame.f_code.co_name == "_acquire_family_cipher" and frame.f_locals["read_fold"]:
                    break  # It stores waiting one-way batches under the family's key.
                if "/app/" in path:
                    chain.append(("app/" + path.rsplit("/app/", 1)[1], frame.f_code.co_name))
                frame = frame.f_back
            if frame is None and not EXCLUSIVE_READS.keys() & set(chain):
                found.add(" < ".join(f"{path}:{name}" for path, name in chain[:8]))
        await wait(session, family_id, lock)

    monkeypatch.setattr(locks, "_wait_unless_keys_change", watched)
    yield found
