"""The session test harness is realm-aware: patient and operator chains carry their own
issuer, as production and staging require, so the harness would also deploy under them."""

import pytest

from app.config import Settings
from app.services import sessions as core
from tests.session_cases import AUDIENCES, ISSUERS, POLICY_SETTINGS, harness_policy

_STRONG_JWT = "a-strong-random-secret-value-0123456789"


def _production(**overrides):
    return Settings(
        **(
            dict(
                POLICY_SETTINGS,
                browser_user_origins=[ISSUERS["user"]],
                browser_admin_origins=[ISSUERS["admin"]],
                admin_console_origin=ISSUERS["admin"],
                cors_origins=[ISSUERS["user"], ISSUERS["admin"]],
                email_backend="smtp",
                smtp_host="smtp.example.com",
                webauthn_rp_id="eu.dossiermd.com",
                webauthn_origins=ISSUERS["user"],
                environment="production",
                client_ip_mode="direct",
                jwt_secret=_STRONG_JWT,
                session_mode="enforce",
                signup_mode="invite",
                database_url="postgresql+asyncpg://dossiermd:test-db-password@db:5432/dossiermd",
                # Production requires zero-standing-key custody: TNO enforce, keys in the KMS
                # service, never a local master key.
                tno_mode="enforce",
                kms_backend="service",
                master_key="",
                kms_service_url="http://kms:8002",
                kms_service_token="svc-prod-token-" + "x" * 32,
                kms_probe_token="probe-prod-token-" + "y" * 32,
                auto_create_schema=False,
                sql_echo=False,
                web_base_url=ISSUERS["user"],
            )
            | overrides
        ),
        _env_file=None,
    )


def test_the_harness_realms_have_distinct_issuers_and_audiences():
    assert ISSUERS["user"] != ISSUERS["admin"]
    assert AUDIENCES["user"] != AUDIENCES["admin"]
    user, admin = harness_policy("user"), harness_policy("admin")
    assert user.issuer != admin.issuer
    assert user.audience != admin.audience
    assert user.deployment_epoch == admin.deployment_epoch
    assert user.region == admin.region


@pytest.mark.parametrize("realm", ["user", "admin"])
def test_the_harness_policy_is_what_its_settings_resolve_to(realm):
    """``session_case`` chains validate against settings pointed at the harness namespace."""
    resolved = core.session_policy(Settings(_env_file=None, **POLICY_SETTINGS), realm)
    policy = harness_policy(realm)
    assert (resolved.region, resolved.issuer, resolved.audience, resolved.deployment_epoch) == (
        policy.region,
        policy.issuer,
        policy.audience,
        policy.deployment_epoch,
    )


def test_the_harness_namespace_passes_production_issuer_validation():
    _production().validate_for_production()


def test_production_would_refuse_the_old_single_issuer_harness():
    with pytest.raises(RuntimeError) as exc:
        _production(auth_admin_issuer=ISSUERS["user"]).validate_for_production()
    assert "DM_AUTH_USER_ISSUER and DM_AUTH_ADMIN_ISSUER must differ." in str(exc.value)
