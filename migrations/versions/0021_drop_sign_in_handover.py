"""drop what the handover from the sign-in before server-side sessions stored

``auth_sessions.last_refreshed_at`` goes with it: nothing reads it, and the idle deadline and the
device's ``last_seen_at`` already say when a session was last used.

Revision ID: 0021_drop_sign_in_handover
Revises: 0020_drop_unused_columns
Create Date: 2026-12-23
"""

from __future__ import annotations

from alembic import op

revision = "0021_drop_sign_in_handover"
down_revision = "0020_drop_unused_columns"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DROP TABLE IF EXISTS legacy_refresh_exchanges")
    op.execute("ALTER TABLE auth_sessions DROP COLUMN IF EXISTS last_refreshed_at")
    op.execute("ALTER TABLE user_devices DROP COLUMN IF EXISTS legacy_refresh_allowed")


def downgrade() -> None:
    op.execute(
        "ALTER TABLE user_devices ADD COLUMN legacy_refresh_allowed boolean DEFAULT false NOT NULL"
    )
    op.execute(
        "ALTER TABLE auth_sessions "
        "ADD COLUMN last_refreshed_at timestamp with time zone DEFAULT now() NOT NULL"
    )
    op.execute("ALTER TABLE auth_sessions ALTER COLUMN last_refreshed_at DROP DEFAULT")
    op.execute(
        """
        CREATE TABLE legacy_refresh_exchanges (
            secret_hash character varying(64) NOT NULL,
            realm character varying NOT NULL,
            issuer character varying NOT NULL,
            source_expires_at timestamp with time zone NOT NULL,
            session_id uuid,
            exchanged_at timestamp with time zone NOT NULL,
            device_id uuid,
            device_epoch bigint,
            token_version integer NOT NULL,
            transport character varying NOT NULL,
            browser_context_id uuid,
            browser_epoch bigint,
            admin_install_hash character varying(64),
            accepted_request_id_hashes jsonb DEFAULT '[]'::jsonb NOT NULL,
            grace_until timestamp with time zone,
            retry_envelope bytea,
            id uuid NOT NULL,
            CONSTRAINT ck_legacy_exchange_accepted_limit CHECK (
        CASE
            WHEN (jsonb_typeof(accepted_request_id_hashes) = 'array'::text) THEN (jsonb_array_length(accepted_request_id_hashes) <= 32)
            ELSE false
        END),
            CONSTRAINT ck_legacy_exchange_browser_epoch CHECK ((browser_epoch >= 0)),
            CONSTRAINT ck_legacy_exchange_device_epoch CHECK ((device_epoch >= 0)),
            CONSTRAINT ck_legacy_exchange_realm CHECK (((realm)::text = ANY ((ARRAY['user'::character varying, 'admin'::character varying])::text[]))),
            CONSTRAINT ck_legacy_exchange_transport CHECK (((transport)::text = ANY ((ARRAY['native'::character varying, 'browser'::character varying])::text[])))
        )
        """
    )
    op.execute(
        """
        ALTER TABLE legacy_refresh_exchanges
            ADD CONSTRAINT legacy_refresh_exchanges_pkey PRIMARY KEY (id),
            ADD CONSTRAINT legacy_refresh_exchanges_secret_hash_key UNIQUE (secret_hash),
            ADD CONSTRAINT legacy_refresh_exchanges_browser_context_id_fkey
                FOREIGN KEY (browser_context_id) REFERENCES browser_auth_contexts(id)
                ON DELETE SET NULL,
            ADD CONSTRAINT legacy_refresh_exchanges_device_id_fkey
                FOREIGN KEY (device_id) REFERENCES user_devices(id) ON DELETE SET NULL,
            ADD CONSTRAINT legacy_refresh_exchanges_session_id_fkey
                FOREIGN KEY (session_id) REFERENCES auth_sessions(id) ON DELETE SET NULL
        """
    )
