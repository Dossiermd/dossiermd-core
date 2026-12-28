"""The fixture API behind the built-browser capability E2E.

    PYTHONPATH="$PWD" python -m uvicorn tests.capability_e2e_app:create_app --factory \\
        --no-access-log --no-proxy-headers --host 127.0.0.1 --port 27400

Required environment: ``DM_CAPABILITY_E2E_DISPOSABLE=1`` (explicit consent); a migrated,
loopback ``DM_TEST_DATABASE_URL`` (postgresql+asyncpg) whose database name looks like scratch
(``test``/``scratch``/``e2e``); a loopback ``DM_TEST_REDIS_URL`` on a non-default database
(``/1``…); ``DM_DATABASE_URL``/``DM_REDIS_URL`` unset or equal to those (they are then set to
them); ``DM_WEB_BASE_URL=http://127.0.0.1:27401`` with CORS for that origin; and
``DM_CAPABILITY_E2E_FIXTURES`` = a JSON path OUTSIDE the repository. A settings environment of
``production`` (from the shell or a repo ``.env``) refuses to start. On startup the app seeds
synthetic capabilities through its own real routes (no resolver is patched) and writes
``{"landings": {purpose: url}, "mail": [...]}`` there for ``web/e2e/tests/capability-transport.spec.ts``.
Mail is captured in process (never delivered) and appended to the same file.

It exposes no fixture HTTP route and is never imported by production code. Domain clocks are
the real clock: the browser test installs its own clock only where it waits for Retry-After.
"""

from __future__ import annotations

import json
import os
import re
import secrets
from contextlib import asynccontextmanager
from ipaddress import ip_address
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from tests.report_review_cases import (
    mint_report_link,
)

ROOT = Path(__file__).resolve().parents[1]


_SCRATCH_DB = re.compile(r"(?i)(test|scratch|e2e)")


def _loopback(host: str | None) -> bool:
    try:
        return host == "localhost" or ip_address(host or "").is_loopback
    except ValueError:
        return False


def validate_fixture_environment() -> Path:
    """Disposable loopback stores only; returns the fixtures output path."""
    from tests.pg_races import validate_database_url, validate_redis_url

    if os.environ.get("DM_CAPABILITY_E2E_DISPOSABLE") != "1":
        raise SystemExit("Set DM_CAPABILITY_E2E_DISPOSABLE=1 for explicit scratch-store consent")
    try:
        db = validate_database_url(os.environ.get("DM_TEST_DATABASE_URL"))
        redis = validate_redis_url(os.environ.get("DM_TEST_REDIS_URL"))
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    if not _loopback(db.host) or not _loopback(urlsplit(redis).hostname):
        raise SystemExit("The fixture stores must be loopback disposable instances")
    if not _SCRATCH_DB.search(db.database or ""):
        raise SystemExit("DM_TEST_DATABASE_URL must name a scratch database (test/scratch/e2e)")
    if not re.fullmatch(r"/[1-9][0-9]*", urlsplit(redis).path or ""):
        raise SystemExit("DM_TEST_REDIS_URL must select a non-default Redis database (/1 …)")
    for app_key, test_key in (
        ("DM_DATABASE_URL", "DM_TEST_DATABASE_URL"),
        ("DM_REDIS_URL", "DM_TEST_REDIS_URL"),
    ):
        current = os.environ.get(app_key)
        if current and current != os.environ[test_key]:
            raise SystemExit(f"{app_key} is set and differs from {test_key}; refusing")
    if not os.environ.get("DM_CAPABILITY_E2E_FIXTURES"):
        raise SystemExit("DM_CAPABILITY_E2E_FIXTURES (an output path outside the repo) is required")
    out = Path(os.environ["DM_CAPABILITY_E2E_FIXTURES"]).resolve()
    if ROOT in out.parents:
        raise SystemExit("DM_CAPABILITY_E2E_FIXTURES must be outside the repository")
    return out


def refuse_production(settings: Any) -> None:
    if getattr(settings, "environment", None) == "production":
        raise SystemExit("refusing to seed synthetic capabilities in a production environment")


class _CapturedMail:
    def __init__(self, out: Path) -> None:
        self.out = out
        self.sent: list[dict[str, str]] = []

    async def send(self, *, to: str, subject: str, text: str) -> None:
        self.sent.append({"to": to, "subject": subject, "text": text})
        data = json.loads(self.out.read_text()) if self.out.exists() else {}
        data["mail"] = self.sent
        self.out.write_text(json.dumps(data, indent=2))


async def _seed(app: Any, mail: _CapturedMail) -> dict[str, str]:
    """One synthetic capability per landing, through the real routes."""
    import httpx

    from app.services.email import drain_spawned_emails
    from tests.account_acceptance import valid_acceptance
    from tests.device_transport import DeviceTransport

    transport = DeviceTransport(app=app, client=("203.0.113.77", 4000))
    password = "correct horse battery staple"
    async with httpx.AsyncClient(transport=transport, base_url="http://fixture") as client:
        email = f"e2e-{secrets.token_hex(4)}@example.com"
        registered = await client.post(
            "/auth/register",
            json={
                "acceptance": valid_acceptance(),
                "email": email,
                "password": password,
                "display_name": "E2E",
                "family_name": "E2E family",
                "country": "GB",
            },
        )
        registered.raise_for_status()
        token = registered.json()["access_token"]
        auth = {"Authorization": f"Bearer {token}"}
        unit = (await client.get("/me", headers=auth)).json()["units"][0]["id"]
        members = (await client.get(f"/families/{unit}/members", headers=auth)).json()
        me = next(m for m in members if m["is_self"])["id"]
        landings: dict[str, str] = {}
        report = await mint_report_link(client, unit, me, {"expires_in_days": 1}, auth)
        report.raise_for_status()
        landings["report"] = report.json()["url"]
        uploaded = await client.post(
            f"/families/{unit}/documents",
            data={"member_id": me, "document_type": "lab_report"},
            files={"file": ("e2e.pdf", b"%PDF-1.4 synthetic", "application/pdf")},
            headers=auth,
        )
        uploaded.raise_for_status()
        share = await client.post(
            f"/families/{unit}/documents/{uploaded.json()[0]['id']}/share-links",
            json={"expires_in_days": 1},
            headers=auth,
        )
        share.raise_for_status()
        landings["document"] = share.json()["url"]
        person = await client.post(
            f"/families/{unit}/members", json={"display_name": "E2E relative"}, headers=auth
        )
        person.raise_for_status()
        intake = await client.post(
            f"/families/{unit}/members/{person.json()['id']}/intake-links", json={}, headers=auth
        )
        if intake.status_code < 300:
            landings["intake"] = intake.json()["url"]
        contact = await client.post(
            "/shared/contact",
            json={
                "name": "E2E",
                "email": email,
                "subject": "E2E",
                "category": "question",
                "message": "Synthetic",
            },
        )
        if contact.status_code < 300 and contact.json().get("thread_url"):
            landings["support"] = contact.json()["thread_url"]
        await client.post("/auth/request-reset", json={"email": email})
        await client.post("/auth/signin-link/request", json={"email": email})
        await drain_spawned_emails()
    for message in mail.sent:
        for purpose, path in (("reset", "/reset"), ("signin", "/login")):
            for word in message["text"].split():
                if path in word and "token=" in word:
                    landings.setdefault(purpose, word)
    return landings


def create_app() -> Any:
    out = validate_fixture_environment()
    # Unconditional: the app reads exactly the validated scratch stores.
    os.environ["DM_DATABASE_URL"] = os.environ["DM_TEST_DATABASE_URL"]
    os.environ["DM_REDIS_URL"] = os.environ["DM_TEST_REDIS_URL"]
    from app.config import get_settings

    refuse_production(get_settings())  # a repo .env can still say production
    import app.services.email as email_module
    from app.main import app

    mail = _CapturedMail(out)
    email_module.get_email_sender = lambda: mail  # in-process capture; nothing is delivered
    previous = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application: Any):  # type: ignore[no-untyped-def]
        async with previous(application) as state:
            landings = await _seed(application, mail)
            data = json.loads(out.read_text()) if out.exists() else {}
            data["landings"] = landings
            out.write_text(json.dumps(data, indent=2))
            yield state

    app.router.lifespan_context = lifespan
    return app
