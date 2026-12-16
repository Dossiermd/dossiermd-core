"""Structural egress guard: every place in ``app/`` that reads a stored
document's or member photo's bytes is pinned here, each with the gate that covers it.

``EGRESS_ROUTES`` in tests/test_scan_gate.py proves the routes it lists refuse a pending or
blocked file; it can't see a NEW route that reads bytes without the gate. This test can: it
AST-walks ``app/`` for calls to the stored-byte readers (and raw references to the ciphertext
columns) and requires the set of call sites to equal ``ALLOWED`` exactly.
"""

from __future__ import annotations

import ast
from pathlib import Path

from tests.source_roots import python_sources

APP = Path(__file__).resolve().parent.parent / "app"

#: Functions that return (or wrap) a stored file's bytes or ciphertext.
READERS = frozenset(
    {
        "capture_servable_file",
        "capture_moveout_file",
        "decrypt_file_snapshot",
        "read_meal_photo",
        "load_meal_photo_ciphertext",
        "load_document_blob",
        "load_document_ciphertext",
        "load_photo_ciphertext",
        "zip_documents",
        "read_through_link",
        "read_collection_through_link",
        "_blob_chunks",
        "_inline_blob",
    }
)
#: Raw ciphertext columns: a ``select(Document.content_ciphertext)`` bypasses every reader.
COLUMNS = frozenset({("Document", "content_ciphertext"), ("FamilyMember", "photo_ciphertext")})

#: "module:enclosing.function" → why it is safe. "gated: …" names the gate in front of it.
ALLOWED: dict[str, str] = {
    "app.api.assistant:_decrypt_history": "internal: conversation message content_ciphertext is text, not a stored document; author/subject scoping precedes decrypt",
    "app.api.assistant:get_thread": "internal: conversation message content_ciphertext is JSON history, not a file; author/subject scoping precedes decrypt",
    "app.api.nutrition_estimate:estimate_food": "internal: authorized sanitized meal JPEG used for estimation, read_meal_photo validates bytes",
    "app.api.nutrition_estimate:get_meal_photo": "gated: family lookup then sanitized JPEG validation before 200/304",
    "app.services.file_snapshot:_capture_file": "gated: family lookup, crypto fence, refreshed locked undeferred row, scan gate and bounded copy in rollback-only savepoint; move-out alone admits pending transport",
    "app.services.meal_photo:read_meal_photo": "internal: audited sanitized JPEG reader with signature validation; no asynchronous scan enum",
    # Authenticated routes.
    "app.api.documents:download_document": "gated: capture_servable_file after family lookup (GET …/documents/{id}/content)",
    "app.api.documents:download_collection": "gated: require_collection_servable (…/download)",
    "app.api.v1.documents:download_document": "gated: family/private authority then capture_servable_file (GET /api/v1/…/content)",
    "app.api.members:get_member_photo": "gated: capture_servable_file then bytes classification before 200/304",
    # Public share links.
    "app.api.public:document_content_action": (
        "gated: require_link_servable before password; the capability POST alone (the "
        "token GET is retired); reader rechecks before decrypt"
    ),
    "app.services.share_link:read_through_link": "gated: servable_or_404 re-check before read",
    "app.services.share_link:read_collection_through_link": "gated: collection_servable re-check",
    "app.services.share_link:zip_documents": "gated: each frozen snapshot; pending aborts and discards ZIP, blocked omitted",
    # The reader chain itself.
    "app.services.documents:load_document_ciphertext": "internal: the DB-column reader",
    "app.services.documents:load_document_blob": "internal: backend-aware reader → column reader",
    "app.services.photo:load_photo_ciphertext": "internal: the photo ciphertext reader",
    # Processing.
    "app.services.documents:_read_document_parse": "internal: family-first is_servable/privacy snapshot before parse",
    "app.services.file_scan:_load.read_document": "internal: the scan itself reads pending bytes",
    "app.services.file_scan:_load.read_photo": "internal: the scan itself reads pending bytes",
    # Copies of record.
    "app.export.portable:_collect": (
        "gated: is_servable before each document/photo read (portable archive build); the "
        "move-out transport alone also carries pending bytes, re-stored pending on import. "
        "Meal photos have no scan state: sanitised on upload, warm-scanned per "
        "photo on import"
    ),
    "app.backup.archive:_inline_blob": "internal: bounded ciphertext reader over _blob_chunks",
    "app.backup.archive:preflight_backup": (
        "internal: shared v1/v2 encrypted copy of record, bounded ciphertext streams "
        "inside the backup snapshot"
    ),
}


def _visit(
    node: ast.AST, module: str, scope: tuple[str, ...], sites: set[str], aliases=None
) -> None:
    if aliases is None:
        aliases = {
            alias.asname or alias.name: alias.name
            for item in ast.walk(node)
            if isinstance(item, ast.ImportFrom)
            for alias in item.names
        }
    for child in ast.iter_child_nodes(node):
        inner = scope
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
            inner = (*scope, child.name)
        hit = False
        if isinstance(child, ast.Call):
            func = child.func
            name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
            hit = aliases.get(name, name) in READERS
        elif isinstance(child, ast.Attribute) and isinstance(child.ctx, ast.Load):
            hit = child.attr in {column for _, column in COLUMNS}
        if hit:
            sites.add(f"{module}:{'.'.join(scope) or '<module>'}")
        _visit(child, module, inner, sites, aliases)


def _call_sites() -> set[str]:
    sites: set[str] = set()
    for path, module in python_sources(APP.parent):
        if module.startswith("app.models."):
            continue  # the column definitions themselves
        tree = ast.parse(path.read_text(), filename=str(path))
        _visit(tree, module, (), sites)
    return sites


def test_every_stored_byte_reader_is_gated_or_explained():
    found = _call_sites()
    new = sorted(found - ALLOWED.keys())
    gone = sorted(ALLOWED.keys() - found)
    assert not new, (
        "New call sites read stored document/photo bytes: "
        f"{new}. Gate each with app.services.scan_gate (require_servable after the "
        "family-scoped lookup; servable_or_404 on a public path), add it to EGRESS_ROUTES in "
        "tests/test_scan_gate.py if it is a route, then add it to ALLOWED here with its reason."
    )
    assert not gone, f"ALLOWED lists call sites that no longer exist; remove them: {gone}"


def test_every_entry_has_a_reason():
    for site, reason in ALLOWED.items():
        assert reason.startswith(("gated: ", "internal: ")), site


def test_alias_and_instance_reads_cannot_hide_from_inventory():
    for source in (
        "from app.services.photo import load_photo_ciphertext as hidden\nasync def f(s, m):\n return await hidden(s, m)",
        "async def f(member):\n return member.photo_ciphertext",
        "async def f(document):\n return document.content_ciphertext",
        "async def f(s, m):\n return await service.load_photo_ciphertext(s, m)",
    ):
        sites = set()
        _visit(ast.parse(source), "app.probe", (), sites)
        assert sites == {"app.probe:f"}
