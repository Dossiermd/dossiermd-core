"""Test-only ASGI entry for the clinical browser gate (never a production entry point).

The real DossierMD app, with three clock seams pinned to the clinical fixture's as-of
(`tests/fixtures/clinical_correctness.json`, mounted read-only next to this module), moved by
whole days to `DM_CLINICAL_AS_OF` when the gate sets it (`run_as_of`):

- `app.services.report_share._now`: the live report, its print route and the protected link;
- `app.api.hubs._now`: the hub "today" that a preset window such as 14D ends on;
- `app.api.data.build_portable_archive`: called with a fixed `now`, so a downloaded archive's
  boot timestamps match the fixture. Authorisation, step-up and export budgets are unchanged.

Auth, session, rate-limit and database clocks stay real. There is no `DM_TEST_NOW` setting, no
test endpoint and no app-wide datetime patch. It refuses to import without
`DM_CLINICAL_TEST_STACK=1`, which only `web/e2e/docker-compose.clinical.yml` sets.

    uvicorn clinical_server:app --host 0.0.0.0 --port 8000 --workers 1
"""

from __future__ import annotations

import datetime as dt
import functools
import json
import os
from pathlib import Path
from typing import Any

if os.environ.get("DM_CLINICAL_TEST_STACK") != "1":
    raise RuntimeError(
        "clinical_server is test-only: set DM_CLINICAL_TEST_STACK=1 on an isolated stack"
    )

FIXTURE_PATH = Path(os.environ.get("DM_CLINICAL_FIXTURE", "/srv/clinical_correctness.json"))
FIXTURE_AS_OF = dt.datetime.fromisoformat(json.loads(FIXTURE_PATH.read_text())["as_of"])

from clinical_seed import run_as_of  # noqa: E402  (the seed CLI beside this module; no app import)

AS_OF = run_as_of(FIXTURE_AS_OF, os.environ.get("DM_CLINICAL_AS_OF"))


def _fixed_now() -> dt.datetime:
    return AS_OF


def _pin_clocks() -> None:
    from app.api import data, hubs
    from app.services import report_share

    report_share._now = _fixed_now  # type: ignore[assignment]
    hubs._now = _fixed_now  # type: ignore[assignment]
    build = data.build_portable_archive

    @functools.wraps(build)
    async def fixed_archive(*args: Any, **kwargs: Any) -> Any:
        kwargs["now"] = AS_OF
        return await build(*args, **kwargs)

    data.build_portable_archive = fixed_archive  # type: ignore[assignment]


_pin_clocks()

from app.main import app  # noqa: E402

__all__ = ["AS_OF", "app"]
