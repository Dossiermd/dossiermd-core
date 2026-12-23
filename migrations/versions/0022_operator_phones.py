"""let an operator pair a phone that signs in with its own key

An operator credential is now a passkey or a phone; a phone also records its last password proof.
A one-use code says which of the two it adds, and a phone's sign-in challenge names the one phone
that may answer it.

Revision ID: 0022_operator_phones
Revises: 0021_drop_sign_in_handover
Create Date: 2026-12-23
"""

from __future__ import annotations

from alembic import op

revision = "0022_operator_phones"
down_revision = "0021_drop_sign_in_handover"
branch_labels = None
depends_on = None

_OLD_STEP_UP = (
    "'operator_manage', 'operator_factor_reset', 'retention_change', 'audit_prune', "
    "'destructive', 'security_response', 'patient_erase', 'agent_key', 'own_password', "
    "'own_passkey_add', 'own_passkey_remove'"
)
_NEW_STEP_UP = f"{_OLD_STEP_UP}, 'own_phone_add'"
_OLD_PURPOSES = "'signin', 'enrollment', 'step_up', 'passkey_add'"


def _binding(registration: str, step_up: str) -> str:
    return (
        f"({registration} AND capability_id IS NOT NULL AND session_id IS NULL "
        "AND password_fingerprint IS NOT NULL AND step_up_purpose IS NULL "
        "AND step_up_target IS NULL) OR "
        "(purpose = 'signin' AND capability_id IS NULL AND session_id IS NULL "
        "AND password_fingerprint IS NOT NULL AND step_up_purpose IS NULL "
        "AND step_up_target IS NULL) OR "
        "(purpose = 'step_up' AND capability_id IS NULL AND session_id IS NOT NULL "
        "AND password_fingerprint IS NULL AND step_up_target IS NOT NULL "
        f"AND step_up_purpose IN ({step_up})) OR "
        "(purpose = 'passkey_add' AND capability_id IS NULL AND session_id IS NOT NULL "
        "AND password_fingerprint IS NULL AND step_up_purpose IS NULL "
        "AND step_up_target IS NULL)"
    )


_PHONE_SIGNIN = (
    " OR (purpose = 'phone_signin' AND capability_id IS NULL AND session_id IS NULL "
    "AND password_fingerprint IS NULL AND step_up_purpose IS NULL "
    "AND step_up_target IS NULL)"
)


def _replace_check(table: str, name: str, condition: str) -> None:
    op.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {name}")
    op.execute(f"ALTER TABLE {table} ADD CONSTRAINT {name} CHECK ({condition})")


def upgrade() -> None:
    op.execute(
        "ALTER TABLE admin_webauthn_credentials "
        "ADD COLUMN IF NOT EXISTS kind VARCHAR(8) DEFAULT 'passkey' NOT NULL, "
        "ADD COLUMN IF NOT EXISTS password_fingerprint VARCHAR(64), "
        "ADD COLUMN IF NOT EXISTS password_proved_at TIMESTAMP WITH TIME ZONE"
    )
    _replace_check(
        "admin_webauthn_credentials",
        "ck_admin_credential_kind",
        "(kind = 'passkey' AND password_fingerprint IS NULL AND password_proved_at IS NULL) OR "
        "(kind = 'phone' AND password_fingerprint IS NOT NULL AND password_proved_at IS NOT NULL)",
    )
    op.execute(
        "ALTER TABLE admin_enrollment_capabilities "
        "ADD COLUMN IF NOT EXISTS kind VARCHAR(16) DEFAULT 'enrollment' NOT NULL"
    )
    _replace_check(
        "admin_enrollment_capabilities",
        "ck_admin_capability_kind",
        "kind IN ('enrollment', 'phone')",
    )
    op.execute(
        "ALTER TABLE admin_webauthn_challenges ADD COLUMN IF NOT EXISTS credential_id UUID "
        "REFERENCES admin_webauthn_credentials (id) ON DELETE CASCADE"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_admin_webauthn_challenges_credential_id "
        "ON admin_webauthn_challenges (credential_id)"
    )
    _replace_check(
        "admin_webauthn_challenges",
        "ck_admin_challenge_purpose",
        f"purpose IN ({_OLD_PURPOSES}, 'phone_add', 'phone_signin')",
    )
    _replace_check(
        "admin_webauthn_challenges",
        "ck_admin_challenge_binding",
        _binding("purpose IN ('enrollment', 'phone_add')", _NEW_STEP_UP) + _PHONE_SIGNIN,
    )
    _replace_check(
        "admin_webauthn_challenges",
        "ck_admin_challenge_credential",
        "(credential_id IS NOT NULL) = (purpose = 'phone_signin')",
    )
    _replace_check(
        "admin_step_up_receipts", "ck_admin_receipt_purpose", f"purpose IN ({_NEW_STEP_UP})"
    )


def downgrade() -> None:
    # The older API would take a phone for a passkey, so phones and all they started go. The
    # audit log keeps the changes. Deleting a phone ends its sessions' assurance with it.
    op.execute("DELETE FROM admin_step_up_receipts WHERE purpose = 'own_phone_add'")
    op.execute(
        "DELETE FROM admin_webauthn_challenges "
        "WHERE purpose IN ('phone_add', 'phone_signin') OR step_up_purpose = 'own_phone_add'"
    )
    op.execute("DELETE FROM admin_enrollment_capabilities WHERE kind = 'phone'")
    op.execute("DELETE FROM admin_webauthn_credentials WHERE kind = 'phone'")
    op.execute("DELETE FROM admin_security_notices WHERE kind = 'phone_added'")
    _replace_check(
        "admin_step_up_receipts", "ck_admin_receipt_purpose", f"purpose IN ({_OLD_STEP_UP})"
    )
    op.execute(
        "ALTER TABLE admin_webauthn_challenges "
        "DROP CONSTRAINT IF EXISTS ck_admin_challenge_credential"
    )
    _replace_check(
        "admin_webauthn_challenges",
        "ck_admin_challenge_binding",
        _binding("purpose = 'enrollment'", _OLD_STEP_UP),
    )
    _replace_check(
        "admin_webauthn_challenges", "ck_admin_challenge_purpose", f"purpose IN ({_OLD_PURPOSES})"
    )
    op.execute("ALTER TABLE admin_webauthn_challenges DROP COLUMN IF EXISTS credential_id")
    op.execute(
        "ALTER TABLE admin_enrollment_capabilities "
        "DROP CONSTRAINT IF EXISTS ck_admin_capability_kind, DROP COLUMN IF EXISTS kind"
    )
    op.execute(
        "ALTER TABLE admin_webauthn_credentials "
        "DROP CONSTRAINT IF EXISTS ck_admin_credential_kind, DROP COLUMN IF EXISTS kind, "
        "DROP COLUMN IF EXISTS password_fingerprint, DROP COLUMN IF EXISTS password_proved_at"
    )
