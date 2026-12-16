"""Regression tests for the zero-standing-key backend hygiene."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.config import Settings
from app.models.audit import RETENTION_SECURITY, AuditAction, retention_class_for
from app.security.vault_grant import (
    VaultGrantError,
    VaultKeyBundle,
    seal_vault_grant,
    sign_grant_epoch,
    verify_grant_epoch,
)
from app.security.xwing import xwing_keygen_derand

_REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_signed_epoch(*, kid: str, issued_at: int, expires_at: int):
    id_key = Ed25519PrivateKey.generate()
    kp = xwing_keygen_derand(b"\x11" * 32)
    return sign_grant_epoch(
        kid=kid,
        issued_at=issued_at,
        expires_at=expires_at,
        epoch_public_key=kp.public_key,
        identity_private_key=id_key,
    )


def test_verify_grant_epoch_rejects_expired_magic_kid_with_wall_clock_and_explicit_now() -> None:
    epoch = _make_signed_epoch(
        kid="0011223344556677",
        issued_at=1_700_000_000,
        expires_at=1_700_003_600,
    )
    # Wall-clock check must NOT bypass expiry for the historical vector kid.
    with pytest.raises(VaultGrantError, match="expired"):
        verify_grant_epoch(epoch)
    # Explicit now past expiry (+300s skew) must also fail.
    with pytest.raises(VaultGrantError, match="expired"):
        verify_grant_epoch(epoch, now=1_700_003_901)
    # Explicit now inside the validity window succeeds.
    verify_grant_epoch(epoch, now=1_700_001_000)


def test_verify_grant_epoch_rejects_low_timestamp_bypass_with_wall_clock_and_explicit_now() -> None:
    epoch = _make_signed_epoch(
        kid="aabbccddeeff0011",
        issued_at=1_000,
        expires_at=4_600,
    )
    # Wall-clock check must NOT bypass expiry when expires_at <= 1e9.
    with pytest.raises(VaultGrantError, match="expired"):
        verify_grant_epoch(epoch)
    with pytest.raises(VaultGrantError, match="expired"):
        verify_grant_epoch(epoch, now=5_000)
    # Explicit now inside the validity window succeeds.
    verify_grant_epoch(epoch, now=2_000)


def test_seal_vault_grant_checks_epoch_against_grant_timestamp() -> None:
    epoch = _make_signed_epoch(
        kid="0011223344556677",
        issued_at=1_000,
        expires_at=4_600,
    )
    bundle = VaultKeyBundle(
        family_id=uuid.uuid4(),
        key_epoch=1,
        dk_standard=bytearray(b"\x22" * 32),
    )
    with pytest.raises(VaultGrantError, match="expired"):
        seal_vault_grant(
            epoch=epoch,
            bundle=bundle,
            bearer_token="tok",
            method="GET",
            path="/families",
            timestamp=5_000,
        )
    sealed = seal_vault_grant(
        epoch=epoch,
        bundle=bundle,
        bearer_token="tok",
        method="GET",
        path="/families",
        timestamp=2_000,
    )
    assert isinstance(sealed, str) and len(sealed) > 100


def test_sev_snp_removed_from_backend_config() -> None:
    assert not (_REPO_ROOT / "app" / "security" / "sev_snp.py").exists()
    for removed_field in (
        "seal_driver",
        "sev_snp_device_path",
        "sev_snp_expected_measurement_hex",
        "sev_snp_vcek_cert_pem",
        "khs_identity_seed",
    ):
        assert removed_field not in Settings.model_fields


def test_strict_mode_change_audit_action_is_security_class() -> None:
    assert AuditAction.strict_mode_change.value == "strict_mode_change"
    assert retention_class_for(AuditAction.strict_mode_change) == RETENTION_SECURITY
