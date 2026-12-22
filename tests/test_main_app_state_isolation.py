"""Regression: a test's run of the real lifespan must not leak its dispatcher into later tests.

Before the autouse ``isolate_main_app_state`` fixture, ``tests/test_credential_security.py`` left a
dead ``ArqDispatcher`` on ``app.main.app.state`` and the next PAT upload on that xdist worker
(``test_parser_callsites::test_api_extraction_admission_evidence[PAT]``) failed to enqueue its parse.
"""

from __future__ import annotations

from app import db
from app.api.v1.state import get_v1_dispatcher
from app.main import app
from app.tasks import InlineDispatcher
from tests.main_app_state import LEAKABLE, preserved_main_app_state


def test_state_a_lifespan_set_is_undone_on_exit():
    leaked = object()
    with preserved_main_app_state():
        app.state.dispatcher = leaked
        assert get_v1_dispatcher() is leaked
    assert getattr(app.state, "dispatcher", None) is not leaked
    assert isinstance(get_v1_dispatcher(), InlineDispatcher)


def test_state_attributes_that_did_not_exist_are_removed_again():
    with preserved_main_app_state():
        before = {n for n in LEAKABLE if hasattr(app.state, n)}
        for name in LEAKABLE:
            setattr(app.state, name, object())
    assert {n for n in LEAKABLE if hasattr(app.state, n)} == before


def test_a_session_factory_put_back_too_late_is_undone_on_exit():
    """``pg_client`` ends before the ``monkeypatch`` that wrapped its session factory, so the undo
    leaves that client's factory behind, and with it an engine tied to a finished event loop."""
    original = db.SessionLocal
    with preserved_main_app_state():
        db.SessionLocal = object()
    assert db.SessionLocal is original


def test_a_harness_patch_with_raising_false_undoes_cleanly(monkeypatch):
    """The upload harness patches the dispatcher in with ``raising=False``; fixture teardown order
    must let its monkeypatch undo run before the isolation fixture's cleanup (else a KeyError at
    teardown, reported as an ERROR on this test)."""
    monkeypatch.setattr(app.state, "dispatcher", object(), raising=False)
