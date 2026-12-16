"""Application configuration.

All settings are read from the environment (prefix ``DM_``) or a local ``.env``
file. Security-relevant values (``master_key``, ``jwt_secret``) MUST be set
explicitly outside development — see ``validate_for_production``.
"""

from __future__ import annotations

import base64
import binascii
import hmac
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from email.utils import parseaddr
from functools import lru_cache
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import (
    EmailStr,
    Field,
    SecretStr,
    TypeAdapter,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from app.services.proxy_peers import parse_peer_specs

_DNS_NAME = re.compile(
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*"
)


_SECOPS_FEEDS = frozenset({"feodo", "drop", "tor"})
_HHMM = r"(?:[01][0-9]|2[0-3]):[0-5][0-9]"
_SECOPS_BACKUP_WINDOW = re.compile(rf"{_HHMM}-{_HHMM}")
# A sender must be an address on a real mail domain: the same `EmailStr` rule
# security monitoring uses, which refuses empty values and the
# special-use domains (.local, .localhost, .invalid, .test, .arpa, .onion). Deployment tooling
# may mirror it as an approximation; this check is the authority.
_SENDER = TypeAdapter(EmailStr)
_SECOPS_ALERT_EMAIL = re.compile(r"""[^@\s,;"'()<>\[\]{}]+@[^@\s,;"'()<>\[\]{}]+""")


def _is_usable_https_url(value: str) -> bool:
    try:
        parts = urlsplit(value)
        return (
            parts.scheme == "https"
            and bool(parts.hostname)
            and parts.username is None
            and parts.password is None
            and parts.port != 0
        )
    except ValueError:
        return False


# Environments where an http://localhost operator console is allowed.
_DEVELOPMENT_ENVIRONMENTS = frozenset({"development"})

# The JWT secret every copy of this repository ships (`jwt_secret`'s default, and once
# `.env.example`'s value). Anyone who has read the source can sign tokens with it, so it is
# refused at startup in every environment, development included.
PUBLISHED_JWT_SECRET = "dev-only-change-me"  # noqa: S105 - the published value, refused
# The fixed test-only secrets the test suite and the CI workflows use. They are in the source
# too, so production and staging refuse them (development and the tests still run with them).
# Twin: kms/main.py `_PUBLISHED_TEST_MASTER_KEY`.
PUBLISHED_TEST_MASTER_KEY = "DossierMDTestOnlyMasterKeyNotARealSecret000="
PUBLISHED_TEST_JWT_SECRETS = frozenset(
    {
        "ci-test-only-jwt-secret-not-a-real-secret-0",  # noqa: S105 - published, refused
        "dossiermd-test-only-jwt-secret-not-a-real-secret",  # noqa: S105 - published, refused
    }
)
_GENERATE_RANDOM_VALUE = '  python -c "import secrets; print(secrets.token_urlsafe(48))"'
_GENERATE_MASTER_KEY = (
    '  python -c "import os,base64;print(base64.b64encode(os.urandom(32)).decode())"'
)

# A master key with fewer than this many distinct byte values is refused at startup, in every
# environment. That catches the all-zero key CI used to publish (`AAAA…A=`), every
# single-repeated-byte key and short repeating patterns (`0101…`, `abcdabcd…`), while a key
# from os.urandom(32) has fewer than 8 distinct bytes with probability below 2^-120 — so the
# rule never refuses a genuinely random key. It is a floor against published or hand-typed
# keys, not an entropy estimate. Twin: kms/main.py `_MIN_DISTINCT_KEY_BYTES` (the key service
# ships without app/, so it keeps its own copy), and the docs Config lab
# (devdocs/src/components/playground/config/checks.ts `degenerateKey`).
MIN_DISTINCT_KEY_BYTES = 8


def degenerate_master_key_problem(key: bytes) -> str | None:
    """The startup refusal for a decoded 32-byte master key that is degenerate, else None."""
    if len(set(key)) >= MIN_DISTINCT_KEY_BYTES:
        return None
    return (
        "DM_MASTER_KEY is a degenerate key (fewer than "
        f"{MIN_DISTINCT_KEY_BYTES} distinct byte values, e.g. all zeros) and protects "
        "nothing. Generate one with:\n" + _GENERATE_MASTER_KEY + "\n"
        "Data already wrapped under the old key moves to the new one with "
        "`python -m app.cli rewrap-master --new-key <new key>`."
    )


@dataclass(frozen=True)
class OperatorConsole:
    """The one trusted operator console origin and what WebAuthn/browser policy derive from it."""

    origin: str
    rp_id: str
    webauthn_origins: tuple[str, ...]
    browser_origins: tuple[str, ...]


class Settings(BaseSettings):
    # Boot refusals reach the logs, and a rejected value can be a secret or an email.
    model_config = SettingsConfigDict(
        env_file=".env",
        env_prefix="DM_",
        extra="ignore",
        case_sensitive=False,
        hide_input_in_errors=True,
    )

    app_name: str = "DossierMD"
    # An unknown value refuses to start: a typo such as "prod" must not skip every production
    # check. Case and surrounding spaces are ignored.
    environment: Literal["development", "test", "staging", "production"] = "development"
    deployment_kind: Literal["hosted", "self_hosted"] = "self_hosted"
    # The operator's own name for where this deployment runs; any short label, or none.
    deployment_region: str | None = None
    debug: bool = False
    # Dev registration only; the outer backend guard still denies HTTP docs.
    development_docs: bool = False
    password_hibp_enabled: bool = False
    # SQLAlchemy statement echo. DECOUPLED from `debug`: echo logs every bound
    # parameter — including *_ciphertext blobs, Argon2 password hashes, emails, and
    # Tier-0 PHI — so it must never be on by default or in production. Off unless a
    # developer explicitly opts in locally (refused in production below).
    sql_echo: bool = False

    # --- Database -----------------------------------------------------------
    # No password in the default: a published password is one every reader of the source
    # knows. Compose builds the URL from DM_POSTGRES_PASSWORD; a native setup sets it in full.
    database_url: str = "postgresql+asyncpg://dossiermd@localhost:5432/dossiermd"
    # Recreate tables from metadata on startup. DEV ONLY; production uses Alembic.
    auto_create_schema: bool = True

    # Connection pool. The API and worker run as SEPARATE processes, each with its own
    # pool — size them per-role (set DM_DB_ROLE/DM_DB_POOL_SIZE differently in each
    # container) so api + worker together stay under Postgres `max_connections` and the
    # worker can never exhaust the database of connections the API needs.
    db_role: str = "api"  # "api" | "worker" — labels this process for observability
    db_pool_size: int = 10
    db_max_overflow: int = 10
    db_pool_timeout: float = 30.0
    # Abort a statement that waits more than this for a lock (ms; 0 = wait forever). Makes a
    # contended write fail fast instead of holding a pooled connection for the full timeout.
    db_lock_timeout_ms: int = 10000
    # Reap a transaction left idle inside a transaction — e.g. a request cancelled mid-flight
    # — after this many ms (0 = never), so an orphan can't hold row locks / a connection. An
    # orphan idles forever, so any finite value catches it; set generously (15 min) so a
    # legitimate long single-transaction op (e.g. a huge portable-archive export) isn't clipped.
    db_idle_in_txn_timeout_ms: int = 900000
    # TLS for the DB connection, passed straight to asyncpg as its `ssl` arg (libpq-style:
    # disable | allow | prefer | require | verify-ca | verify-full). Empty = no TLS, the
    # local/compose default. Set "require" for a managed Postgres that
    # mandates TLS — encrypts without CA verification; use "verify-full" with the provider CA
    # in the trust store to also authenticate the server. asyncpg accepts the mode string
    # directly (>=0.22), so no ssl.SSLContext plumbing is needed.
    db_ssl: str = ""

    # --- Background worker --------------------------------------------------
    redis_url: str = "redis://localhost:6379/0"
    # Cap on the shared redis pool (ARQ enqueue + SSE subscriber + rate limiter). SSE
    # streams share one pub/sub connection per process, so steady-state usage is small;
    # the cap makes runaway growth fail loudly instead of eating the server's maxclients.
    redis_max_connections: int = 50
    # Standard audit-retention window (days). 0 keeps standard rows without disabling the
    # routine/security windows. An override via the `audit_retention` instance setting
    # still wins. See audit_retention.py.
    audit_retention_days: int = 365
    # Retention window (days) for high-volume "routine" audit rows (read-path *_read +
    # aggregated key_unwrap), pruned on a tighter cycle than security/standard rows so the
    # dominant volume stays bounded without losing forensic history. See audit_retention.py.
    audit_retention_days_routine: int = 90

    # Erasure.
    # The off-database erasure ledger mirror, used when DM_BLOB_BACKEND=db (fs/s3 use the
    # blob store's `erasure-ledger/` prefix). Mount it as its OWN volume, apart from Postgres.
    erasure_ledger_dir: str = "/var/lib/dossiermd/erasure-ledger"
    # Every operator backup must expire within this many days.
    backup_max_days: int = 35  # Documentation-only contract; the infra pipeline enforces expiry.
    audit_retention_days_security: int = 730
    # Off-database audit copy (app/services/audit_sink.py). A bucket turns it on; it stays
    # optional at boot. The bucket must have Object Lock enabled. Requires boto3.
    audit_sink_s3_bucket: str | None = None
    audit_sink_s3_endpoint_url: str | None = None
    audit_sink_s3_region: str | None = None
    audit_sink_s3_access_key: str | None = None
    audit_sink_s3_secret_key: SecretStr | None = None
    audit_sink_object_lock_days: int = 400
    # Operator alerts (app/services/security_detection.py): a Slack-compatible webhook and/or
    # one mailbox. Either, both or neither; every alert is also a security_alert audit row.
    security_alert_webhook_url: SecretStr | None = None
    security_alert_email: str = ""

    @property
    def audit_sink_enabled(self) -> bool:
        return bool(self.audit_sink_s3_bucket)

    # Regional backups: the worker's nightly encrypted database + blob capture into a private
    # bucket. Off unless the
    # bucket, both credentials and the owner's custody PUBLIC key are set; the worker never
    # holds anything that can decrypt a backup. Worker only — the API never gets these.
    regional_backup_bucket: str = ""
    regional_backup_endpoint_url: str = ""
    regional_backup_region: str = ""
    regional_backup_access_key: str = ""
    regional_backup_secret_key: SecretStr = SecretStr("")
    # PEM (real newlines or literal "\n"); RSA, at least 3072 bits.
    regional_backup_custody_public_key: str = ""
    # Optional dead-man URL pinged after each verified set (a bearer capability).
    regional_backup_heartbeat_url: SecretStr = SecretStr("")

    @field_validator("environment", mode="before")
    @classmethod
    def _normalise_environment(cls, v: object) -> object:
        return v.strip().lower() if isinstance(v, str) else v

    @field_validator("regional_backup_custody_public_key")
    @classmethod
    def _normalise_custody_public_key(cls, v: str) -> str:
        return v.replace("\\n", "\n").strip()

    @field_validator("regional_backup_heartbeat_url")
    @classmethod
    def _normalise_regional_heartbeat(cls, v: SecretStr) -> SecretStr:
        return SecretStr(v.get_secret_value().strip())

    @model_validator(mode="after")
    def _invalid_regional_backup_disables(self) -> Settings:
        """A malformed custody key or heartbeat URL switches regional backups OFF with one error
        line (the value is never echoed) instead of failing every ``Settings()`` and crash-looping
        the worker. No capture runs, so a configured dead-man heartbeat alerts."""
        problem = ""
        if pem := self.regional_backup_custody_public_key:
            from app.backup.regional_crypto import RegionalCryptoError, check_custody_public_key

            try:
                check_custody_public_key(pem.encode())
            except RegionalCryptoError:
                problem = (
                    "DM_REGIONAL_BACKUP_CUSTODY_PUBLIC_KEY must be an RSA public key (PEM) of "
                    "at least 3072 bits"
                )
        url = self.regional_backup_heartbeat_url.get_secret_value()
        if not problem and url and not _is_usable_https_url(url):
            problem = (
                "DM_REGIONAL_BACKUP_HEARTBEAT_URL must be https:// with a host and no credentials"
            )
        if problem:
            logging.getLogger("dossiermd.config").error("regional backups disabled: %s", problem)
            self.regional_backup_custody_public_key = ""
            self.regional_backup_heartbeat_url = SecretStr("")
        return self

    def regional_backup_enabled(self) -> bool:
        return bool(
            self.regional_backup_bucket.strip()
            and self.regional_backup_access_key.strip()
            and self.regional_backup_secret_key.get_secret_value().strip()
            and self.regional_backup_custody_public_key
        )

    # --- Auth ---------------------------------------------------------------
    # SecretStr so the value can't leak via a Settings repr / traceback / error reporter.
    # The published default is refused at startup in every environment (validate_startup_secrets).
    jwt_secret: SecretStr = SecretStr(PUBLISHED_JWT_SECRET)
    jwt_algorithm: str = "HS256"
    access_token_ttl_seconds: int = 15 * 60
    refresh_token_ttl_seconds: int = 30 * 24 * 60 * 60
    # Trusted installation configuration, never request Host or database state.
    session_mode: Literal["prepare", "enforce"] = "prepare"
    # Zero-Standing-Key custody mode (ADR-0059). The default here is
    # "compat" so the unit suite and a bare `uvicorn` run need no key service. Every shipped
    # stack sets "enforce" (.env.example, docker-compose.yml, the hosted spec), and
    # validate_for_production refuses anything else in production and staging. The kms
    # component reads the same variable and must carry the same value.
    tno_mode: Literal["compat", "enforce"] = "compat"
    # Extension packages to load, comma-separated module names (app/extensions.py). Only the
    # modules named here are imported; an installed package that is not named is ignored.
    extensions: str = ""
    # Minimum supported client version per client kind (ADR-0062). Blank = no floor. A client
    # that states a lower version is answered 426 client_upgrade_required on every request.
    # A value that is not a version refuses to start, so a typo never silently means "no floor".
    min_client_version_web: str = ""
    min_client_version_android: str = ""
    min_client_version_ios: str = ""
    recovery_hsm_url: str = ""
    recovery_hsm_token: SecretStr = SecretStr("")
    auth_deployment_epoch: UUID = UUID("00000000-0000-0000-0000-000000000001")
    auth_region: str = "development"
    # The two realms never share an issuer (validate_for_production refuses equal values); the
    # development operator issuer is the local console's origin.
    auth_user_issuer: str = "http://localhost:7400"
    auth_admin_issuer: str = "http://localhost:7402"
    auth_user_audience: str = "dossiermd:development:user"
    auth_admin_audience: str = "dossiermd:development:admin"
    legacy_refresh_until: datetime | None = None
    legacy_issuance_cutoff: datetime | None = None
    legacy_regional_keys_attested: bool = False
    browser_user_origins: list[str] = ["http://localhost:7401", "http://127.0.0.1:7401"]
    # ONE origin: the operator console's passkey RP. It must equal
    # admin_console_origin, so a custom console origin also needs this set explicitly.
    browser_admin_origins: list[str] = ["http://localhost:7402"]
    browser_cookie_mode: Literal["secure", "loopback"] = "secure"
    session_idle_ttl_seconds: int = 30 * 24 * 60 * 60
    session_absolute_ttl_seconds: int = 90 * 24 * 60 * 60
    admin_access_token_ttl_seconds: int = 5 * 60
    admin_session_idle_ttl_seconds: int = 30 * 60
    admin_session_absolute_ttl_seconds: int = 8 * 60 * 60
    # Operator console origin, validated by operator_console() (production startup and the
    # operator passkey checks read it). A console on a private
    # network sets admin_private=true and an HTTPS origin on the default port; other consoles
    # keep admin_private=false and their own origin.
    # Empty RP ID / WebAuthn origins mean "derive from admin_console_origin".
    admin_private: bool = False
    admin_console_origin: str = "http://localhost:7402"
    admin_webauthn_rp_id: str = ""
    admin_webauthn_origins: list[str] = []

    @field_validator(
        "min_client_version_web", "min_client_version_android", "min_client_version_ios"
    )
    @classmethod
    def _min_client_version_is_a_version(cls, value: str) -> str:
        value = value.strip()
        if value and not re.fullmatch(r"[vV]?[0-9]{1,6}(\.[0-9]{1,6}){0,3}", value, re.ASCII):
            raise ValueError("must be blank or a version such as 1.4.0")
        return value

    @field_validator("legacy_refresh_until", "legacy_issuance_cutoff", mode="before")
    @classmethod
    def _empty_legacy_deadline(cls, value: Any) -> Any:
        return None if value == "" else value

    @field_validator("legacy_refresh_until", "legacy_issuance_cutoff")
    @classmethod
    def _aware_legacy_deadline(cls, value: datetime | None) -> datetime | None:
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise ValueError("DM_LEGACY_REFRESH_UNTIL must include a timezone.")
        return value

    @field_validator("browser_user_origins", "browser_admin_origins")
    @classmethod
    def _browser_origins(cls, values: list[str]) -> list[str]:
        for value in values:
            try:
                parsed = urlsplit(value)
                valid = (
                    parsed.scheme in ("http", "https")
                    and parsed.hostname
                    and parsed.netloc
                    and parsed.port != 0
                    and not parsed.username
                    and not parsed.password
                    and not parsed.path
                    and not parsed.query
                    and not parsed.fragment
                    and "?" not in value
                    and "#" not in value
                    and "*" not in value
                    and not any(c.isspace() for c in value)
                    and value == f"{parsed.scheme}://{parsed.netloc}"
                )
            except ValueError:
                valid = False
            if not valid:
                raise ValueError("Browser origins must be exact scheme://host[:port] origins.")
        return values

    @model_validator(mode="after")
    def _browser_configuration(self) -> Settings:
        from ipaddress import ip_address

        def loopback(origin: str) -> bool:
            host = urlsplit(origin).hostname
            if host == "localhost":
                return True
            try:
                return ip_address(host or "").is_loopback
            except ValueError:
                return False

        if set(self.browser_user_origins) & set(self.browser_admin_origins):
            raise ValueError("Patient and operator browser origins must be separate.")
        if self.browser_cookie_mode == "loopback" and (
            self.environment.lower() != "development"
            or not all(loopback(o) for o in self.browser_user_origins + self.browser_admin_origins)
        ):
            raise ValueError("Loopback cookies require development and loopback origins.")
        if self.legacy_refresh_until and not self.legacy_issuance_cutoff:
            raise ValueError("DM_LEGACY_REFRESH_UNTIL requires DM_LEGACY_ISSUANCE_CUTOFF.")
        if self.legacy_issuance_cutoff and self.legacy_refresh_until:
            if (
                not self.legacy_issuance_cutoff
                < self.legacy_refresh_until
                <= self.legacy_issuance_cutoff + timedelta(days=30)
            ):
                raise ValueError("Legacy deadline must follow cutoff by at most 30 days.")
        return self

    # --- WebAuthn / passkeys ------------------------------------------------
    # RP ID is the registrable domain (no scheme/port): "localhost" in dev, your
    # domain in prod. Expected origins are the full scheme://host[:port] the browser
    # sends; comma-separated for multiple (web SPA dev on :7401, prod domain, …).
    webauthn_rp_id: str = "localhost"
    webauthn_rp_name: str = "DossierMD"
    webauthn_origins: str = "http://localhost:7401,http://localhost:7400"

    @property
    def webauthn_origin_list(self) -> list[str]:
        return [o.strip() for o in self.webauthn_origins.split(",") if o.strip()]

    # --- Crypto / KMS -------------------------------------------------------
    # KMS wraps each family's data-encryption key (DEK). Swap the backend for
    # Vault / AWS KMS / HSM in production without touching application code.
    # local   = master key in THIS process (self-host only; see validate_for_production)
    # service = the in-deployment key service (kms/), reached over the deployment's private
    #           network. It keeps the key out of the API and worker processes without a public
    #           hop or a managed KMS. Wrap format is identical to `local`, so switching needs
    #           no re-wrap.
    # vault    = HashiCorp Vault transit (needs Vault infrastructure of your own)
    kms_backend: str = "local"  # local | service | vault
    # 32-byte master key for the local KMS backend, as base64 or hex. SecretStr so it can't
    # leak via a Settings repr / traceback. Generate one with:
    #   python -c "import os,base64;print(base64.b64encode(os.urandom(32)).decode())"
    master_key: SecretStr = SecretStr("")
    # Optional, 32 bytes as base64 or hex: the seed the OPAQUE sign-in keys, the server's
    # signing key and the public vault key check derive from (kms/main.py ``_khs_seed``).
    # Blank means the master key. Pin it (to the CURRENT master key on an existing install)
    # before ``rewrap-master``: those keys are derived, not wrapped, so a new master key
    # would otherwise change them and lock every account out. Lives where the master key
    # lives: the kms component, or this process with the local backend.
    khs_seed: SecretStr = SecretStr("")

    # --- In-deployment key service (kms_backend="service") ------------------
    # An internal-only component (like the `ai` sidecar) that holds the master key
    # so the API/worker processes don't. Addressed by service name over the deployment's
    # private network, never exposed publicly.
    kms_service_url: str = "http://kms:8002"
    kms_service_token: SecretStr = SecretStr("")  # shared secret; >=32 chars
    kms_service_timeout_seconds: float = 5.0
    # The API's readiness probe has its OWN credential, which the key service lets do
    # exactly one thing (wrap 32 zero bytes under ``readyz``, 60 a minute, never unwrap). Only
    # the API needs it; the worker, CLI and migrate jobs never hold it.
    kms_probe_token: SecretStr = SecretStr("")

    # --- Vault Transit KMS (kms_backend="vault") ----------------------------
    # Where there is no managed KMS, a deployment can front the master key with
    # HashiCorp Vault's **transit** engine: the key material lives in Vault and never enters
    # an application process. The app only ever asks Vault to wrap/unwrap a family DEK, which
    # (a) means an RCE in the API/worker yields at most the DEKs unwrapped during the
    # attacker's window rather than the root key, and (b) gives a throttle + audit log outside
    # the application's control.
    vault_addr: str = ""  # e.g. https://vault.example.com:8200
    vault_token: SecretStr = SecretStr("")  # static token, or leave blank to use AppRole
    vault_role_id: SecretStr = SecretStr("")  # AppRole auth (preferred over a static token)
    vault_secret_id: SecretStr = SecretStr("")
    vault_namespace: str = ""  # Vault Enterprise / HCP namespaces only
    vault_transit_mount: str = "transit"
    # The transit key MUST be created with derived=true — that's what lets us pass the
    # per-family AAD as Vault's `context`, so a wrapped DEK stolen from one family's row
    # cannot be unwrapped against another. Without derivation Vault rejects `context` and the
    # binding we rely on would be silently absent. Enforced at startup.
    vault_transit_key: str = "dossiermd-dek"
    vault_timeout_seconds: float = 5.0
    # Escape hatch for single-tenant self-hosting, where the operator IS the data subject and
    # `local` is the sensible default. Hosted deployments should leave this false.
    allow_local_kms_in_prod: bool = False

    # --- Parser sandbox -----------------------------------------------------
    # Dedicated private runner. False disables parsing; it never enables a local fallback.
    parser_sandbox: bool = True
    parser_sandbox_timeout_seconds: float = 120.0
    parser_runner_url: str = ""
    parser_runner_token: SecretStr = SecretStr("")
    mail_split_url: str = ""
    mail_split_token: SecretStr = SecretStr("")
    egress_allowlist_mode: Literal["off", "log", "enforce"] = "off"
    egress_allowed_hosts: str = ""

    # --- AI / RAG -----------------------------------------------------------
    # When False, no medical content ever leaves this deployment. Turning this
    # on is a deliberate PHI-egress decision (BAA territory for hosted SaaS).
    ai_external_enabled: bool = False
    embedding_backend: str = "local-stub"  # local-stub | remote
    embedding_dim: int = 384
    # Identifies the remote embedding model so a model swap is detectable: chunks are
    # stamped with an embedder id (remote:<model>@<dim>) and retrieval only compares
    # vectors from the same model. Empty → "default".
    embedding_model: str = ""
    # The swappable AI microservice (ai/ — embeddings + grounded chat). When set and the
    # backend is "remote", embeddings + assistant chat route here; if it's unreachable the
    # API degrades gracefully (stub embeddings, extractive chat) so nothing hard-fails.
    ai_service_url: str = ""
    # The shared secret the ai sidecar requires on every call but /health (``Authorization:
    # Bearer``); the sidecar reads the same DM_AI_SERVICE_TOKEN. At least 32 characters.
    ai_service_token: SecretStr = SecretStr("")
    ai_record_explanation_allowed_origins: str = ""
    ai_request_timeout: float = 30.0
    # Cap generated tokens per chat call (forwarded to the LLM) so a runaway/long answer can't
    # burn unbounded cost. Paired with per-user rate limits on the assistant/voice endpoints.
    ai_max_tokens: int = 512
    # Per-user caps on the cost-bearing AI endpoints (chat, streaming chat, transcribe, voice
    # parse). Fail-open (no-op without Redis). Generous enough for normal use, low enough to
    # bound a loop or a runaway client.
    ai_rate_per_minute: int = 20
    ai_rate_per_day: int = 300

    #: Vision-OCR model name passed through to the ai sidecar's /ocr router. Empty ⇒ the tier
    #: is only reachable via a caller that supplies its own model.
    ai_ocr_model: str = ""
    #: A page of a scan through a VLM is seconds-to-minutes; the parse job is async, so this
    #: can be generous. Nothing interactive waits on it.
    ai_ocr_timeout: float = 600.0
    #: The LLM second reader over a page of document text. MUST be far larger than
    #: `ai_request_timeout` (which is sized for a chat turn): a small local model on CPU took
    #: ~99s for a four-line report in testing, so the 30s chat budget silently timed the whole
    #: feature out. It runs inside the async parse job — nothing interactive waits on it.
    ai_extract_timeout: float = 300.0
    #: The voice assistant's two AI calls each get their OWN budget (see the two above for why
    #: one shared timeout fails). Transcription is CPU Whisper on a short clip — a cold first
    #: request loads the model, so it is generous; the LLM parse tier is interactive (someone
    #: is watching a spinner) and only a fallback, so it is short.
    ai_transcribe_timeout: float = 60.0
    ai_voice_timeout: float = 15.0
    #: Meal-photo estimation (POST /food-estimate). A small vision model on CPU took 36-44s per
    #: photo, so the chat-sized budget turned every estimate into a 503. Matches the sidecar's own
    #: 120s cap on its provider call; the clients wait their long-request deadline for this call.
    ai_vision_timeout: float = 120.0

    # --- Public developer API ----------------------------------------------
    # Per-token rate limits on the /api/v1 data plane (fail-open without Redis, like the
    # AI caps above). A hosted deployment can scale these per plan (see api_key.py); these
    # are the defaults (also what self-host always gets — generous, not metered).
    api_rate_per_minute: int = 60
    api_rate_per_day: int = 5000
    # Cap on live personal access tokens per user (mint fails past this; revoke one to
    # free a slot). Bounds an account's key sprawl, not a security control by itself.
    api_token_max_per_user: int = 20

    # --- Integrations -------------------------------------------------------
    # LibreView (Abbott LibreLinkUp) server-side CGM pull. This makes *outbound* calls to
    # LibreView's cloud with a user's own credentials to pull THEIR glucose IN
    # (not PHI egress — no patient data leaves). OFF by default: it stores each user's
    # reusable LibreView password server-side and calls an unofficial API from one server IP.
    # The apps pull LibreView on-device instead; turning this off also
    # stops existing server-pull integrations from syncing. Operator opt-in.
    libreview_enabled: bool = False

    # OAuth2 health connectors (Shape B): Withings / Oura / Fitbit / Dexcom. Each
    # pulls the user's OWN data from the vendor cloud over OAuth2 — inbound only,
    # like LibreView (no patient data leaves) — but each is OFF until the operator
    # registers a developer app with that vendor and sets its client id + secret.
    # See app/services/oauth_health.py.
    withings_client_id: str | None = None
    withings_client_secret: SecretStr | None = None
    oura_client_id: str | None = None
    oura_client_secret: SecretStr | None = None
    fitbit_client_id: str | None = None
    fitbit_client_secret: SecretStr | None = None
    dexcom_client_id: str | None = None
    dexcom_client_secret: SecretStr | None = None
    # Strava pulls WORKOUTS (sessions + GPS routes), not vitals — same OAuth shape.
    strava_client_id: str | None = None
    strava_client_secret: SecretStr | None = None
    # Connectors switched off in code (integration_registry `switched_off`, today only Strava)
    # that this server turns back on, comma-separated in env:
    # DM_ENABLE_SWITCHED_OFF_CONNECTORS=strava. A listed key is lifted only while that
    # provider's client id and secret above are set, so the self-hoster's own vendor app (and
    # its own API limits) carries it; anything else stays off.
    enable_switched_off_connectors: Annotated[list[str], NoDecode] = []

    @field_validator("enable_switched_off_connectors", mode="before")
    @classmethod
    def _split_switched_off_connectors(cls, v: object) -> object:
        if isinstance(v, str):
            return [k.strip().lower() for k in v.split(",") if k.strip()]
        return v

    # Polar uses the direct OAuth connector with these operator credentials.
    polar_client_id: str | None = None
    polar_client_secret: SecretStr | None = None
    # Dexcom ships a sandbox host for development before production approval.
    dexcom_use_sandbox: bool = False

    # Open Food Facts daily-delta auto-update. The bulk food DB is imported by the
    # operator (CLI); when this is on, a daily cron downloads OFF's incremental delta
    # export and upserts the changes — the only routine outbound food-data traffic
    # (no per-search/scan calls; lookups are served from the local catalog). Off by
    # default — the operator enables it after the initial bulk import.
    # Weather ingestion for the trigger/pattern-finder's barometric-pressure feature. Off by
    # default; enabling it sends each opted-in user's COARSE location cell to the weather
    # provider (the one outward location egress — Open-Meteo needs no API key). The stored
    # weather is non-PHI. See app/services/weather.py.
    weather_sync_enabled: bool = False
    weather_api_url: str = "https://api.open-meteo.com/v1/forecast"

    # --- Measurements: chunk compaction --------------------------------------
    # Nightly packing of device/health_app readings older than the watermark into
    # per-day encrypted chunks (ADR-0026). "off" (default):
    # rows only. "shadow": full pack+verify pipeline, commits only audit rows and
    # logs stats — writes no data. "on": compacts and deletes the packed rows.
    measurement_compaction: str = "off"  # off | shadow | on
    # Watermark: only readings whose measured_at is older than this many UTC days
    # compact. Routine syncs re-read only a short overlap (_SYNC_OVERLAP_DAYS in
    # services/oauth_health.py; ~12h for services/libreview.py), so they never reach a
    # chunk. Full OAuth/LibreView pulls dedup against chunks; /batch overwrite
    # replaces packed samples with rows.
    # Floor of 7 enforced: below reminder recency, satisfied_measurement_days would
    # silently break.
    measurement_compact_after_days: int = 30
    # Per-run ceiling on (series x day) groups compacted per family sweep — bounds
    # nightly work/WAL and paces the historical backfill across nights.
    measurement_compact_max_groups: int = 500
    # Read-path bound: max readings exploded from chunks per request (oldest are
    # dropped beyond it; the audit reason records the truncation).
    measurement_explode_cap: int = 500_000

    # --- Measurements: rollup cache (ADR-0023) ---------------------------------
    # Bounds on GET /measurements/daily. Unbounded, it would be a worse endpoint than
    # the raw read it exists to replace: a decade of hourly buckets is ~90k rows per
    # series, each its own decrypt.
    rollup_default_window_days: int = 1825  # 5 years when start/end are both omitted
    rollup_max_days: int = 3660  # ~10 years per request; 422 beyond
    rollup_max_rows: int = 20_000  # oldest-dropped cap; response reports truncation
    # DIY hubs resolver: max rows ONE hub-data request may decrypt
    # (raw readings + rollup buckets + domain rows). A tile that would exceed it answers
    # unavailable/too_much_data ("choose a shorter window") — never a silent truncation.
    hub_decrypt_budget: int = 200_000
    # Nightly rebuild sweep for families whose cache is missing or below the current
    # payload version (restored, imported, bulk-seeded, or predating the cache).
    # "on" (default) | "off". Defaults ON because a family it never reaches reports
    # `coverage.complete = false` forever, which clamps every client's 90D/1Y/All chart to
    # a 30-day raw fallback — the cache existing but never being blessed is indistinguishable
    # to the user from having no history. Families created
    # after `mark_rollups_current` landed don't need the sweep at all; it is the recovery
    # path for restored/imported/bulk-seeded and pre-existing ones. Tier-0 pre-filtered,
    # capped by `rollup_backfill_max_families` and paced by `rollup_backfill_pace_ms`, so a
    # large instance spreads the first run over nights rather than one long burst.
    rollup_backfill: str = "on"
    rollup_backfill_max_families: int = 50
    rollup_backfill_pace_ms: int = 50

    # --- Global search: transient in-process index ------------------------------
    # A per-family index over the decrypted Tier-1 searchable corpus, built through the
    # audited crypto boundary and held IN-PROCESS (never Redis) behind a short TTL so repeat
    # searches are instant and the whole corpus is covered (fixing the old 800-row truncation
    # that made older content unfindable). Bounds keep the decrypted-plaintext RAM footprint
    # small; beyond them a family falls back to a bounded per-query scan (results truncated).
    search_cache_ttl_seconds: int = 90
    search_cache_max_families: int = 8  # LRU cap on how many families' indexes are held
    search_cache_max_rows: int = 20_000  # per-family total row cap (final safety bound)
    # Per entity TYPE fetch+index limit — so one huge type (e.g. records) can't starve the
    # trailing types (documents, events) out of the shared row budget.
    search_cache_per_type_limit: int = 2_500
    search_cache_max_haystack_bytes: int = 4 * 1024 * 1024  # per-family RETAINED plaintext budget
    # RETAINED cache RAM ≈ max_haystack_bytes × max_families ≈ 32 MiB. A cold build also has a
    # TRANSIENT spike: it detoasts up to search_cache_max_doc_bodies document text blobs (each
    # ≤ ~200 KB) × search_cache_max_concurrent_builds. Set search_doc_text_cap=0 to keep document
    # bodies out of RAM entirely (filenames stay searchable via Tier-0).
    search_field_cap: int = 4096  # max bytes of any single field folded into the index
    search_doc_text_cap: int = 4096  # per-document extracted-text bytes folded into the index
    search_cache_max_doc_bodies: int = 300  # max document bodies fetched+decrypted per build
    search_cache_max_concurrent_builds: int = 4  # global cap on concurrent cold builds

    off_sync_enabled: bool = False
    # OFF delta index listing daily delta files (one product per line, JSONL.gz).
    off_delta_index_url: str = "https://static.openfoodfacts.org/data/delta/index.txt"
    # Full Open Food Facts export — the default source for an admin-triggered OFF import.
    # The S3 object itself: the published static.openfoodfacts.org links now 302 here, and
    # the importer refuses redirects (SSRF guard), so those links fail the import outright.
    # The CSV export, not the JSONL: a tenth of the download (1.3 GB vs 13 GB) and the same
    # fields the importer keeps. A .jsonl(.gz) URL still works.
    off_dump_url: str = (
        "https://openfoodfacts-ds.s3.eu-west-3.amazonaws.com/en.openfoodfacts.org.products.csv.gz"
    )
    # USDA FoodData Central zips loaded by an admin import with no URL: Foundation (the
    # current, best-measured set — dated, bump on each release) + SR Legacy (the broad
    # final 2018 set). Branded is left out: Open Food Facts covers packaged products.
    usda_dump_urls: list[str] = [
        "https://fdc.nal.usda.gov/fdc-datasets/FoodData_Central_foundation_food_json_2026-04-30.zip",
        "https://fdc.nal.usda.gov/fdc-datasets/FoodData_Central_sr_legacy_food_json_2018-04.zip",
    ]

    # --- Medical code catalogs (ICD-10-CM / SNOMED CT) ----------------------
    # Both are imported via the admin panel / CLI and searched locally — never an external
    # call at request time. ICD-10-CM defaults to the current CMS public-domain release
    # zip (one-click import; the importer extracts the codes .txt). Override per year /
    # to a mirror as needed. SNOMED has no default (licensed — operator provides RF2).
    # A server that has never imported ICD-10 imports from here once by itself (the worker's
    # `enqueue_icd10_first_import`); blank turns that off.
    icd10_codes_url: str = "https://www.cms.gov/files/zip/2027-code-descriptions-tabular-order.zip"
    # The daily release check (app/services/catalog_releases.py): asks CMS/CDC, USDA and Open
    # Food Facts whether a release newer than the imported one exists and emails operators
    # once. False: no request, no email.
    catalog_release_check_enabled: bool = True

    # --- Documents ----------------------------------------------------------
    # Encrypted blob storage backend. "db" (default) keeps ciphertext in the DB
    # *_ciphertext columns (unchanged behaviour); "fs" offloads document/photo/route
    # ciphertext to files under `blob_fs_root` (same envelope scheme — the store only
    # ever sees ciphertext), keeping tens of GB of blobs out of Postgres. See
    # app/services/blobstore.py. Include blob_fs_root in filesystem backups when "fs".
    blob_backend: str = "db"  # db | fs | s3
    blob_fs_root: str | None = None
    # S3-compatible object storage (AWS S3, MinIO, any S3-compatible service, …) — set
    # DM_BLOB_BACKEND=s3. The store only ever holds ciphertext (same envelope as db/fs);
    # nothing but Tier-0 metadata + a storage_ref stays in Postgres. For a non-AWS
    # service set endpoint_url=https://<the provider's S3 endpoint> + region=<region>.
    # Requires boto3 (pip install "dossiermd[s3]"). Keys are env-only, never in the DB.
    blob_s3_bucket: str | None = None
    blob_s3_endpoint_url: str | None = None
    blob_s3_region: str | None = None
    blob_s3_access_key: str | None = None
    blob_s3_secret_key: SecretStr | None = None
    # Transparent at-rest compression of large encrypted blobs (document files, member
    # photos, GPS route tracks). Compression happens on the PLAINTEXT before encryption
    # (ciphertext is incompressible) and is opportunistic + self-describing, so a read
    # always works regardless of this flag — it only gates whether NEW writes attempt to
    # compress. On by default (saves disk on text/PDF/DICOM/JSON blobs; already-compressed
    # inputs cost only a discarded pass). Turn off on a CPU-constrained host.
    # See app/services/blob_codec.py.
    blob_compression: bool = True
    # Max upload size for stored documents.
    max_upload_mb: int = 25
    # Limits applied when unpacking an uploaded .zip (zip-bomb defence).
    max_zip_files: int = 200
    max_unpacked_mb: int = 100
    # Malware scanning of uploaded files via a LOCAL ClamAV daemon (no external API / no file
    # egress). Off by default: with no host set, uploads are stored unscanned as before. Set
    # DM_CLAMAV_HOST (e.g. the bundled `clamav` compose service) to scan + reject infected files.
    clamav_host: str = ""
    clamav_port: int = 3310
    malware_scan_timeout: float = 30.0
    # Enabled-but-unreachable: allow the upload (log a warning) vs. reject it (true).
    malware_scan_fail_closed: bool = False
    # Background scan of stored files: how long to wait for a WARM scanner
    # before treating it as cold, how long a row may sit pending before the sweep re-enqueues
    # its scan, and when a still-pending row raises an ERROR log (6 h).
    malware_warm_connect_timeout: float = 1.0
    scan_sweep_stale_seconds: int = 120
    scan_stuck_alarm_seconds: int = 21600
    # A portable archive legitimately bundles every raw document, so it gets a much larger
    # cap than a single upload — but still bounded so an import can't OOM the process. This
    # caps both the raw upload and the cumulative decompressed size on import.
    max_archive_mb: int = 1024
    # Importing a whole exported archive back into a unit is OFF by default (not a launch
    # feature). Export/download and the CLI ``import-archive`` are unaffected; only the
    # user-facing HTTP import endpoints (POST /archive/import, /exports/import) are gated,
    # and the clients hide the "Import an archive" UI (surfaced via ``UsageOut``). Flip this
    # env to re-enable everywhere.
    archive_import_enabled: bool = False
    # How many DICOM slices one archive pre-renders for its offline viewer (a file:// page
    # can't decode a scan itself). Each render costs a sandboxed decode, and a study can be
    # thousands of slices, so past the cap the rest carry "preview cap reached" instead of an
    # image — the original files always ride along either way.
    archive_dicom_previews_max: int = 2000

    # --- Per-unit quotas (plans / seats) ------------------------------------
    # Defaults stamped onto each new family unit. ``None`` == unlimited, which is
    # the self-hosting default; a hosted/SaaS deployment sets these per plan.
    # Existing units keep whatever they were created with (change in the DB).
    default_member_seats: int | None = None
    default_user_seats: int | None = None
    default_storage_mb: int | None = None

    # --- Web / CORS ---------------------------------------------------------
    # Patient web SPA (:7401) + standalone admin console (:7402). Both call this API.
    # Each dev port is listed under BOTH loopback host forms: the Vite servers bind 0.0.0.0,
    # so the same app answers on localhost AND 127.0.0.1, which browsers treat as different
    # origins. Naming only one form fails the preflight ("Disallowed CORS origin") for anyone
    # who typed the other. A LAN or private-network host needs adding to DM_CORS_ORIGINS explicitly.
    cors_origins: list[str] = [
        "http://localhost:7401",
        "http://127.0.0.1:7401",
        "http://localhost:7402",
        "http://127.0.0.1:7402",
    ]
    # Deprecated migration input only; the explicit profile and peers control identity.
    trust_proxy_headers: bool = False
    # direct = the TCP peer; caddy = the single X-Forwarded-For value from a trusted peer;
    # app_platform = the same, behind a trusted edge that also sets a client-IP header of its
    # own (DM_CLIENT_IP_HEADER), which must then agree; unverified_proxy = none. One more value
    # is reserved (refused).
    client_ip_mode: (
        Literal["direct", "caddy", "app_platform", "tailnet", "unverified_proxy"] | None
    ) = None
    trusted_proxy_peers: Annotated[list[str], NoDecode] = []
    # app_platform only: the name of the edge's own client-IP header. When a request carries
    # it, it must hold exactly one value naming the X-Forwarded-For address. Empty: no check.
    client_ip_header: str = ""

    @field_validator("trusted_proxy_peers", mode="before")
    @classmethod
    def _split_trusted_proxy_peers(cls, value: object) -> object:
        if isinstance(value, str):
            return [entry.strip() for entry in value.split(",")] if value.strip() else []
        return value

    @field_validator("trusted_proxy_peers")
    @classmethod
    def _validate_trusted_proxy_peers(cls, value: list[str]) -> list[str]:
        value = [entry.strip() for entry in value]
        parse_peer_specs(value)
        return value

    @field_validator("client_ip_header")
    @classmethod
    def _validate_client_ip_header(cls, value: str) -> str:
        value = value.strip().lower()
        if value and not re.fullmatch(r"[a-z0-9-]{1,64}", value):
            raise ValueError("DM_CLIENT_IP_HEADER must be one HTTP header name.")
        return value

    @model_validator(mode="after")
    def _validate_client_ip_profile(self) -> Settings:
        if self.client_ip_mode == "tailnet":
            raise ValueError("Verified tailnet ingress is deferred; select unverified_proxy.")
        if self.client_ip_header and self.client_ip_mode != "app_platform":
            raise ValueError("DM_CLIENT_IP_HEADER requires app_platform mode.")
        if self.client_ip_mode in ("caddy", "app_platform"):
            if not self.trusted_proxy_peers:
                raise ValueError("DM_TRUSTED_PROXY_PEERS is required for the proxy profile.")
        elif self.trusted_proxy_peers:
            raise ValueError("DM_TRUSTED_PROXY_PEERS requires caddy or app_platform mode.")
        return self

    @property
    def effective_client_ip_mode(
        self,
    ) -> Literal["direct", "caddy", "app_platform", "tailnet", "unverified_proxy"]:
        return self.client_ip_mode or ("unverified_proxy" if self.trust_proxy_headers else "direct")

    # Public base URL for share links handed to outsiders (e.g. a physician).
    public_base_url: str = ""
    # Default lifetime for a document share link.
    share_link_default_days: int = 14
    # Base URL of the web app (SPA), for user-facing links in emails (e.g. invite
    # links). Falls back to public_base_url, then a localhost dev default.
    web_base_url: str = ""

    # --- New-account policy (app/services/account_acceptance.py) -------------
    # What every new patient login confirms before it exists. A self-hoster is the data
    # controller of their own instance, so point these at their own terms and privacy policy,
    # name themselves as the controller, and bump a version whenever its wording or the linked
    # text changes (signups holding the old version are refused, so the confirmation is always
    # against what was shown). The two links are empty by default: sign-up then shows no link,
    # never another operator's documents. The controller defaults to a neutral "the operator of
    # this server" until an installation names itself.
    account_policy_controller: str = "the operator of this server"
    account_terms_url: str = ""
    account_privacy_url: str = ""
    # Stored on users.*_version (VARCHAR(20)). The defaults are dates; an installation sets its
    # own and bumps them whenever its wording or linked text changes.
    account_terms_version: str = Field(default="2026-10-03", min_length=1, max_length=20)
    account_privacy_version: str = Field(default="2026-10-19", min_length=1, max_length=20)
    account_health_consent_version: str = Field(default="2026-10-03", min_length=1, max_length=20)
    # Who may create a NEW account with its own family. "open": anyone who can reach the server.
    # "invite": only people a member invites (their invitation links still work); everyone else
    # is refused, and the sign-up form says so before anything is typed. An installation on the
    # internet should use "invite" once its own accounts exist.
    signup_mode: Literal["open", "invite"] = "open"

    # --- Email (invitations etc.) -------------------------------------------
    # "console" (default) just logs the message + link — works everywhere with no
    # setup, ideal for dev/self-host. Set "smtp" + the DM_SMTP_* vars to send real
    # mail. The token/link is also always returned from the invite API as a fallback.
    email_backend: str = "console"  # console | smtp
    # Verify-first signup and email change (ADR-0038). Off restores instant signup and an immediate
    # email change — and with them the register/change-email existence oracle (SECURITY.md).
    email_verification: bool = True
    email_from: str = "no-reply@dossiermd.local"
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: SecretStr = SecretStr("")
    smtp_use_tls: bool = True

    # --- Site administration ------------------------------------------------
    # Emails whose verified patient login is marked as the legacy site superuser
    # (`User.is_superuser`) on register/login. This grants nothing in the operator console,
    # which signs in through its own `admin_users` realm. Comma-separated in env, e.g.
    # DM_SUPERUSER_EMAILS=a@x,b@y.
    # NoDecode keeps pydantic-settings from JSON-parsing the env value so the
    # validator below can split a plain comma-separated string.
    superuser_emails: Annotated[list[str], NoDecode] = []

    @field_validator("superuser_emails", mode="before")
    @classmethod
    def _split_superuser_emails(cls, v: object) -> object:
        if isinstance(v, str):
            return [e.strip().lower() for e in v.split(",") if e.strip()]
        return v

    @field_validator("measurement_compact_after_days")
    @classmethod
    def _compact_watermark_floor(cls, v: int) -> int:
        # An operator override below reminder recency would silently break
        # satisfied_measurement_days doneness; refuse to start rather than drift.
        if v < 7:
            raise ValueError("DM_MEASUREMENT_COMPACT_AFTER_DAYS must be >= 7")
        return v

    # There is no environment bootstrap of operators. The first operator is the
    # deliberate `python -m app.cli create-admin`; a stale DM_ADMIN_BOOTSTRAP_* value is
    # ignored (extra="ignore") and never creates an account.

    # --- Email in ---------------------------------------------------------------
    # Forward emails/documents to a personal address. Inert until the inbound domain is set
    # AND the `email_in` operator flag is on. A mail provider's inbound webhook can deliver
    # it; self-hosters poll a mailbox they already own over IMAPS; homelabs can pipe raw mail
    # into `dossiermd ingest-mail`. Addresses are <prefix><slug>-<token>@<domain>.
    inbound_address_domain: str = ""
    inbound_local_prefix: str = ""  # e.g. "health+" for plus-addressing on an IMAP mailbox
    inbound_max_mb: int = 35
    inbound_webhook_max_mb: int = 50
    inbound_postmark_user: str = ""
    inbound_postmark_password: SecretStr = SecretStr("")
    # Optional source-IP allowlist for the inbound webhook; EMPTY = no IP check (an edge that
    # does not forward the client IP would 403 every delivery under a default allowlist).
    # Optional hardening where the real client IP is visible: the provider's published webhook
    # IPs are 3.134.147.250, 50.31.156.6, 50.31.156.77, 18.217.206.57.
    # Comma-separated in env.
    inbound_postmark_ips: Annotated[list[str], NoDecode] = []
    inbound_imap_host: str = ""
    inbound_imap_port: int = 993
    inbound_imap_user: str = ""
    inbound_imap_password: SecretStr = SecretStr("")
    inbound_imap_folder: str = "INBOX"
    inbound_imap_after: str = "delete"  # "delete" | "move:<folder>"
    # Missing policy metadata is a supported off-state, never historical consent.
    inbound_processor_id: str = ""
    inbound_processing_region: str = ""
    inbound_provider_retention_days: int | None = None
    inbound_processor_policy_version: str = ""
    inbound_processor_route_id: str = ""
    inbound_processor_privacy_url: str = ""
    # Hosted legacy overrides must match the structured disclosure. Self-hosts supply theirs.
    inbound_processor_disclosure: str = ""

    @field_validator("deployment_region", "inbound_provider_retention_days", mode="before")
    @classmethod
    def _empty_inbound_metadata(cls, v: object) -> object:
        return None if isinstance(v, str) and not v.strip() else v

    @field_validator("inbound_postmark_ips", mode="before")
    @classmethod
    def _split_inbound_postmark_ips(cls, v: object) -> object:
        if isinstance(v, str):
            return [ip.strip() for ip in v.split(",") if ip.strip()]
        return v

    # --- Security operations ---------------------------------------------------
    # Design: ADR-0053.
    # Off, signal collection is a no-op and no new personal data is processed. Lists are
    # comma-separated in env. The backup role is exempt from the database sensors only inside
    # its window (HH:MM-HH:MM, UTC).
    secops_enabled: bool = False
    secops_feeds: Annotated[list[str], NoDecode] = []
    secops_alert_emails: Annotated[list[str], NoDecode] = []
    secops_webhook_url: SecretStr = SecretStr("")
    secops_webhook_secret: SecretStr = SecretStr("")
    secops_heartbeat_url: SecretStr = SecretStr("")
    secops_backup_role: str = ""
    secops_backup_window: str = ""
    secops_db_expected_apps: Annotated[list[str], NoDecode] = []

    @field_validator(
        "secops_feeds", "secops_alert_emails", "secops_db_expected_apps", mode="before"
    )
    @classmethod
    def _split_secops_lists(cls, v: object) -> object:
        if isinstance(v, str):
            return [entry.strip() for entry in v.split(",") if entry.strip()]
        return v

    @field_validator("secops_feeds")
    @classmethod
    def _validate_secops_feeds(cls, v: list[str]) -> list[str]:
        if not _SECOPS_FEEDS.issuperset(v):
            raise ValueError("DM_SECOPS_FEEDS accepts only feodo, drop and tor.")
        if v and "tor" not in v:
            raise ValueError(
                "DM_SECOPS_FEEDS needs tor beside feodo or drop, or a Tor exit could carry a tag."
            )
        return v

    @field_validator("secops_alert_emails")
    @classmethod
    def _validate_secops_alert_emails(cls, v: list[str]) -> list[str]:
        if any(_SECOPS_ALERT_EMAIL.fullmatch(email) is None for email in v):
            raise ValueError("DM_SECOPS_ALERT_EMAILS must be comma-separated email addresses.")
        return [email.casefold() for email in v]

    @field_validator("secops_backup_window")
    @classmethod
    def _validate_secops_backup_window(cls, v: str) -> str:
        if v and _SECOPS_BACKUP_WINDOW.fullmatch(v) is None:
            raise ValueError("DM_SECOPS_BACKUP_WINDOW must be empty or HH:MM-HH:MM (UTC).")
        return v

    @property
    def is_production(self) -> bool:
        return self.environment.lower() == "production"

    @property
    def docs_enabled(self) -> bool:
        return self.environment == "development" and self.development_docs

    def master_key_bytes(self) -> bytes:
        """Decode the configured master key from base64 or hex into 32 bytes."""
        raw = self.master_key.get_secret_value().strip()
        if not raw:
            raise ValueError(
                "DM_MASTER_KEY is not set. Generate one with:\n"
                '  python -c "import os,base64;print(base64.b64encode(os.urandom(32)).decode())"'
            )
        for decoder in (base64.b64decode, bytes.fromhex):
            try:
                key = decoder(raw)
            except (binascii.Error, ValueError):
                continue
            if len(key) == 32:
                return key
        raise ValueError("DM_MASTER_KEY must decode (base64 or hex) to exactly 32 bytes.")

    def khs_seed_bytes(self) -> bytes:
        """``DM_KHS_SEED`` when set, else the master key. Twin of kms/main.py ``_khs_seed``."""
        raw = self.khs_seed.get_secret_value().strip()
        if not raw:
            return self.master_key_bytes()
        for decoder in (base64.b64decode, bytes.fromhex):
            try:
                seed = decoder(raw)
            except (binascii.Error, ValueError):
                continue
            if len(seed) == 32 and degenerate_master_key_problem(seed) is None:
                return seed
        raise ValueError("DM_KHS_SEED must decode (base64 or hex) to 32 random bytes.")

    @staticmethod
    def _jwt_secret_entropy_bytes(secret: str) -> int:
        """Approximate the entropy floor of a JWT secret in bytes, to reject obviously weak
        secrets. A hex string counts its decoded bytes, and so does a padded base64 string
        (standard or URL-safe alphabet); anything else counts its raw bytes (a passphrase).
        A secret, raw or decoded, with fewer than ``MIN_DISTINCT_KEY_BYTES`` distinct values
        counts as nothing, like a degenerate master key."""
        raw = secret.strip()
        value = raw.encode()
        if len(raw) % 2 == 0 and re.fullmatch(r"[0-9a-fA-F]+", raw):
            value = bytes.fromhex(raw)
        elif len(raw) % 4 == 0:
            try:
                value = base64.b64decode(raw.translate(str.maketrans("-_", "+/")), validate=True)
            except (binascii.Error, ValueError):
                pass
        if len(set(raw)) < MIN_DISTINCT_KEY_BYTES or len(set(value)) < MIN_DISTINCT_KEY_BYTES:
            return 0
        return len(value)

    def validate_hosted_mail(self) -> None:
        """Hosted mail cannot disclose capabilities through a console fallback."""
        if self.deployment_kind != "hosted" or self.environment.lower() == "development":
            return
        problems = []
        if self.email_backend != "smtp" or not self.smtp_host.strip():
            problems.append("DM_EMAIL_BACKEND=smtp and nonblank DM_SMTP_HOST are required.")
        if not self.smtp_use_tls:
            problems.append("DM_SMTP_USE_TLS must be true (verified STARTTLS).")
        if not self.email_verification:
            problems.append("DM_EMAIL_VERIFICATION must be true for hosted deployments.")
        try:
            _SENDER.validate_python(parseaddr(self.email_from)[1])
        except ValidationError:
            problems.append(
                "DM_EMAIL_FROM must be a sender address on a real mail domain "
                "(not empty or a reserved domain such as .local)."
            )
        if problems:
            raise RuntimeError("Insecure hosted mail configuration: " + " ".join(problems))

    @staticmethod
    def _valid_webauthn_origin(origin: str) -> bool:
        """Validate exact configured origins without expanding an assertion allowlist."""
        prefix = "android:apk-key-hash:"
        if origin.startswith(prefix):
            digest = origin[len(prefix) :]
            try:
                decoded = base64.b64decode(digest + "=", altchars=b"-_", validate=True)
                return (
                    len(decoded) == 32
                    and base64.urlsafe_b64encode(decoded).decode().rstrip("=") == digest
                )
            except (ValueError, binascii.Error):
                return False
        try:
            parsed = urlsplit(origin)
            host = parsed.hostname or ""
            port = parsed.port
            if not host or host in ("localhost", "127.0.0.1", "::1") or host.endswith(".localhost"):
                return False
            if any(
                not label
                or not all(c.isascii() and (c.isalnum() or c == "-") for c in label)
                or label.startswith("-")
                or label.endswith("-")
                for label in host.split(".")
            ):
                return False
            authority = host + (f":{port}" if port is not None else "")
            return parsed.scheme == "https" and origin == "https://" + authority
        except ValueError:
            return False

    def operator_console(self) -> OperatorConsole:
        """Derive and validate the operator console's trusted origin, RP ID and origin lists.

        Trusted configuration only, never a request's Host/Origin/Forwarded headers, and no
        network lookup. The RP ID is the console origin's exact host; the WebAuthn and browser
        origin lists are that one origin, and an explicit override must equal it. Raises
        ValueError (fixed text) on anything else. Production startup and the operator passkey
        ceremonies call it.
        """
        refused = ValueError("operator console configuration is invalid")
        origin = self.admin_console_origin
        try:
            parts = urlsplit(origin)
            port = parts.port
        except ValueError:
            raise refused from None
        host = parts.hostname or ""
        canonical = f"{parts.scheme}://{host}" + ("" if port is None else f":{port}")
        plain_http = parts.scheme == "http" and host == "localhost"
        # Explicit allowlist (the loopback-cookie rule's own name): an unknown or misspelt
        # environment such as "prod" never gets the plain-HTTP localhost console.
        development = self.environment.lower() in _DEVELOPMENT_ENVIRONMENTS
        if (
            origin != canonical
            or port in (0, {"https": 443, "http": 80}.get(parts.scheme, 0))
            or not _DNS_NAME.fullmatch(host)
            or re.fullmatch(r"[0-9.]+", host)  # an RP ID is never an IP literal
            or not (parts.scheme == "https" or (plain_http and development))
            # A private console is HTTPS on the default port; a deployment's extension may
            # narrow its host further (operator_console_host below).
            or (self.admin_private and (port is not None or parts.scheme != "https"))
            or (
                self.deployment_kind == "hosted"
                and self.environment.lower() == "production"
                and not self.admin_private
            )
            or (self.admin_webauthn_rp_id and self.admin_webauthn_rp_id != host)
            or (self.admin_webauthn_origins and self.admin_webauthn_origins != [origin])
            # Unconditional: a default loopback list never stays active beside a custom console.
            or self.browser_admin_origins != [origin]
            or origin in self.browser_user_origins
            or origin in self.webauthn_origin_list
            # Development shares RP "localhost" across both realms (ports differ); deployed
            # consoles never share the patient RP.
            or (host == self.webauthn_rp_id and not (plain_http and development))
        ):
            raise refused
        from app.extensions import operator_console_host_allowed  # it imports this module

        if not operator_console_host_allowed(self, host):
            raise refused
        return OperatorConsole(origin, host, (origin,), (origin,))

    def validate_kms_probe_settings(self) -> None:
        """API startup, service mode only: the probe credential must be real and
        independent. Never derived from the service token — its holder could then claim the
        probe's reserve. Compose's published development default is refused when hosted."""
        if self.kms_backend.strip().lower() != "service":
            return
        probe = self.kms_probe_token.get_secret_value()
        if len(probe) < 32 or not probe.isascii():
            raise RuntimeError(
                "DM_KMS_PROBE_TOKEN must be at least 32 ASCII characters in service mode — "
                "the readiness probe's own key-service credential. Generate one with: "
                'python -c "import secrets; print(secrets.token_urlsafe(48))"'
            )
        if hmac.compare_digest(probe.encode(), self.kms_service_token.get_secret_value().encode()):
            raise RuntimeError("DM_KMS_PROBE_TOKEN must differ from DM_KMS_SERVICE_TOKEN.")
        if self.environment.lower() in ("production", "staging") and probe.startswith("dev-only"):
            raise RuntimeError(
                "DM_KMS_PROBE_TOKEN is the published development default; set a real one."
            )

    def _degenerate_master_key_problem(self) -> str | None:
        """A configured master key that decodes but is degenerate. Empty or malformed keys are
        reported by the checks that need the key (master_key_bytes), not here."""
        if not self.master_key.get_secret_value().strip():
            return None
        try:
            key = self.master_key_bytes()
        except ValueError:
            return None
        return degenerate_master_key_problem(key)

    def _is_published_test_master_key(self) -> bool:
        """The configured key decodes to the published test key, in either encoding."""
        if not self.master_key.get_secret_value().strip():
            return False
        try:
            key = self.master_key_bytes()
        except ValueError:
            return False
        return key == base64.b64decode(PUBLISHED_TEST_MASTER_KEY)

    def validate_startup_secrets(self) -> None:
        """Refuse published or degenerate secrets in EVERY environment, development included.

        Runs from validate_for_production, so the API lifespan and the worker startup both
        reach it. It is a startup check, not a Settings validator, on purpose: operator tools
        must still load a degenerate key to move data off it (`rewrap-master` reads the
        configured OLD key through get_kms), and Settings fixtures stay constructible.
        Production and staging report the same problems in their own list."""
        problems: list[str] = []
        if self.jwt_secret.get_secret_value().strip() in ("", PUBLISHED_JWT_SECRET):
            problems.append(
                "DM_JWT_SECRET must be set to a strong random value: the published default "
                "(or an empty value) lets anyone sign a sign-in for any user or operator. "
                "Generate one with:\n" + _GENERATE_RANDOM_VALUE
            )
        elif self._jwt_secret_entropy_bytes(self.jwt_secret.get_secret_value()) < 32:
            problems.append(
                "DM_JWT_SECRET is too weak: it must carry at least 32 bytes (256 bits) of "
                "entropy. Generate one with:\n" + _GENERATE_RANDOM_VALUE
            )
        master = self._degenerate_master_key_problem()
        if master:
            problems.append(master)
        if problems:
            raise RuntimeError(
                f"Insecure {self.environment.lower()} configuration:\n- " + "\n- ".join(problems)
            )

    def validate_for_production(self) -> None:
        """Fail fast on insecure defaults when running in production — and in staging,
        which is held to the same bar: it must never be the place where an insecure
        default silently works. Two deliberate exceptions keep a self-hosted staging copy
        runnable on one machine: console mail and localhost passkeys. Every other
        environment still gets the always-on secret checks (validate_startup_secrets)."""
        if self.deployment_kind == "hosted" and self.password_hibp_enabled:
            raise ValueError("DM_PASSWORD_HIBP_ENABLED must be false for hosted deployments.")
        if self.deployment_kind == "hosted" and (
            not self.clamav_host.strip() or not self.malware_scan_fail_closed
        ):
            raise RuntimeError("Invalid hosted scanner configuration")
        if self.environment.lower() not in ("production", "staging"):
            self.validate_startup_secrets()
            return
        self.validate_hosted_mail()
        from app.extensions import validate_extension_settings

        validate_extension_settings(self)
        if self.deployment_kind == "hosted":
            origin = urlsplit(self.parser_runner_url)
            if (
                not self.parser_sandbox
                or origin.scheme != "https"
                or not origin.hostname
                or origin.username
                or origin.password
                or origin.path not in ("", "/")
                or origin.query
                or origin.fragment
                or len(self.parser_runner_token.get_secret_value().encode()) < 32
            ):
                raise RuntimeError("Invalid hosted parser runner configuration")
        problems: list[str] = []
        if not self.redis_url.strip():
            problems.append("DM_REDIS_URL is required for security admission.")
        if "*" in self.cors_origins:
            # The API allows credentials cross-origin, so a wildcard would hand every site the
            # signed-in session.
            problems.append("DM_CORS_ORIGINS must list exact origins, never '*'.")
        elif any(not origin.lower().startswith("https://") for origin in self.cors_origins):
            # Credentialed CORS to a plain-HTTP origin (the localhost development defaults
            # included) lets any page or process serving that origin call the API as the
            # signed-in user.
            problems.append(
                "DM_CORS_ORIGINS must list only https:// origins, such as "
                '["https://app.example.com","https://admin.example.com"].'
            )
        for name, value in (
            ("DM_WEB_BASE_URL", self.web_base_url),
            ("DM_PUBLIC_BASE_URL", self.public_base_url),
        ):
            if value.strip() and not value.strip().lower().startswith("https://"):
                # Reset, invitation and share links are built from it: a plain-HTTP link
                # carries its token in the clear.
                problems.append(f"{name} must be an https:// address.")
        try:
            # The operator console's origin and passkey identity: checked here, so a bad value
            # stops the start-up instead of refusing every operator sign-in later with a 503.
            # Empty means no console is configured: every operator ceremony refuses (fail closed).
            if self.admin_console_origin:
                self.operator_console()
        except ValueError:
            problems.append(
                "DM_ADMIN_CONSOLE_ORIGIN is not a usable operator console origin: an https:// "
                "origin with a DNS host and no path, also the only entry of the console's "
                "WebAuthn and browser origin lists, and not one of the patient app's origins."
            )
        profile_guidance = (
            "Choose the installation profile:\n"
            "  plain compose/direct:\n"
            "    DM_CLIENT_IP_MODE=direct\n"
            "  behind the bundled edge:\n"
            "    DM_CLIENT_IP_MODE=caddy\n"
            "    DM_TRUSTED_PROXY_PEERS=service:edge\n"
            "  unverified relay:\n"
            "    DM_CLIENT_IP_MODE=unverified_proxy"
        )
        if self.client_ip_mode is None:
            if self.trust_proxy_headers:
                problems.append(
                    "DM_TRUST_PROXY_HEADERS=true requires DM_CLIENT_IP_MODE and "
                    "DM_TRUSTED_PROXY_PEERS; use unverified_proxy for an unverified relay. "
                    + profile_guidance
                )
            else:
                problems.append(
                    "DM_CLIENT_IP_MODE must be selected explicitly. " + profile_guidance
                )
        elif self.trust_proxy_headers and self.client_ip_mode == "direct":
            problems.append(
                "DM_TRUST_PROXY_HEADERS=true contradicts DM_CLIENT_IP_MODE=direct; "
                "remove the deprecated flag after selecting the installation profile. "
                + profile_guidance
            )
        for realm in ("user", "admin"):
            name = f"browser_{realm}_origins"
            origins = getattr(self, name)
            if (
                name not in self.model_fields_set
                or not origins
                or any(urlsplit(o).scheme != "https" for o in origins)
            ):
                problems.append(f"DM_{name.upper()} requires explicit nonempty HTTPS origins.")
        for name in (
            "auth_deployment_epoch",
            "auth_region",
            "auth_user_issuer",
            "auth_admin_issuer",
            "auth_user_audience",
            "auth_admin_audience",
        ):
            if name not in self.model_fields_set:
                problems.append(f"DM_{name.upper()} must be set explicitly.")
        if self.auth_deployment_epoch.int <= 1:
            problems.append("DM_AUTH_DEPLOYMENT_EPOCH must be a non-development external UUID.")
        if (
            self.auth_region == "development"
            or re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", self.auth_region) is None
        ):
            problems.append("DM_AUTH_REGION must be an installation-specific region namespace.")
        for realm in ("user", "admin"):
            issuer = getattr(self, f"auth_{realm}_issuer")
            try:
                parsed = urlsplit(issuer)
                valid = (
                    parsed.scheme == "https"
                    and parsed.hostname
                    and parsed.port != 0
                    and parsed.username is None
                    and parsed.password is None
                    and not parsed.query
                    and not parsed.fragment
                    and "?" not in issuer
                    and "#" not in issuer
                    and "*" not in issuer
                    and not any(c.isspace() for c in issuer)
                )
            except ValueError:
                valid = False
            if not valid:
                problems.append(
                    f"DM_AUTH_{realm.upper()}_ISSUER must be an exact HTTPS issuer "
                    "without credentials, query, fragment or wildcard."
                )
            audience = getattr(self, f"auth_{realm}_audience")
            if (
                not audience.strip()
                or audience in ("dossiermd:development:user", "dossiermd:development:admin")
                or "*" in audience
                or any(c.isspace() for c in audience)
            ):
                problems.append(
                    f"DM_AUTH_{realm.upper()}_AUDIENCE must be an exact nonblank audience."
                )
        if self.auth_user_audience == self.auth_admin_audience:
            problems.append("DM_AUTH_USER_AUDIENCE and DM_AUTH_ADMIN_AUDIENCE must differ.")
        if self.auth_user_issuer == self.auth_admin_issuer:
            problems.append("DM_AUTH_USER_ISSUER and DM_AUTH_ADMIN_ISSUER must differ.")
        for name in (
            "access_token_ttl_seconds",
            "refresh_token_ttl_seconds",
            "session_idle_ttl_seconds",
            "session_absolute_ttl_seconds",
            "admin_access_token_ttl_seconds",
            "admin_session_idle_ttl_seconds",
            "admin_session_absolute_ttl_seconds",
        ):
            if getattr(self, name) <= 0:
                problems.append(f"DM_{name.upper()} must be positive.")
        if self.access_token_ttl_seconds > 900:
            problems.append("DM_ACCESS_TOKEN_TTL_SECONDS must not exceed 900.")
        if self.session_idle_ttl_seconds > self.session_absolute_ttl_seconds:
            problems.append(
                "DM_SESSION_IDLE_TTL_SECONDS must not exceed DM_SESSION_ABSOLUTE_TTL_SECONDS."
            )
        # Operator sessions never exceed 5 min access / 30 min idle / 8 h absolute.
        for name, ceiling in (
            ("admin_access_token_ttl_seconds", 300),
            ("admin_session_idle_ttl_seconds", 1800),
            ("admin_session_absolute_ttl_seconds", 28800),
        ):
            if getattr(self, name) > ceiling:
                problems.append(f"DM_{name.upper()} must not exceed {ceiling}.")
        if self.admin_session_idle_ttl_seconds > self.admin_session_absolute_ttl_seconds:
            problems.append(
                "DM_ADMIN_SESSION_IDLE_TTL_SECONDS must not exceed "
                "DM_ADMIN_SESSION_ABSOLUTE_TTL_SECONDS."
            )
        if self.is_production and self.deployment_kind == "self_hosted":
            if "email_backend" not in self.model_fields_set:
                problems.append("DM_EMAIL_BACKEND must be selected explicitly in production.")
            elif self.email_backend == "console":
                import logging

                logging.getLogger("mm.config").warning(
                    "DM_EMAIL_BACKEND=console: outgoing mail contents are printed locally."
                )
        if self.development_docs:
            problems.append("DM_DEVELOPMENT_DOCS must be false outside development.")
        if self.jwt_secret.get_secret_value().strip() in ("", PUBLISHED_JWT_SECRET):
            problems.append("DM_JWT_SECRET must be set to a strong random value.")
        elif self.jwt_secret.get_secret_value().strip() in PUBLISHED_TEST_JWT_SECRETS:
            problems.append(
                "DM_JWT_SECRET is the published test-only value. Generate one with:\n"
                + _GENERATE_RANDOM_VALUE
            )
        elif self._jwt_secret_entropy_bytes(self.jwt_secret.get_secret_value()) < 32:
            # HS256 signs BOTH the patient and admin token realms; a weak secret is offline-
            # crackable from any captured token and forges everything. Require ≥256 bits —
            # like the strictly-validated 32-byte DM_MASTER_KEY.
            problems.append(
                "DM_JWT_SECRET is too weak: it must carry at least 32 bytes (256 bits) of "
                "entropy. Generate one with:\n"
                '  python -c "import secrets; print(secrets.token_urlsafe(48))"'
            )
        if urlsplit(self.database_url).password == "dossiermd":  # noqa: S105 - the published default
            problems.append(
                "DM_DATABASE_URL uses the published development password. Set "
                "DM_POSTGRES_PASSWORD in .env (Compose builds the URL from it)."
            )
        if self.session_mode != "enforce":
            problems.append(
                "DM_SESSION_MODE must be 'enforce' in production/staging (server-side sessions)."
            )
        backend = self.kms_backend.strip().lower()
        if self.tno_mode != "enforce":
            problems.append(
                "DM_TNO_MODE must be 'enforce' in production/staging (zero-standing-key custody)."
            )
        elif backend == "local" and not self.allow_local_kms_in_prod:
            problems.append(
                "DM_KMS_BACKEND=local cannot run with DM_TNO_MODE=enforce in production/staging; "
                "use DM_KMS_BACKEND=service so KHS/OPRF and worker epoch seeds live outside app."
            )
        elif backend == "vault":
            # The OPAQUE sign-in keys and worker key epochs live only in the key service;
            # Vault transit wraps keys but cannot serve them.
            problems.append(
                "DM_KMS_BACKEND=vault cannot run with DM_TNO_MODE=enforce in production/staging; "
                "use DM_KMS_BACKEND=service."
            )
        # A blank token leaves 72-hour recovery off (recovery_hsm_client.recovery_hsm_enabled).
        recovery_token = self.recovery_hsm_token.get_secret_value().strip()
        if recovery_token and (len(recovery_token) < 32 or recovery_token.startswith("dev-only")):
            # docker-compose.yml's fallback for the recovery service itself is public.
            problems.append(
                "DM_RECOVERY_HSM_TOKEN must be at least 32 characters and not the published "
                "development default. Generate one with: "
                'python -c "import secrets; print(secrets.token_urlsafe(48))"'
            )
        if self.ai_service_url and len(self.ai_service_token.get_secret_value()) < 32:
            problems.append(
                "DM_AI_SERVICE_TOKEN must be at least 32 characters when DM_AI_SERVICE_URL is "
                "set: the ai service refuses every call without it. Generate it with: "
                "python3 scripts/make_env.py"
            )
        if backend not in ("local", "service", "vault"):
            problems.append(
                f"DM_KMS_BACKEND={self.kms_backend!r} is not implemented (local|service|vault)."
            )
        elif backend == "service":
            if not self.kms_service_url:
                problems.append("DM_KMS_SERVICE_URL is required when DM_KMS_BACKEND=service.")
            token = self.kms_service_token.get_secret_value()
            if len(token) < 32:
                problems.append(
                    "DM_KMS_SERVICE_TOKEN must be at least 32 characters — it is the only thing "
                    "standing between a compromised component and the unwrap API. Generate one "
                    'with: python -c "import secrets; print(secrets.token_urlsafe(48))"'
                )
            elif token.startswith("dev-only"):
                # docker-compose.yml's fallback is public, so it guards nothing.
                problems.append(
                    "DM_KMS_SERVICE_TOKEN is the published development default. Set "
                    "DM_KMS_SERVICE_TOKEN and DM_KMS_WORKER_TOKEN in .env, generating each "
                    'with: python -c "import secrets; print(secrets.token_urlsafe(48))"'
                )
            # Private component network only. A public URL would put the unwrapped DEK on the
            # open internet and make the key service reachable from outside the deployment.
            host = self.kms_service_url.split("://")[-1].split("/")[0].split(":")[0].lower()
            if "." in host and not host.endswith(".internal"):
                problems.append(
                    f"DM_KMS_SERVICE_URL host {host!r} looks public. The key service must be "
                    "reached over the app's PRIVATE component network (e.g. http://kms:8002) — "
                    "unwrapped DEKs travel over this connection."
                )
            if self.master_key.get_secret_value().strip():
                # The entire point of this backend is that the app process does NOT hold the
                # key. If DM_MASTER_KEY is still in the app's environment (an `env_file` that
                # feeds every component, a leftover from `local`), an RCE reads it straight out
                # of /proc/self/environ and the key service bought nothing. Set the key ONLY on
                # the kms component.
                problems.append(
                    "DM_MASTER_KEY must NOT be set on the app when DM_KMS_BACKEND=service — "
                    "the key belongs only to the kms component. Remove it from this component's "
                    "environment (scope the secret to the `kms` component)."
                )
            if self.khs_seed.get_secret_value().strip():
                problems.append(
                    "DM_KHS_SEED must NOT be set on the app when DM_KMS_BACKEND=service — like "
                    "the master key, it belongs only to the kms component."
                )
        elif backend == "vault":
            if not self.vault_addr:
                problems.append("DM_VAULT_ADDR is required when DM_KMS_BACKEND=vault.")
            if not self.vault_token.get_secret_value() and not (
                self.vault_role_id.get_secret_value() and self.vault_secret_id.get_secret_value()
            ):
                problems.append(
                    "DM_KMS_BACKEND=vault needs DM_VAULT_TOKEN, or DM_VAULT_ROLE_ID + "
                    "DM_VAULT_SECRET_ID (AppRole is preferred — static tokens don't rotate)."
                )
            if self.vault_addr and not self.vault_addr.lower().startswith("https://"):
                problems.append(
                    "DM_VAULT_ADDR must be https:// — the unwrapped DEK comes back over this "
                    "connection, so plaintext http would hand every key to the network."
                )
        elif backend == "local" and not self.allow_local_kms_in_prod:
            # Self-hosting on `local` is legitimate and documented — but on a HOSTED deployment
            # it means the master key lives in the same process that parses uploaded PDFs,
            # images and zips, so one parser RCE yields the root of the whole system. Make that
            # a conscious opt-in rather than a default nobody reviewed.
            problems.append(
                "DM_KMS_BACKEND=local keeps the master key in application memory, in the same "
                "process that parses untrusted uploads. Use DM_KMS_BACKEND=service for a hosted "
                "deployment, or set DM_ALLOW_LOCAL_KMS_IN_PROD=true to accept the risk "
                "(appropriate for a single-tenant self-host)."
            )
        if self.auto_create_schema:
            problems.append("DM_AUTO_CREATE_SCHEMA must be false (use Alembic migrations).")
        if self.sql_echo:
            problems.append(
                "DM_SQL_ECHO must be false (it logs ciphertext, password hashes, and PHI)."
            )
        if not (self.web_base_url.strip() or self.public_base_url.strip()):
            problems.append(
                "DM_WEB_BASE_URL must be set: share links, report links, invites, password "
                "reset and the health-provider OAuth redirect are all built from it, and would "
                "otherwise point at http://localhost:7401."
            )
        if not self.email_verification and self.signup_mode == "open":
            problems.append(
                "DM_EMAIL_VERIFICATION=false with DM_SIGNUP_MODE=open lets anyone on the network "
                "sign up with any address, including yours, without proving it. Configure SMTP "
                "and keep verification on, or set DM_SIGNUP_MODE=invite."
            )
        if self.email_verification and not (
            self.email_backend == "smtp" and self.smtp_host.strip()
        ):
            problems.append(
                "DM_EMAIL_VERIFICATION is on but no mail transport is configured "
                "(DM_EMAIL_BACKEND=smtp + DM_SMTP_HOST): new accounts could never receive "
                "their code. Configure SMTP, or set DM_EMAIL_VERIFICATION=false together with "
                "DM_SIGNUP_MODE=invite (see SECURITY.md)."
            )
        blob = self.blob_backend.lower()
        if blob == "s3" and not self.blob_s3_bucket:
            problems.append(
                "DM_BLOB_BACKEND=s3 requires DM_BLOB_S3_BUCKET (+ endpoint/region/keys)."
            )
        elif blob == "fs" and not self.blob_fs_root:
            problems.append("DM_BLOB_BACKEND=fs requires DM_BLOB_FS_ROOT.")
        # Only the `local` backend needs a master key in THIS process. With `service` or
        # `vault` the key lives elsewhere by design — demanding it here would force operators to
        # put the very secret we're trying to remove back into the app's environment.
        if backend == "local":
            try:
                self.master_key_bytes()
            except ValueError as exc:
                problems.append(str(exc))
        degenerate = self._degenerate_master_key_problem()
        if degenerate:
            problems.append(degenerate)
        if self._is_published_test_master_key():
            problems.append(
                "DM_MASTER_KEY is the published test-only key. Generate one with:\n"
                + _GENERATE_MASTER_KEY
                + "\nData already wrapped under the old key moves to the new one with "
                "`python -m app.cli rewrap-master --new-key <new key>`."
            )
        if (
            self.inbound_postmark_user.strip()
            and not self.inbound_postmark_password.get_secret_value().strip()
        ):
            problems.append(
                "DM_INBOUND_POSTMARK_USER requires DM_INBOUND_POSTMARK_PASSWORD (basic auth for "
                "the inbound mail webhook)."
            )
        after = self.inbound_imap_after.strip()
        if after != "delete" and not (after.startswith("move:") and after[5:].strip()):
            problems.append("DM_INBOUND_IMAP_AFTER must be 'delete' or 'move:<folder>'.")
        webhook_url = self.secops_webhook_url.get_secret_value()
        heartbeat_url = self.secops_heartbeat_url.get_secret_value()
        if webhook_url:
            if not _is_usable_https_url(webhook_url):
                problems.append(
                    "DM_SECOPS_WEBHOOK_URL must be https:// with a host and no credentials."
                )
            if len(self.secops_webhook_secret.get_secret_value().strip().encode()) < 32:
                problems.append(
                    "DM_SECOPS_WEBHOOK_SECRET must be at least 32 bytes when "
                    "DM_SECOPS_WEBHOOK_URL is set: it signs every alert sent off-host."
                )
        if heartbeat_url and not _is_usable_https_url(heartbeat_url):
            problems.append(
                "DM_SECOPS_HEARTBEAT_URL must be https:// with a host and no credentials."
            )
        if self.is_production:  # staging may keep localhost passkeys (a self-host test copy)

            def _is_local(host: str) -> bool:
                host = host.strip().lower().rstrip(".")
                return host in ("localhost", "127.0.0.1", "::1") or host.endswith(".localhost")

            if _is_local(self.webauthn_rp_id):
                problems.append(
                    "DM_WEBAUTHN_RP_ID must be your registrable domain (e.g. example.com), not "
                    "localhost — passkeys bind to it."
                )
            origins = self.webauthn_origin_list
            if not origins or any(not self._valid_webauthn_origin(o) for o in origins):
                problems.append(
                    "DM_WEBAUTHN_ORIGINS must list only your public origins (e.g. "
                    "https://app.example.com), not localhost."
                )
        if problems:
            raise RuntimeError(
                f"Insecure {self.environment.lower()} configuration:\n- " + "\n- ".join(problems)
            )


@lru_cache
def get_settings() -> Settings:
    return Settings()
