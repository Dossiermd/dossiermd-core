"""The server's side of the create list: every POST route is classified, with a real receipt kind."""

import re
from pathlib import Path

from fastapi.routing import APIRoute, iter_route_contexts

from app.models.idempotency import IdempotencyKey
from app.services.idempotency import FORM_KINDS, QUEUE_KINDS
from tests.form_write_manifest import KEYED_MODES, server_operations

ROOT = Path(__file__).resolve().parents[1]


def test_every_backend_post_and_journal_put_is_classified():
    from app.api.v1 import api_v1
    from app.main import app

    # The mounted routes, not the OpenAPI document: a POST hidden from the schema (the patient
    # connector's OAuth endpoints) is still a write.
    live = {
        (method, prefix + route.path_format)
        for routes, prefix in ((app.routes, ""), (api_v1.routes, "/api/v1"))
        for route in iter_route_contexts(routes)
        if isinstance(route.original_route, APIRoute)
        for method in route.methods
        if method == "POST" or method == "PUT" and route.path_format.endswith("/journal-entries")
    }
    assert set(server_operations()) == live


def test_adopted_kinds_use_registered_receipts():
    missing = []
    for (_, path), (mode, kind) in server_operations().items():
        if mode not in KEYED_MODES:
            continue
        if kind == "intake_public":
            # Its receipt belongs to the link. The legacy token route and its handle twin share it.
            assert path in {"/shared/intake/{token}", "/capabilities/intake/submit"}
            continue
        if kind not in (QUEUE_KINDS if mode == "queue" else FORM_KINDS):
            missing.append(kind)
        assert len(kind) + 33 <= IdempotencyKey.__table__.c.endpoint.type.length
    # Supplement deliberately gets supplement the durable queue horizon too.
    assert FORM_KINDS & QUEUE_KINDS == {"supplement"}
    assert not missing, sorted(missing)


def test_form_endpoint_literals_are_registered():
    for file in (ROOT / "app/api").rglob("*.py"):
        for kind in re.findall(r'form_endpoint\("([a-z_]+)"', file.read_text()):
            assert kind in FORM_KINDS, (file, kind)
