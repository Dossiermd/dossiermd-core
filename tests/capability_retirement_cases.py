"""The retired capability transports, as test-only request builders.

Production never imports this module. Every token here is a fictional sentinel unless a
test substitutes a live one; nothing here resolves authority.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from tests.edition import hosted_cases

RETIRED_BODY = {
    "detail": {
        "code": "legacy_link_retired",
        "message": "This link format has expired. Ask for a new link.",
    }
}

SENTINEL = "RETIREDSENTINEL0123456789abcdefghij"
FAMILY = "not-a-family-id"


@dataclass(frozen=True)
class LegacyRequest:
    method: str
    template: str
    path: str
    body: dict[str, Any] | None = None
    headers: dict[str, str] = field(default_factory=dict)
    variant: str = ""

    @property
    def id(self) -> str:
        return f"{self.method} {self.template}" + (f" [{self.variant}]" if self.variant else "")


# Path spellings Starlette would otherwise redirect (its slash redirect strips EVERY trailing
# slash, copying the old token into Location) or route oddly: each must get the same 410.
_SUFFIX_VARIANTS = ("//", "///", "/.", "/./", "%2F", "%2F%2F", "/%2F")


def _with_suffix(path: str, suffix: str) -> str:
    base, sep, query = path.partition("?")
    return base + suffix + sep + query


def _variants(method: str, template: str, path: str, **kw: Any) -> list[LegacyRequest]:
    base, sep, query = path.partition("?")
    first, _, rest = base.lstrip("/").partition("/")
    out = [
        LegacyRequest(method, template, _with_suffix(path, s), variant=s, **kw)
        for s in _SUFFIX_VARIANTS
    ]
    out.append(
        LegacyRequest(method, template, f"/{first}//{rest}{sep}{query}", variant="mid//", **kw)
    )
    out.append(
        LegacyRequest(
            method, template, f"/{first.upper()}/{rest}/{sep}{query}", variant="case/", **kw
        )
    )
    other = "GET" if method == "POST" else "POST"
    out.append(LegacyRequest(other, template, path, variant="method", **kw))
    return out


def _pair(method: str, template: str, path: str, **kw: Any) -> list[LegacyRequest]:
    """The canonical retired operation, its explicit trailing-slash alias, and (for
    RETIRED_VARIANTS) every other slash/dot/encoding/case/method spelling."""
    slash_path = path.replace("?", "/?", 1) if "?" in path else path + "/"
    return [
        LegacyRequest(method, template, path, **kw),
        LegacyRequest(method, template + "/", slash_path, **kw),
        *_variants(method, template, path, **kw),
    ]


def retired_requests(token: str = SENTINEL, family: str = FAMILY) -> list[LegacyRequest]:
    t = token
    requests = [
        *_pair("GET", "/invitations/lookup", f"/invitations/lookup?token={t}"),
        *_pair(
            "POST",
            "/invitations/accept",
            "/invitations/accept",
            body={"token": t, "challenge_id": None, "code": "123456"},
        ),
        *_pair("POST", "/auth/email/verify-link", "/auth/email/verify-link", body={"token": t}),
        *_pair("POST", "/inbound/confirm-sender", "/inbound/confirm-sender", body={"token": t}),
        *_pair("GET", "/shared/report/{token}/meta", f"/shared/report/{t}/meta"),
        *_pair("GET", "/shared/report/{token}", f"/shared/report/{t}?pw={t}"),
        *_pair("GET", "/shared/intake/{token}/meta", f"/shared/intake/{t}/meta"),
        *_pair("GET", "/shared/intake/{token}", f"/shared/intake/{t}?pw={t}"),
        *_pair(
            "POST",
            "/shared/intake/{token}",
            f"/shared/intake/{t}",
            body={"answers": {}, "password": t},
        ),
        *_pair("GET", "/shared/{token}/meta", f"/shared/{t}/meta"),
        *_pair("GET", "/shared/{token}", f"/shared/{t}?pw={t}&download=1"),
    ]
    # The retired links whose tombstones the loaded extension registers.
    if (extension := hosted_cases("retired_link_cases")) is not None:
        for method, template, path, body in extension.retired_links(t, family):
            requests += _pair(method, template, path, body=body)
    return requests


RETIRED_REQUESTS = retired_requests()
# The registered operations (canonical + explicit slash alias); the variants are spellings.
RETIRED_TEMPLATES = frozenset((r.method, r.template) for r in RETIRED_REQUESTS if not r.variant)

# The compound invitation envelope the browser built from both former fragment
# spellings (``#invite_token=…&challenge_id=…&proof_token=…[&mode=…]`` and
# ``#token=<offer>&challenge_id=…&proof_token=…``) — web/src/lib/capabilityTransport.ts
# inviteFromFragment serialised both into the SAME strictly keyed JSON string, posted as
# the scalar ``token`` of ``POST /capabilities/open``. Fictional values.
_CHALLENGE = "00000000-0000-4000-8000-000000000000"


def _envelope(mode: str | None) -> str:
    value = {
        "invite_token": SENTINEL + "o",
        "proof_token": SENTINEL + "p",
        "challenge_id": _CHALLENGE,
    }
    if mode:
        value["mode"] = mode
    return json.dumps(value)


P05_COMPOUND_OPEN_REQUESTS = tuple(
    {"purpose": "invite", "token": _envelope(mode)} for mode in (None, "create", "existing")
)

# Shared routes: the modern request is handle-based, and the PRESENCE of a retired body key
# (whatever its value) is the old transport.
RETIRED_BODY_BRANCHES = (
    ("/auth/register-and-accept", "token"),
    ("/auth/register-and-graduate", "token"),
    ("/invitations/accept/start", "token"),
    ("/auth/invitations/verify", "invite_token"),
    ("/auth/invitations/verify", "proof_token"),
    ("/auth/signin-link/exchange", "token"),
    ("/capabilities/invite/accept", "proof_token"),
)
