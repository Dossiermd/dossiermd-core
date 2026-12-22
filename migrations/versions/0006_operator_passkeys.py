"""let an operator keep several passkeys and manage them in the console

An operator had one passkey at most. Now each has its own name, the per-operator uniqueness
becomes a plain index, and the challenge and receipt checks admit the operator's own account
changes: a new password, and adding or removing a passkey.

Revision ID: 0006_operator_passkeys
Revises: 0005_report_schedule_failures
Create Date: 2026-12-22
"""

from __future__ import annotations

from alembic import op

revision = "0006_operator_passkeys"
down_revision = "0005_report_schedule_failures"
branch_labels = None
depends_on = None

_OLD_STEP_UP = (
    "'operator_manage', 'operator_factor_reset', 'retention_change', 'audit_prune', "
    "'destructive', 'security_response', 'patient_erase', 'agent_key'"
)
_NEW_STEP_UP = f"{_OLD_STEP_UP}, 'own_password', 'own_passkey_add', 'own_passkey_remove'"


def _binding(step_up: str) -> str:
    return (
        "(purpose = 'enrollment' AND capability_id IS NOT NULL AND session_id IS NULL "
        "AND password_fingerprint IS NOT NULL AND step_up_purpose IS NULL "
        "AND step_up_target IS NULL) OR "
        "(purpose = 'signin' AND capability_id IS NULL AND session_id IS NULL "
        "AND password_fingerprint IS NOT NULL AND step_up_purpose IS NULL "
        "AND step_up_target IS NULL) OR "
        "(purpose = 'step_up' AND capability_id IS NULL AND session_id IS NOT NULL "
        "AND password_fingerprint IS NULL AND step_up_target IS NOT NULL "
        f"AND step_up_purpose IN ({step_up}))"
    )


_PASSKEY_ADD = (
    " OR (purpose = 'passkey_add' AND capability_id IS NULL AND session_id IS NOT NULL "
    "AND password_fingerprint IS NULL AND step_up_purpose IS NULL "
    "AND step_up_target IS NULL)"
)


def _replace_check(table: str, name: str, condition: str) -> None:
    op.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {name}")
    op.execute(f"ALTER TABLE {table} ADD CONSTRAINT {name} CHECK ({condition})")


def upgrade() -> None:
    op.execute(
        "ALTER TABLE admin_webauthn_credentials "
        "ADD COLUMN IF NOT EXISTS label VARCHAR(64) DEFAULT 'Passkey' NOT NULL"
    )
    op.execute(
        "ALTER TABLE admin_webauthn_credentials "
        "DROP CONSTRAINT IF EXISTS admin_webauthn_credentials_admin_user_id_key"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_admin_webauthn_credentials_admin_user_id "
        "ON admin_webauthn_credentials (admin_user_id)"
    )
    _replace_check(
        "admin_webauthn_challenges",
        "ck_admin_challenge_purpose",
        "purpose IN ('signin', 'enrollment', 'step_up', 'passkey_add')",
    )
    _replace_check(
        "admin_webauthn_challenges",
        "ck_admin_challenge_binding",
        _binding(_NEW_STEP_UP) + _PASSKEY_ADD,
    )
    _replace_check(
        "admin_step_up_receipts", "ck_admin_receipt_purpose", f"purpose IN ({_NEW_STEP_UP})"
    )


def downgrade() -> None:
    # Challenges and receipts live 300 seconds; the older checks can't hold the new ones.
    op.execute("DELETE FROM admin_step_up_receipts WHERE purpose LIKE 'own_%'")
    op.execute(
        "DELETE FROM admin_webauthn_challenges "
        "WHERE purpose = 'passkey_add' OR step_up_purpose LIKE 'own_%'"
    )
    # The older API can't answer these notice kinds. The audit log keeps the changes.
    op.execute(
        "DELETE FROM admin_security_notices "
        "WHERE kind IN ('password_change', 'passkey_added', 'passkey_removed')"
    )
    _replace_check(
        "admin_step_up_receipts", "ck_admin_receipt_purpose", f"purpose IN ({_OLD_STEP_UP})"
    )
    _replace_check(
        "admin_webauthn_challenges", "ck_admin_challenge_binding", _binding(_OLD_STEP_UP)
    )
    _replace_check(
        "admin_webauthn_challenges",
        "ck_admin_challenge_purpose",
        "purpose IN ('signin', 'enrollment', 'step_up')",
    )
    op.execute("DROP INDEX IF EXISTS ix_admin_webauthn_credentials_admin_user_id")
    # Fails, rather than choosing which passkey to delete, while an operator holds several.
    op.execute(
        "ALTER TABLE admin_webauthn_credentials "
        "ADD CONSTRAINT admin_webauthn_credentials_admin_user_id_key UNIQUE (admin_user_id)"
    )
    op.execute("ALTER TABLE admin_webauthn_credentials DROP COLUMN IF EXISTS label")
