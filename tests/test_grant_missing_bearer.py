"""A grant header that arrives without a bearer token is a typed 400, never a 500.

``resolve_vault_bundle_for_family`` raised a bare ``VaultGrantError`` here, which no exception
handler maps, so the request ended in the generic 500 instead of ``vault_grant_invalid``.
"""

from __future__ import annotations

import time
import uuid

import pytest
from fastapi import HTTPException

from app.security.grant_context import (
    GrantRequestContext,
    _grant_ctx,
    peek_vault_bundle_for_family,
    resolve_vault_bundle_for_family,
)


def test_a_grant_without_a_bearer_is_a_typed_400():
    ctx = GrantRequestContext(
        grant_header="some-grant",
        method="GET",
        path="/x",
        received_at=int(time.time()),
    )
    tok = _grant_ctx.set(ctx)
    try:
        with pytest.raises(HTTPException) as caught:
            resolve_vault_bundle_for_family(uuid.uuid4())
        assert caught.value.status_code == 400
        assert caught.value.detail["code"] == "vault_grant_invalid"
        # A peek still reads it as "not unlocked here", as before.
        assert peek_vault_bundle_for_family(uuid.uuid4()) is None
    finally:
        ctx.clear()
        _grant_ctx.reset(tok)
