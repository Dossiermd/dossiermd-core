"""The test device's half of sharing: seal a copy, make its link, and open it again.

A family whose keys its devices hold cannot ask the server to read a report or a file for a
recipient (ADR-0061). The device seals the copy and the recipient's page opens it. Tests that
share the older way get both halves from here, in the shape they expect.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import uuid
from dataclasses import dataclass
from typing import Any

import httpx

from app.security import outward_seal as seal
from tests.device_emergency import EmergencyDevice

_SHARE = re.compile(
    r"(?P<report>/families/[^/]+/members/[^/]+/report-links)"
    r"|/families/[^/]+/(?P<files>documents|collections)/[^/]+/share-links"
)
_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


@dataclass
class SealedCopy:
    """What the link's address and the password message carry to a recipient."""

    k_link: bytes
    salt: bytes
    password: str | None


class SharingDevice(EmergencyDevice):
    """Mixed into ``DeviceTransport``, which supplies ``_send_sealed`` and ``_call``."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.copies: dict[str, SealedCopy] = {}
        self.handles: dict[str, SealedCopy] = {}

    async def _signed_in(
        self, request: httpx.Request, method: str, path: str, **sent: Any
    ) -> httpx.Response:
        """Another request of the same signed-in device, with a grant of its own."""
        headers = {
            k: v
            for k, v in request.headers.items()
            if k not in ("content-length", "content-type", "x-vault-grant", "idempotency-key")
        }
        url = request.url.copy_with(raw_path=path.encode())
        answer = await self._send_sealed(  # type: ignore[attr-defined]
            httpx.Request(method, url, headers=headers, **sent)
        )
        answer.request = request
        await answer.aread()
        return answer

    async def _share(
        self, request: httpx.Request, refused: httpx.Response
    ) -> httpx.Response | None:
        """Share a sealed copy where the server refused to read the original; None if this
        request was not a share."""
        match = _SHARE.fullmatch(request.url.path)
        if request.method != "POST" or match is None or refused.status_code != 409:
            return None
        if self._device(request) is None:  # type: ignore[attr-defined]
            return None  # a test that seals for itself
        await refused.aread()
        if "sealed_mint_required" not in refused.text:
            return None
        body = json.loads(request.content or b"{}")
        protect = body.pop("password_protect", True)
        body.pop("recipient_email", None)  # the server never holds a link it could mail
        prepared = await self._signed_in(
            request, "POST", f"{request.url.path}/prepare", json={**body, "password": protect}
        )
        if prepared.status_code != 201:
            return prepared
        copy = prepared.json()
        family = re.match(r"/families/[^/]+", request.url.path)[0]  # type: ignore[index]
        sent = SealedCopy(
            k_link=os.urandom(32),
            salt=os.urandom(16),
            password="".join(secrets.choice(_ALPHABET) for _ in range(12)) if protect else None,
        )
        keys = seal.password_keys(sent.password, sent.salt) if sent.password else None
        for position, blob_id in enumerate(copy["blob_ids"]):
            if match["report"]:
                content, kind, name = json.dumps(copy["report"]).encode(), "application/json", None
            else:
                file = await self._signed_in(
                    request,
                    "GET",
                    f"{family}/documents/{copy['document_ids'][position]}/content?for_sharing=true",
                )
                if file.status_code != 200:
                    return file
                content, kind = file.content, file.headers["content-type"]
                name = file.headers.get("content-disposition")
            envelope = seal.seal(
                purpose=copy["purpose"],
                blob_id=uuid.UUID(blob_id),
                plaintext=seal.frame(
                    seal.meta_json(
                        as_of=copy["as_of"], content_type=kind, filename=name, subject_label=None
                    ),
                    content,
                ),
                k_link=sent.k_link,
                pw_root=keys.pw_root if keys else None,
            )
            stored = await self._signed_in(
                request, "PUT", f"{family}/outward-blobs/{blob_id}", content=envelope
            )
            if stored.status_code != 204:
                return stored
        links = "report-links" if match["report"] else "share-links"
        proof = (
            {"auth_salt": seal.b64u(sent.salt), "auth_verifier": seal.b64u(keys.verifier)}
            if keys
            else {}
        )
        done = await self._signed_in(
            request, "POST", f"{family}/{links}/{copy['link_id']}/activate", json=proof
        )
        if done.status_code != 200:
            return done
        link = done.json()
        self.copies[link["token"]] = sent
        listed = await self._signed_in(request, "GET", request.url.path)
        row = next((r for r in listed.json() if r["id"] == link["link_id"]), {})
        older = {
            **row,
            "id": link["link_id"],
            "token": link["token"],
            "url": link["url"],
            "password": sent.password,
            "password_protected": protect,
            "emailed": False,
        }
        return httpx.Response(201, json=older, request=request)

    async def _as_recipient(self, request: httpx.Request, answer: httpx.Response) -> httpx.Response:
        """The recipient's page: remember which copy a handle opens, and open sealed content."""
        path = request.url.path
        if path == "/capabilities/open" and answer.status_code == 200:
            await answer.aread()
            copy = self.copies.get(json.loads(request.content)["token"])
            if copy is not None:
                self.handles[answer.json()["handle"]] = copy
            return answer
        match = re.fullmatch(r"/capabilities/(report|document)/content", path)
        copy = self.handles.get(request.headers.get("x-capability-handle", ""))
        if match is None or copy is None or answer.status_code != 404:
            return answer
        given = request.headers.get("x-share-password")
        keys = seal.password_keys(given, copy.salt) if given and copy.password else None
        headers = {
            k: v
            for k, v in request.headers.items()
            if k not in ("content-length", "x-share-password")
        }
        if keys is not None:
            headers["x-share-auth"] = seal.b64u(keys.auth)
        url = request.url.copy_with(path=f"/capabilities/{match[1]}/sealed")
        sealed = await httpx.ASGITransport.handle_async_request(
            self,  # type: ignore[arg-type]
            httpx.Request("POST", url, headers=headers, json={}),
        )
        sealed.request = request
        await sealed.aread()
        if sealed.status_code != 200:
            return sealed
        meta, content = seal.unframe(
            seal.open_envelope(
                sealed.content, k_link=copy.k_link, pw_root=keys.pw_root if keys else None
            )
        )
        shown = {"content-type": meta["content_type"], "cache-control": "no-store"}
        if meta["filename"]:
            shown["content-disposition"] = meta["filename"]
        return httpx.Response(200, content=content, headers=shown, request=request)
