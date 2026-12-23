"""Self-host commands: ``server-fingerprint``, ``bootstrap-owner``, ``claim-link``,
``assign-owner`` and ``doctor``.

``server-fingerprint`` prints what the apps' "Verify server security keys" dialog shows, so an
operator can read it from the server and compare it with a phone or browser. ``bootstrap-owner``
issues the one-time link that creates a new installation's first owner. ``claim-link`` issues the
one-time link that lets a person open a family restored from a backup. ``assign-owner`` makes
an existing member the owner of a family that has no owner. ``doctor`` checks a running
installation and says how to fix each failure.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.metadata
import sys
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx

from app.config import get_settings

Check = tuple[str, Callable[[argparse.Namespace], Awaitable[str | None]]]


class SelfHostCliError(Exception):
    """A fixed, secret-free refusal printed to stderr (exit 1)."""


# ---------------------------------------------------------------------------- server-fingerprint


async def _vault_epoch(api_url: str) -> dict[str, Any]:
    async with httpx.AsyncClient(follow_redirects=False, timeout=10) as client:
        response = await client.get(api_url.rstrip("/") + "/auth/vault-epoch")
    response.raise_for_status()
    body: dict[str, Any] = response.json()
    return body


async def server_fingerprint(args: argparse.Namespace) -> None:
    """Asks the running API, so the value is the one the apps were given."""
    from app.security.opaque import b64u_decode
    from app.security.vault_grant import server_key_dialog_value

    try:
        epoch = await _vault_epoch(args.api_url)
        issuer = b64u_decode(epoch["epoch"]["issuer_public_key"])
        pub_recovery = epoch.get("pub_recovery")
        value = server_key_dialog_value(issuer, b64u_decode(pub_recovery) if pub_recovery else None)
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        raise SelfHostCliError(
            f"the API at {args.api_url} did not give its keys; is it running? (--api-url)"
        ) from None
    print(value)


# ------------------------------------------------------------------------------- bootstrap-owner


async def bootstrap_owner(args: argparse.Namespace) -> None:
    from app import db as appdb
    from app.services import owner_setup
    from app.services.email import web_base_url

    try:
        base = web_base_url()
    except RuntimeError:
        raise SelfHostCliError("set DM_WEB_BASE_URL first; the link is built from it") from None
    async with appdb.SessionLocal() as session:
        try:
            token = await owner_setup.issue(session)
        except owner_setup.OwnerExistsError:
            raise SelfHostCliError(
                "an owner already exists; they can invite people from Settings"
            ) from None
        await session.commit()
    minutes = owner_setup.SETUP_SECONDS // 60
    print(
        f"Open this link to create the first owner. It works once and expires in {minutes} "
        "minutes:",
        file=sys.stderr,
    )
    # In the fragment, so the token never reaches a server or proxy log.
    print(f"{base}/register#setup={token}")


# ------------------------------------------------------------------------------------ claim-link


async def claim_link(args: argparse.Namespace) -> None:
    from app import db as appdb
    from app.services import family_claim
    from app.services.email import web_base_url

    try:
        base = web_base_url()
    except RuntimeError:
        raise SelfHostCliError("set DM_WEB_BASE_URL first; the link is built from it") from None
    try:
        family_id = uuid.UUID(args.family)
    except ValueError:
        raise SelfHostCliError("--family must be a family id") from None
    async with appdb.SessionLocal() as session:
        try:
            token = await family_claim.issue(session, family_id)
        except family_claim.ClaimRefused as exc:
            raise SelfHostCliError(str(exc)) from None
        await session.commit()
    hours = family_claim.CLAIM_SECONDS // 3600
    print(
        "Send this link to the person who should own the restored family. They sign in, open "
        "it and type the family's recovery phrase; the restored family replaces the one their "
        f"account holds now. It works once and expires in {hours} hours:",
        file=sys.stderr,
    )
    # In the fragment, so the token never reaches a server or proxy log.
    print(f"{base}/claim-family#family={family_id}&claim={token}")


# ---------------------------------------------------------------------------------- assign-owner


async def assign_owner(args: argparse.Namespace) -> None:
    """Without ``--user`` this only lists the family's logins and changes nothing."""
    from sqlalchemy import select

    from app import db as appdb
    from app.models.family import Family
    from app.services import family_owner

    try:
        family_id = uuid.UUID(args.family)
        user_id = uuid.UUID(args.user) if args.user else None
    except ValueError:
        raise SelfHostCliError("--family and --user must be ids") from None
    async with appdb.SessionLocal() as session:
        if await session.scalar(select(Family.id).where(Family.id == family_id)) is None:
            raise SelfHostCliError(family_owner.REFUSALS["family_not_found"])
        roster = (await family_owner.rosters(session, [family_id])).get(family_id, [])
        if user_id is None:
            if not roster:
                raise SelfHostCliError(
                    "no login belongs to this family; use claim-link for a restored family"
                )
            if any(e.owns for e in roster):
                raise SelfHostCliError(family_owner.REFUSALS["family_has_owner"])
            for e in roster:
                note = (
                    f"can't be the owner: {family_owner.REFUSALS[e.blocker]}" if e.blocker else ""
                )
                print("\t".join((str(e.user.id), e.user.email, e.membership.role.value, note)))
            print(
                "Run again with --user <id> to make that member the owner. It signs them out, and "
                "a phone then deletes entries it has not sent yet, so first ask them to open the "
                "app while it is online.",
                file=sys.stderr,
            )
            return
        entry = next((e for e in roster if e.user.id == user_id), None)
        if entry is None:
            raise SelfHostCliError(family_owner.REFUSALS["membership_not_found"])
        try:
            assignment = await family_owner.assign_owner(
                session, family_id=family_id, membership_id=entry.membership.id, actor_id="cli"
            )
        except family_owner.OwnerRefused as exc:
            raise SelfHostCliError(str(exc)) from None
        await session.commit()
    print(f"{assignment.user_id} is now the owner of family {assignment.family_id}.")
    results = await asyncio.gather(*family_owner.owner_notices(assignment))
    unsent = sum(result != "sent" for result in results)
    if not results or unsent:
        print(
            "The family was not told by email"
            + (f" ({unsent} of {len(results)} messages not sent)" if results else "")
            + "; tell its members yourself.",
            file=sys.stderr,
        )


# ---------------------------------------------------------------------------------------- doctor


async def _check_production(args: argparse.Namespace) -> str | None:
    settings = get_settings()
    if settings.environment.lower() != "production":
        return "set DM_ENVIRONMENT=production in .env"
    try:
        settings.validate_for_production()
    except (ValueError, RuntimeError) as exc:
        return str(exc)
    return None


async def _check_no_default_domain(args: argparse.Namespace) -> str | None:
    found = sorted(
        name.upper()
        for name, value in get_settings().model_dump().items()
        if "dossiermd.com" in str(value).lower()
    )
    if found:
        return f"replace the dossiermd.com value in DM_{', DM_'.join(found)} with your own domain"
    return None


async def _check_migrations(args: argparse.Namespace) -> str | None:
    from alembic.config import Config
    from alembic.runtime.migration import MigrationContext
    from alembic.script import ScriptDirectory

    from app.db import engine

    root = Path(__file__).resolve().parent.parent
    cfg = Config(str(root / "alembic.ini"))
    cfg.set_main_option("script_location", str(root / "migrations"))
    heads = set(ScriptDirectory.from_config(cfg).get_heads())
    async with engine.connect() as conn:
        current = await conn.run_sync(
            lambda sync: set(MigrationContext.configure(sync).get_current_heads())
        )
    if current != heads:
        return "run `python -m app.cli migrate`"
    return None


async def _check_restore_replay(args: argparse.Namespace) -> str | None:
    from app.services.erasure.restore import restore_status

    if any(not marker["complete"] for marker in await restore_status()):
        return "run `python -m app.cli reapply-erasures`, then `restore-status`"
    return None


async def _check_ledger(args: argparse.Namespace) -> str | None:
    from app.services.erasure.ledger import ledger_store

    store = ledger_store()
    ref = "doctor/probe"
    try:
        await store.put(ref, b"probe")
        await store.delete(ref)
    except Exception:  # noqa: BLE001 — storage errors can carry paths or URLs; give one fix
        return "make the erasure ledger storage writable (DM_ERASURE_LEDGER_DIR or blob storage)"
    return None


async def _check_proxy_peers(args: argparse.Namespace) -> str | None:
    import socket

    from app.services.proxy_peers import parse_peer_specs

    _, names = parse_peer_specs(get_settings().trusted_proxy_peers)
    loop = asyncio.get_running_loop()
    for name in names:
        try:
            await loop.getaddrinfo(name, None, type=socket.SOCK_STREAM)
        except OSError:
            return f"DM_TRUSTED_PROXY_PEERS names service:{name}, which does not resolve here"
    return None


def _web_url(path: str) -> str | None:
    from app.services.email import web_base_url

    try:
        base = web_base_url()
    except RuntimeError:
        return None
    return base + path if base.startswith("https://") else None


async def _get(args: argparse.Namespace, url: str) -> httpx.Response:
    verify: str | bool = args.ca_file or True
    async with httpx.AsyncClient(verify=verify, follow_redirects=False, timeout=10) as client:
        return await client.get(url)


async def _check_https(args: argparse.Namespace) -> str | None:
    url = _web_url("/api/healthz")
    if url is None:
        return "set DM_WEB_BASE_URL to the https:// address people open"
    try:
        response = await _get(args, url)
    except httpx.ConnectError:
        return (
            "the web address did not answer over HTTPS with a valid certificate; check DNS, "
            "ports 80/443 and the edge's certificate (--ca-file for a private CA)"
        )
    except httpx.HTTPError:
        return "the web address did not answer; check DNS and that the edge is running"
    if response.status_code != 200:
        return f"the web address answered {response.status_code}; check the edge's /api route"
    return None


async def _check_auth_route(args: argparse.Namespace) -> str | None:
    url = _web_url("/api/auth/account-policy")
    if url is None:
        return "set DM_WEB_BASE_URL to the https:// address people open"
    try:
        response = await _get(args, url)
    except httpx.HTTPError:
        return "the sign-in API did not answer through the edge; check the edge is running"
    if response.status_code != 200:
        return (
            f"the sign-in API answered {response.status_code} through the edge; "
            "check its /api route"
        )
    return None


async def _check_mail(args: argparse.Namespace) -> str | None:
    import uuid

    from app.services.email import MailIntent, send_email

    intent = MailIntent(purpose="secops", to=args.send_to, dedupe_id=f"doctor:{uuid.uuid4()}")
    result = await send_email(
        intent,
        "DossierMD test message",
        "This test message from `python -m app.cli doctor` reached you.",
    )
    if result != "sent":
        return f"the test message was not sent ({result}); check the DM_SMTP_* settings"
    return None


CHECKS: list[Check] = [
    ("production settings", _check_production),
    ("no dossiermd.com default left", _check_no_default_domain),
    ("database migrations at head", _check_migrations),
    ("restore replay complete", _check_restore_replay),
    ("erasure ledger writable", _check_ledger),
    ("proxy peers resolve", _check_proxy_peers),
    ("web address over HTTPS", _check_https),
    ("sign-in API through the edge", _check_auth_route),
]


async def doctor(args: argparse.Namespace) -> None:
    checks = list(CHECKS)
    if args.send_to:
        checks.append(("test message sent", _check_mail))
    print(f"DossierMD {importlib.metadata.version('dossiermd')}")
    failed = 0
    for name, check in checks:
        try:
            fix = await check(args)
        except Exception as exc:  # noqa: BLE001 — driver errors quote DSNs; name the type only
            fix = f"the check could not run ({type(exc).__name__}); check the database and settings"
        if fix is None:
            print(f"PASS  {name}")
        else:
            failed += 1
            print(f"FAIL  {name}: {fix}")
    if failed:
        raise SelfHostCliError(f"{failed} check(s) failed")


def add_parsers(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register server-fingerprint, bootstrap-owner, claim-link, assign-owner and doctor."""
    fingerprint = sub.add_parser(
        "server-fingerprint",
        help="print what the apps' 'Verify server security keys' dialog shows",
    )
    fingerprint.add_argument(
        "--api-url",
        default="http://localhost:8000",
        help="the running API to ask (default: http://localhost:8000, the api container)",
    )
    sub.add_parser(
        "bootstrap-owner",
        help="print a one-time link that creates this server's first owner",
    )
    claim = sub.add_parser(
        "claim-link",
        help="print a one-time link that lets a person open a family restored from a backup",
    )
    claim.add_argument("--family", required=True, help="the restored family's id")
    assign = sub.add_parser(
        "assign-owner",
        help="make an existing member the owner of a family that has no owner",
    )
    assign.add_argument("--family", required=True, help="the family's id")
    assign.add_argument("--user", help="the member's login id; leave out to list the members")
    doc = sub.add_parser("doctor", help="check this installation and say how to fix failures")
    doc.add_argument("--send-to", help="also send a test message to this address")
    doc.add_argument("--ca-file", help="trust this CA for the HTTPS checks (a private CA)")


COMMANDS = {
    "server-fingerprint": server_fingerprint,
    "bootstrap-owner": bootstrap_owner,
    "claim-link": claim_link,
    "assign-owner": assign_owner,
    "doctor": doctor,
}
