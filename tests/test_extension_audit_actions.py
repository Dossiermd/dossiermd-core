"""An extension's audit actions extend AuditAction; a clash with a core value is refused."""

from __future__ import annotations

import pytest

from app import extensions
from app.extensions import Extension, ExtensionError, extension_audit_actions


def test_an_extension_may_not_redefine_a_core_audit_action(monkeypatch: pytest.MonkeyPatch) -> None:
    clash = Extension(
        api_version=extensions.EXTENSION_API_VERSION, audit_actions=(("login", True),)
    )
    monkeypatch.setattr(extensions, "loaded_extensions", lambda: (("clash", clash),))
    with pytest.raises(ExtensionError, match="redefines the audit action 'login'"):
        extension_audit_actions({"login"})


def test_extension_audit_actions_keep_their_order(monkeypatch: pytest.MonkeyPatch) -> None:
    extra = Extension(
        api_version=extensions.EXTENSION_API_VERSION,
        audit_actions=(("example_one", False), ("example_two", True)),
    )
    monkeypatch.setattr(extensions, "loaded_extensions", lambda: (("extra", extra),))
    assert extension_audit_actions({"login"}) == (("example_one", False), ("example_two", True))
