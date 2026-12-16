"""Screening variants never change the password used for authentication."""

import hashlib
import unicodedata

import pytest

from app.security import password_policy as policy


@pytest.fixture(autouse=True)
def synthetic_corpus(monkeypatch):
    monkeypatch.setattr(
        policy,
        "common_password_hashes",
        lambda: frozenset(
            {
                hashlib.sha256(b"harbor lantern").digest(),
            }
        ),
    )


@pytest.mark.parametrize(
    "candidate,code",
    [
        ("harbor lantern", "password_too_common"),
        ("  harbor lantern  ", "password_too_common"),
        ("ＨＡＲＢＯＲ ＬＡＮＴＥＲＮ", "password_too_common"),
        ("Leonie2026!!!", "password_contains_context"),
        ("dossiermd-2026", "password_contains_context"),
        ("leonie-DOSSIER-leonie", "password_contains_context"),
        ("!! 赵明芳芳-２０２６ !!", "password_contains_context"),
        ("$+Leonie+$2026", "password_contains_context"),
        ("dossiermddossier", "password_contains_context"),
        ("short", "password_length"),
        ("x" * 11, "password_length"),
        ("x" * 257, "password_length"),
        ("\ud800" * 12, "password_length"),
    ],
)
def test_rejects_only_declared_classes(candidate, code):
    with pytest.raises(policy.PasswordPolicyError) as exc:
        policy.validate_new_password(
            candidate, email="leonie@fiction.example", display_name="Leonie 赵明芳芳"
        )
    assert exc.value.code == str(exc.value) == code
    assert candidate not in str(exc.value)


@pytest.mark.parametrize(
    "candidate",
    [
        "Leonie sails under velvet clouds",
        "harbor lantern freely seven quilts",
        "123456789012",
        "x" * 12,
        "x" * 256,
        "🪁" * 256,
        "fiction2026!!!",
        "ann-20262026",
        "leonieY2026!!",
    ],
)
def test_accepts_independent_phrases_and_boundaries(candidate):
    policy.validate_new_password(
        candidate, email="leonie.ann@fiction.example", display_name="Leonie"
    )


def test_numeric_local_part_and_unicode_number_runs():
    with pytest.raises(policy.PasswordPolicyError, match="password_contains_context"):
        policy.validate_new_password(
            "--１２３４--2026", email="1234@fiction.example", display_name="User"
        )
    with pytest.raises(policy.PasswordPolicyError, match="password_contains_context"):
        policy.validate_new_password(
            "Mira1234!!!!", email="mira1234@fiction.example", display_name="User"
        )


def test_membership_precedes_context(monkeypatch):
    monkeypatch.setattr(
        policy,
        "common_password_hashes",
        lambda: frozenset(
            {
                hashlib.sha256(b"leonie2026!!!").digest(),
            }
        ),
    )
    with pytest.raises(policy.PasswordPolicyError, match="password_too_common"):
        policy.validate_new_password(
            "Leonie2026!!!", email="leonie@fiction.example", display_name="Leonie"
        )


def test_nfkc_and_casefold_match_without_a_second_normalization(monkeypatch):
    normalized = unicodedata.normalize("NFKC", "Éléonore straße").casefold()
    monkeypatch.setattr(
        policy,
        "common_password_hashes",
        lambda: frozenset(
            {
                hashlib.sha256(normalized.encode()).digest(),
            }
        ),
    )
    with pytest.raises(policy.PasswordPolicyError, match="password_too_common"):
        policy.validate_new_password(
            "E\u0301LE\u0301ONORE STRASSE", email="user@fiction.example", display_name="User"
        )
