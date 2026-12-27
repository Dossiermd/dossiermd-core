---
title: "The backend API"
sidebar_label: "Backend API"
sidebar_position: 2
description: "How the FastAPI application is assembled, how its layers divide the work, and the conventions every endpoint follows."
---

# The backend API

The backend is one asynchronous FastAPI application in [`app/`](gh:app/). Every client uses it:
the patient web app, the phones, the operator console, the public `/api/v1` and the assistant
connectors. This page explains how the application is put together and the rules that every
endpoint follows, so that a contributor can find the right place for a change and a reviewer can
check that a path does what it should.

## Start-up

[`create_app`](gh:app/main.py) in `app/main.py` builds the application, and the module-level
`app` is what Uvicorn serves. The `lifespan` function runs before the first request:

1. It runs `Settings.validate_for_production()`, which refuses to start a production deployment
   with insecure defaults (a weak JWT secret, SQL echo on, a master key beside a remote
   key service, and so on). Production and staging must also run `DM_TNO_MODE=enforce`, the
   zero-standing-key custody mode. In every environment, development included, it refuses the
   published default JWT secret and a degenerate master key, such as all zeros.
2. With the `local` key backend, it checks that the master key loads. It installs the
   process-launch guard (`app/security/exec_guard.py`), which logs any child process the API
   should never start, and four other signs of foreign code: a connection to a host the product
   does not use, code built from text, a native library from outside the interpreter's
   directories, and a read of a file that holds secrets. It records and never blocks.
3. If `DM_AUTO_CREATE_SCHEMA` is true (the development default), it runs the migrations: the core chain, then each loaded extension's.
   In production this setting must be false and the operator runs migrations.
4. It connects to Redis and installs the `ArqDispatcher`, which sends background work to the
   worker. In development, if Redis is not reachable, it falls back to the `InlineDispatcher`,
   which runs the same work in the API process, and keeps retrying Redis. Staging and production
   refuse to start without Redis.
5. It freezes route registration ([`app/route_freeze.py`](gh:app/route_freeze.py)), so no code
   can add a route after start-up.

On shutdown it cancels its background loops, gives queued outgoing mail a few seconds to send,
closes Redis and disposes of the database pool.

## The middleware stack

Every request passes through the same layers before it reaches a route. The order matters, so
it is drawn here from the outside in.

```mermaid
flowchart TB
  access["AccessLogMiddleware"]
  docs["GeneratedDocsDenialMiddleware"]
  cors["CORS"]
  block["NetworkBlockMiddleware"]
  restore["RestoreGateMiddleware"]
  headers["SecurityHeadersMiddleware"]
  signal["ClientSignalMiddleware"]
  grant["VaultGrantMiddleware"]
  bodycap["PublicBodyCapMiddleware"]
  metrics["MetricsMiddleware"]
  auditctx["AuditContextMiddleware"]
  routes["Routers"]
  access --> docs --> cors --> block --> restore --> headers --> signal --> grant --> bodycap --> metrics --> auditctx --> routes
```

The stack is assembled in `create_app` and `_CorsOutermostApp.build_middleware_stack` in
[`app/main.py`](gh:app/main.py).

- **Access logging** is outermost, so even a refused request is logged, by route template and
  never with its parameters.
- **Generated-docs denial** answers 404 for the generated API documentation paths before any
  other layer, including CORS preflight and session work.
- **CORS** wraps the rest of the stack, including Starlette's error handler, so that a browser on
  another origin can still read an unexpected 500 as an error rather than as a network failure.
  The allowed origins are `DM_CORS_ORIGINS` plus the configured browser origins. At this level
  the stack also stamps the baseline security headers on every response, including CORS
  preflights and errors, and rewrites every 429 into one shape with a `Retry-After` header.
- **Network blocks** refuse a blocked network before any session or database work. The blocks
  come from the security operations console.
- **The restore gate** answers a retryable 503 while a restored database is still re-applying
  erasures, so no request reads data that should already be gone.
- **Security headers** stamp the baseline headers on every response
  ([browser and HTTP hardening](../security/web-hardening.md)).
- **The client signal** reads the app's version and capability headers and answers 426 to an app
  older than the operator's minimum version
  ([ADR-0062](/adr/0062-client-version-signal-and-minimum-version)).
- **The vault grant** layer notes when the request's headers arrived and keeps its
  `X-Vault-Grant` header for the crypto boundary. That header carries a zero-standing-key
  family's key, sealed by the member's app ([the crypto boundary](#the-crypto-boundary)).
- **The body cap** counts request-body bytes against a per-route limit: small for public and
  sign-in routes, larger for uploads.
- **Metrics** time the routed handler, and **audit context** records the request's client
  details for any audit row written during it.

## Packages and layers

The code is split by responsibility. A request usually moves down this diagram and back.

```mermaid
flowchart TB
  routers["app/api: routers"]
  v1["app/api/v1: public API"]
  mcp["app/mcp*: MCP servers"]
  deps["app/deps.py: auth dependencies"]
  schemas["app/schemas: Pydantic models"]
  services["app/services: domain logic"]
  security["app/security: keys, crypto, locks"]
  audit["app/audit: audit log"]
  models["app/models: SQLAlchemy tables"]
  tasks["app/tasks.py: follow-up dispatch"]
  routers --> deps
  routers --> schemas
  routers --> services
  v1 --> routers
  mcp --> routers
  mcp --> services
  services --> security
  services --> audit
  services --> models
  services --> tasks
```

- **[`app/api/`](gh:app/api/)** holds the routers, one module per domain (records,
  measurements, documents, supplement, journal, sharing, and so on). The aggregate router in
  [`app/api/__init__.py`](gh:app/api/__init__.py) includes them all. Almost every patient route
  sits under the prefix `/families/{family_id}`, because the family is the unit of access and
  encryption ([ADR-0003](/adr/0003-family-as-the-tenancy-boundary)). Operator routes sit under
  `/admin`, and public capability routes (share links, intake forms) under `/shared` and
  `/capabilities`.
- **[`app/schemas/`](gh:app/schemas/)** holds the Pydantic request and response models. These
  generate `openapi.json`, the contract that the clients' types come from
  ([the API contract](../design/api-contract.md)).
- **[`app/services/`](gh:app/services/)** holds the domain logic: validation rules, queries
  that several routes share, encryption of a domain's fields, imports, sharing, erasure and so
  on. Routers are not thin by rule. Many handlers query and decrypt directly and call a service
  for the shared parts. When logic is used by more than one surface (the web routes, `/api/v1`
  and the MCP tools, for example), it belongs in a service so there is one definition.
- **[`app/models/`](gh:app/models/)** holds the SQLAlchemy 2.0 table definitions. All database
  access is asynchronous, through asyncpg.
- **[`app/security/`](gh:app/security/)** holds the key hierarchy (`kms.py`, `envelope.py`,
  `boundary.py`, `rotation.py`, `recovery.py`), OPAQUE sign-in (`opaque.py`), the paths by which
  a zero-standing-key family's keys reach a request or a job (`vault_grant.py`,
  `grant_context.py`, `worker_ticket.py`), tokens and passwords, the data tiers and the
  per-family locks.
- **[`app/audit/`](gh:app/audit/)** writes the append-only audit log. Every privileged action
  calls `record_audit`.
- **[`app/export/`](gh:app/export/)**, **[`app/backup/`](gh:app/backup/)** and
  **[`app/rag/`](gh:app/rag/)** hold the portable archive and its viewer data, the encrypted
  backup format and restore, and the assistant's search index.
- **[`app/config.py`](gh:app/config.py)** is the one `Settings` object. Every setting has the
  `DM_` prefix and is read through `get_settings()`, never from `os.environ`
  ([configuration reference](../../reference/configuration.md)).

## Authentication and authorisation

FastAPI dependencies in [`app/deps.py`](gh:app/deps.py) decide who the caller is and what they
may touch. Each endpoint declares the one it needs.

| Dependency | Who passes | Used on |
| --- | --- | --- |
| `get_current_user` | Any signed-in patient login with a valid session | Account routes |
| `require_family_access` | Any member of the path family, including a `viewer` | Reads |
| `require_family_member` | `member` role or higher | Every create, edit and delete of health data |
| `require_family_admin` | `owner` or `admin` | Destructive and family-level actions: deleting a person, invitations, sharing policy, imports |
| `require_flag(key)` | Callers for whom the feature flag is on | Feature-gated routes |
| `get_current_admin`, `require_admin_role` | Operators, in the separate admin realm | `/admin` routes |
| `resolve_api_caller`, `require_scope` | A personal access token with the right scope | `/api/v1` |

`get_current_user` reads a short-lived bearer access token. The phones keep their session in
the device's secure storage. The web app holds the access token in memory and refreshes it
through an HTTP-only cookie session (the browser transport), as the operator console does in its
own realm. The dependency rereads the server-side session record on every request.

`get_current_user` always compares the token's version with the user's
`token_version`, so a password change or reset ends older sessions at once. It also makes the
public demo account read-only at this single point: a demo login cannot send a write.

There are four family roles, from most to least: `owner`, `admin`, `member` and `viewer`. A
`viewer` reads only. [`tests/test_viewer_permissions.py`](gh:tests/test_viewer_permissions.py)
walks every route and fails if a write endpoint is reachable with viewer rights, so a new write
endpoint is covered without anyone remembering to add a test.

The operator realm is separate: its own table (`admin_users`), its own token realm claim and its
own dependencies. A patient token cannot authenticate an operator route, and the reverse
([the operator console](operator-console.md)). The details of sessions, step-up checks and
recovery are in [authentication and sessions](../security/authentication-and-sessions.md).

### Family scoping

Every query that touches a family's data is keyed on the `family_id` in the path, after the
dependency has checked the caller's membership of that family. A handler never looks a row up by
a caller-supplied `member_id` or resource ID alone. To resolve a person, it calls
[`get_member(session, family_id, member_id)`](gh:app/services/members.py), which answers 404 for a
person in any other family. This is how the API prevents one family reading another's records by
guessing IDs.

## The crypto boundary

Medical content is stored as AES-256-GCM ciphertext under the family's keys. The one
sanctioned way to read or write it is
[`open_family_cipher`](gh:app/security/boundary.py#open_family_cipher):

```python
async with open_family_cipher(
    session, family_id, current.principal, reason="list records", for_write=False
) as cipher:
    title = cipher.decrypt_str(record.title_ciphertext, context=record.aad_context())
```

The context manager takes the family's crypto lock, obtains the family's key, writes a
`key_unwrap` audit row naming the principal and the family (the `reason` argument is not stored;
the row keeps a fixed text or the unwrap count), and yields a `FamilyCipher` for that unit of
work. When the block ends, the key is dropped.

Where the key comes from depends on the family's custody mode
([the encryption model](../security/encryption-model.md#zero-standing-key-families)):

- **A zero-standing-key family** (created under `DM_TNO_MODE=enforce`). The server stores no key
  it can open. The boundary uses the key the caller supplied: the request's `X-Vault-Grant`
  header, the wrapped key inside a personal access token or connector token, or a worker job's
  ticket. With none, it raises a 428 with a code the client acts on: `vault_locked`,
  `vault_grant_stale`, `vault_key_epoch_mismatch`, `vault_private_key_required` when the
  work needs the key for private items, or `vault_pending_batches` when it needs the seed that opens
  entries stored without a key. A device that holds no private key says so inside its grant, and
  lists then leave private entries out; the answer carries `X-Vault-Private-Omitted: 1`.
- **A legacy family** (created under `compat`). The boundary reads the wrapped data key and asks
  the key service to unwrap it. With `enforce` set, this path is refused.

Code that must write with no key present, such as Email in or a connector sync, does not use
this boundary to read. It encrypts to the family's public key, and the next keyed request folds
the batch into ordinary rows.

- **Reads pass `for_write=False`.** The lock is then shared, so many readers of one family run at
  once ([ADR-0054](/adr/0054-shared-crypto-read-locks)). A write takes the lock exclusively. A
  transaction that reads and then writes opens its write scope first, because a shared lock is
  never upgraded.
- **Every call names a principal.** A `Principal` is a user or a named worker, so the audit log
  says who or what decrypted the data.
- **Large decrypt loops run in a thread.** Handlers wrap the loop in `asyncio.to_thread`, because
  AES-GCM releases the GIL and the event loop stays free for other requests.
- **Associated data binds every blob to its place.** The data key is bound to `family:<id>`, and
  each field to its row and column (for example `record:<id>|title_ciphertext`). Moving a blob
  to another column, row or family makes it fail authentication.

The design and its limits are in the [encryption model](../security/encryption-model.md) and
[ADR-0008](/adr/0008-one-audited-plaintext-boundary).

## Transactions and follow-up work

The `get_session` dependency in [`app/db.py`](gh:app/db.py) gives each request one transactional
session. It commits when the handler returns and rolls back on any exception, including a client
disconnect.

Work that must happen after a write, but not inside the request, goes through the dispatch seam
in [`app/tasks.py`](gh:app/tasks.py). A handler asks the dispatcher to propagate a hereditary
record, parse a document, scan a file or build an export. The dispatcher stages that intent in
the same transaction, and `commit_and_run_followups` commits and then hands the intents to the
worker. A rollback discards them. So a job never runs for a write that did not commit.
[Background jobs](background-jobs.md) covers what happens next.

## Errors

The internal API returns FastAPI's usual shape, `{"detail": ...}`. The detail is either a short
message or, where a client must branch on it, a closed code: `{"detail": {"code": "...",
"message": "..."}}`. Some conventions apply everywhere:

- **401 and 403 mean the caller.** A 401 is an authentication problem and a 403 a permission
  problem. Clients may end a session only on the API's own JSON 401 or 403.
- **409 is a conflict with current state**, with a code such as `condition_exists` or
  `measurement_data_unreadable`.
- **422 validation errors never echo input.** The handler drops each error's `input` field, so a
  submitted password or other secret is never sent back.
- **428 asks the client for something and to retry.** A zero-standing-key family's request
  without a usable key gets one of the `vault_*` codes above, and an action that needs recent
  authentication gets its own 428. Neither ends a session.
- **429 and 503 carry `Retry-After`.** A busy key service answers 503 `kms_busy`, never a 401 or
  403, so a client never mistakes a temporary refusal for a signed-out session.
  A record explanation request that meets a row another request holds answers 503
  `record_explanation_busy`. A family whose writes are queued answers a 409 with `Retry-After`.
- **An unhandled exception is a JSON 500**, so a client can tell "the API failed" from "the
  server is unreachable".

The public `/api/v1` has its own stable error shape, `{"error": {"code": ..., "message": ...}}`
([the public API](public-api-and-mcp.md)).

## Idempotency keys

Phones replay writes that were queued offline, and any client can retry a form after a lost
answer. To make both safe, keyed creates accept an `Idempotency-Key` header (8 to 64 letters,
digits, `-` or `_`). [`app/services/idempotency.py`](gh:app/services/idempotency.py) reserves the
key in the same transaction as the write, before anything is written. A replay with the same key
gets the original result instead of a second row. For most forms, when that row was deleted in the
meantime, the same key creates it again. The same key used against a different endpoint,
family or person is a client bug and answers 409. So is a retried invitation with another email
address or role, and a retried upload of another file. A write from the phones' offline queue is
answered before its person is checked, so an entry that was stored leaves the queue even when that
person was deleted since. The table stores the key, the endpoint and the new
row's ID, never the request or response content. The worker prunes old keys.

## Live updates

When data changes, the API publishes a small event, "this resource changed in this family", to a
per-family Redis channel ([`app/realtime.py`](gh:app/realtime.py)). Clients hold a server-sent
events stream on `GET /events`, opened with a one-use ticket from `POST /events/ticket`
([ADR-0050](/adr/0050-one-use-live-update-tickets)), and refetch the named resource through the
normal endpoints. Events carry no health data. Publishing is best-effort; a Redis hiccup never
fails the write that caused it.

Redis does not replay missed events. When the API has lost its Redis connection and subscribed
again, it ends every stream that was open during the gap. Clients reconnect after a short random
delay and refetch what is on screen. The server also sends a `ping` event every 20 seconds. The web
app reopens a stream that delivers nothing for a minute.

## How to find things

| You want | Look in |
| --- | --- |
| The route for a URL | `app/api/<domain>.py`; search for the path segment |
| The rules behind a feature | `app/services/<domain>.py` |
| A table and its columns | `app/models/<domain>.py` |
| A request or response shape | `app/schemas/`, or `openapi.json` at the repository root |
| A setting | `app/config.py` |
| A scheduled or queued job | `app/worker/main.py` |
| Anything that decrypts | callers of `open_family_cipher` |
| Feature flags | `app/services/feature_flags.py` |

The [repository layout reference](../../reference/repository-layout.md) maps the rest of the
repository, and [change an API endpoint or model](../../how-to/contributing/change-the-api.md)
lists the steps a backend change needs, including regenerating the contract.
