"""Every mailed or copied capability is a tokenless path + fragment."""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from app.services import email as mail_links
from tests.report_review_cases import (  # noqa: F401 — enforced_mode is a fixture
    enforced_mode,
    mint_report_link,
)
from tests.source_roots import python_sources

pytestmark = pytest.mark.usefixtures("enforced_mode")

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = json.loads((ROOT / "tests/fixtures/capability_links_v1.json").read_text())


def _token(url: str) -> str:
    parts = urlsplit(url)
    assert not parts.query, url
    [token] = parse_qs(parts.fragment)["token"]
    return token


def test_landings_are_the_shared_fixture():
    assert FIXTURE["landings"] == mail_links.CAPABILITY_LANDINGS


@pytest.mark.parametrize("row", FIXTURE["fragments"], ids=lambda row: row["fragment"])
def test_fragment_encoding_is_the_shared_fixture(row):
    assert mail_links.capability_fragment(row["token"]) == row["fragment"]
    assert parse_qs(row["fragment"])["token"] == [row["token"]]


@pytest.mark.parametrize("purpose", sorted(FIXTURE["landings"]))
def test_capability_link_is_fragment_only(purpose):
    token = "synthetic+token/&?=é"
    url = urlsplit(mail_links.capability_link(purpose, token))
    assert url.path == FIXTURE["landings"][purpose]
    assert not url.query
    assert parse_qs(url.fragment) == {"token": [token]}


@pytest.mark.parametrize(
    ("builder", "path"),
    [
        (mail_links.invite_link, "/accept-invite"),
        (mail_links.verify_email_link, "/verify-email"),
        (mail_links.intake_link, "/intake"),
        (mail_links.signin_link, "/login"),
    ],
)
def test_named_mail_builders_are_fragment_only(builder, path):
    token = "synthetic+token/&?=é"
    url = urlsplit(builder(token))
    assert url.path == path
    assert not url.query
    assert parse_qs(url.fragment) == {"token": [token]}


def test_reset_mail_is_a_fragment_only_with_enforce(monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "session_mode", "enforce")
    url = urlsplit(mail_links.reset_link("tok"))
    assert (url.path, url.query, url.fragment) == ("/reset", "", "token=tok")
    monkeypatch.setattr(get_settings(), "session_mode", "prepare")
    url = urlsplit(mail_links.reset_link("tok"))
    # A prepare reset has no hash-indexed row a handle could open: the former query form,
    # whose open answers reset_prepare_transport; the page posts it to /auth/reset-password.
    assert (url.path, url.query, url.fragment) == ("/reset", "token=tok", "")


def test_the_fragment_links_release_flag_is_gone():
    """The capability release switch is removed; links are always fragments."""
    from app.config import Settings

    assert "capability_fragment_links" not in Settings.model_fields


# --- source gate ---------------------------------------------------------
# Any string BUILT from a capability landing (or a former landing path) followed by a computed
# value in its path or query is a token leak, whatever the base expression: an f-string, `+`
# concatenation, str.format, `%` formatting or urljoin. Only the fragment may carry a value.
_LANDINGS = sorted(
    {*mail_links.CAPABILITY_LANDINGS.values(), "/s", "/signin-link", "/shared"},
    key=len,
    reverse=True,
)
_HOLE = "\x00"
_LANDING_RE = re.compile(
    r"(?:^|\x00|://[^/\x00]*)(" + "|".join(re.escape(p) for p in _LANDINGS) + r")(?=$|[/?#\x00])"
)
# The one reviewed exception: a prepare-mode reset link (see test_reset_mail_… above).
_ALLOWED = {("app/services/email.py", "/reset?token=\x00")}


def _template(node: ast.AST) -> str | None:
    """The literal skeleton of a string-building expression, holes for computed parts."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(
            v.value if isinstance(v, ast.Constant) and isinstance(v.value, str) else _HOLE
            for v in node.values
        )
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _template(node.left), _template(node.right)
        if left is None and right is None:
            return None
        return (left if left is not None else _HOLE) + (right if right is not None else _HOLE)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
        left = _template(node.left)
        return None if left is None else re.sub(r"%[sdr]", _HOLE, left)
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "format"
    ):
        base = _template(node.func.value)
        return None if base is None else re.sub(r"\{[^{}]*\}", _HOLE, base)
    if isinstance(node, ast.Call) and (
        (isinstance(node.func, ast.Name) and node.func.id == "urljoin")
        or (isinstance(node.func, ast.Attribute) and node.func.attr == "urljoin")
    ):
        parts = [_template(arg) for arg in node.args]
        if all(part is None for part in parts):
            return None
        return "".join(part if part is not None else _HOLE for part in parts)
    return None


def capability_leaks(source: str) -> set[str]:
    """Every built string where a landing is followed by a hole before any fragment."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Constant) or not isinstance(
            node, (ast.JoinedStr, ast.BinOp, ast.Call)
        ):
            continue
        skeleton = _template(node)
        if skeleton is None or _HOLE not in skeleton:
            continue
        for match in _LANDING_RE.finditer(skeleton):
            rest = skeleton[match.end(1) :].split("#", 1)[0]
            if _HOLE in rest:
                found.add(skeleton[match.start(1) :])
    return found


def test_no_capability_token_is_interpolated_into_a_path_or_query():
    found = set()
    for path, _ in python_sources(ROOT):
        rel = path.relative_to(ROOT).as_posix()
        found |= {(rel, leak) for leak in capability_leaks(path.read_text())}
    assert found == _ALLOWED


@pytest.mark.parametrize(
    "mutant",
    [
        'base = web_base_url()\nurl = f"{base}/report/{token}"',
        'url = web_base_url() + "/share/" + token',
        'url = "{}/gift/{}".format(web_base_url(), token)',
        'url = urljoin(web_base_url(), "/intake?token=" + token)',
        'url = "%s/confirm-sender?token=%s" % (base, token)',
        'url = f"{base}/accept-invite?token={token}"',
        'url = base + "/contact/thread?token=" + quote(token)',
        'url = "https://app.example.com/s/" + token',
        'url = f"{base}/login?token={token}"',
    ],
)
def test_the_source_gate_catches_every_construction(mutant):
    assert capability_leaks(mutant), mutant


@pytest.mark.parametrize(
    "fine",
    [
        'url = f"{base}/report#{capability_fragment(token)}"',
        'url = capability_link("report", token)',
        'url = f"{base}/settings?billing=success"',
        'url = f"{base}/support?ticket={ticket.id}"',
        'path = "/shared/report/{token}"',
    ],
)
def test_the_source_gate_allows_fragments_and_non_capability_links(fine):
    assert not capability_leaks(fine), fine


async def test_returned_share_urls_are_fragments(client):
    """The report and document link URLs the API returns open the tokenless landings."""
    from tests.capability_helpers import auth, register

    token, unit, me = await register(client, "fragments@example.com")
    report = await mint_report_link(client, unit, me, {"expires_in_days": 7}, auth(token))
    assert report.status_code == 201, report.text
    body = report.json()
    assert urlsplit(body["url"]).path == "/report"
    assert _token(body["url"]) == body["token"]
    doc = await client.post(
        f"/families/{unit}/documents",
        data={"member_id": me, "document_type": "lab_report"},
        files={"file": ("labs.pdf", b"%PDF-1.4 fragment", "application/pdf")},
        headers=auth(token),
    )
    assert doc.status_code == 201, doc.text
    link = await client.post(
        f"/families/{unit}/documents/{doc.json()[0]['id']}/share-links",
        json={"expires_in_days": 7},
        headers=auth(token),
    )
    assert link.status_code == 201, link.text
    assert urlsplit(link.json()["url"]).path == "/share"
    assert _token(link.json()["url"])
