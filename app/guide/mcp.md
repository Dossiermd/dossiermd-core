# Architecture: MCP servers (AI assistants)

User guide `devdocs/docs/how-to/integrating/connect-an-ai-assistant.md`; trust model `SECURITY.md`
→ "AI assistants over MCP" and ADR-0055; corners cut are tracked as issues. A Model Context Protocol server on an in-house
core that an extension may mount further realms on; **off by default**, no server-side model.

**Shared core `app/mcp/`** (a stateless subset of MCP Streamable HTTP, not the `mcp` SDK, so the
route policy, limiters, `cost_admission` and access log all apply): POST only, JSON responses, no
SSE or sessions; GET/DELETE answer 405 (`add_mcp_routes`).
- `protocol.py`: JSON-RPC 2.0, batches refused, `MAX_BODY_BYTES` 256 KiB, protocol versions
  `2025-06-18`/`2025-03-26`. A notification answers 202.
- `registry.py`: `Tool`/`Prompt` with a `scope`; `tools/list` and `prompts/list` show only what
  the credential's scopes admit, and a hidden tool answers the same "Unknown tool" as a missing
  one. `ToolRefused(code, data)` becomes an `isError` result; its code and data are closed
  vocabulary, never request or record text. Optional realm hooks `on_call` (audit before the
  call), `on_outcome` (audit after it, with `OUTCOMES` `ok`/`refused`/`error`;
  patient) and `on_hidden` (scope probe). Prompt renders run in a savepoint as tools do.
- `http.py` `mcp_endpoint(resolve, registry, *, realm, allowed_origins, get_redis, commit)`: Origin
  check (a browser Origin outside the realm's app is 403; no Origin passes), body cap, dispatch,
  `Cache-Control: no-store`. **Every tool runs in a savepoint**; a refusal or exception rolls it
  back and never leaks its text. A result's `after_commit` steps (a realtime publish) run only
  after the realm's `commit` seam (the patient realm passes `commit_and_run_followups`; the
  core imports no follow-up machinery), and a step's failure is logged, never returned.
- `shape.py`: `absent(reason)` (`present: false`, not zero), `fence(text)` (wraps in
  `<<<USER_TEXT_START>>>`/`<<<USER_TEXT_END>>>` after replacing any marker inside with `[marker
  removed]`), `tool_payload` (structured content plus the same JSON as text).
- `writes.py`: the preview → confirm handshake. `PreviewSigner` HMACs `realm|credential_id|
  tool|canonical_json(entry)|idempotency_key|exp` with a key HKDF-derived from `DM_JWT_SECRET`
  (info `mcp-preview:<realm>`), TTL 600 s; refusals `preview_required`/`preview_mismatch`/
  `preview_expired`. Idempotency keys match `^[A-Za-z0-9_-]{8,64}$`. Stateless.

**Realm separation (binding).** `tests/test_mcp_realm_guard.py` walks the imports: `app/mcp/` imports
nothing from `app.api.admin*`, `app.services.secops`, `app.api.v1`, `app.deps` or either realm;
an extension's realm never imports `app.mcp_patient` or `app.api.v1`; `app/mcp_patient/` never
imports another realm, `app.api.admin*` or `app.services.secops`. Each realm's credential is
refused everywhere else; no process or bridge holds both.

**Patient realm `app/mcp_patient/`** (`POST /api/v1/mcp`, mounted in the v1 sub-app). Credentials
(`app/services/mcp_connector/`, models `McpClient`/`McpGrant`/`McpToken` in
`app/models/mcp_connector.py`): `dmc_` connector tokens minted on the AI assistants page (`POST
/me/mcp/tokens`, `30d|90d|365d`, default `90d`; keyed (`mcp_token`): the raw token is never stored, so a
retry revokes the connection the first try made and mints a new token), and OAuth 2.1 (`app/api/v1/oauth.py`:
`/api/v1/oauth/{register,authorize,token,revoke}`; DCR and CIMD, PKCE S256, RFC 8707 `resource`;
`dma_` access 3600 s, `dmr_` refresh 30 d rotating, reuse revokes the grant), with discovery at the
root (`app/api/wellknown_oauth.py`: `/.well-known/oauth-protected-resource[/api/v1/mcp]`,
`/.well-known/oauth-authorization-server[/api/v1/oauth]`). Consent is the web page
`/connect/authorize` (`ConnectAuthorizePage`, via `GET/POST /me/mcp/authorize/{handle}`); mint and
approve take the recent-auth `sharing` proof. All stored as SHA-256 digests. Gated by the
per-family `KNOWN_FLAGS` key `mcp_connector` (default False) plus `public_api`: off everywhere, the
OAuth routes and discovery 404; off for the grant's family, the endpoint 404s. PAT rule:
`api_key.revoke_all_for_user` calls `tokens.revoke_all_grants_locked`, so password change/reset,
recovery, email change, closure, bulk revoke and secops secure-account end every grant; sign out
everywhere does not; not keyed on `token_version`. Order in `patient_mcp`: Origin, closed
`mcp.patient.network` (600/min, before the lookup), resolve (`tokens.resolve`: 401
`invalid_token` with `WWW-Authenticate: Bearer resource_metadata=…`; only a bearer matching NO
token row spends `mcp.patient.global`, 6000, and a matched expired or revoked token
always keeps its 401), `mcp.patient.token` (120, keyed on the GRANT so every token of a
connection shares it), `mcp.patient.family` (250 across every assistant into the family),
commit `last_used_at`. `search` and each prompt render also charge
`mcp.patient.family.heavy` (15 across every grant of the family): ≈ 250 + 15×16 = 490
unwraps/min worst case, under the 600/min family KMS pool. Each OAuth approval makes its own `McpGrant` (one sign-in; never reused for the same client), so scope, host, reuse and revoke belong to that sign-in; `tokens.live_grants` is the one rule for which grants Settings lists and the 25-connection cap counts.
OAuth: separate closed per-network buckets `mcp.oauth.token.network` (token, revoke; 600),
`mcp.oauth.authorize.network` (authorize, register; 60), `mcp.oauth.discovery.network` (120),
and `mcp.oauth.global` (600) charged only when a client, code or refresh token matches
nothing (a matched dead refresh token keeps `invalid_grant`); register and authorize also spend the separate `mcp.oauth.state.global` (600)
before creating a client, fetching client metadata or parking a consent; `authorize` never redirects an error to the client. Every `tools/call` and
`prompts/get` writes one `mcp_tool` audit row through the core's `on_outcome` hook
(`server.audit_call`: name + outcome `ok`/`refused`/`error`, grant and token ids). Tools:
reads (`reads.py`) `list_people`,
`list_data`, `get_measurement_summary`, `get_measurement_series`, `get_labs`, `get_records`,
`get_medications`, `get_events`, `get_sleep`, `get_exercise`, `list_documents` (metadata only);
`search`/`fetch` (`search.py`; `search` and every prompt render are charged to the closed
`mcp.patient.search` 20/min per grant before any read, refusing as an `isError` result or a
`-32000` error with `code: "rate_limited"` + `retry_after_seconds`); writes (`writes.py`,
scope `write`, listed only while the login can still write) `log_measurement`, `log_dose`,
`add_event`, each preview → confirm through the app's own quick-log service paths, idempotent on
`idempotency_keys` (the receipt is read BEFORE the preview token: a preview or confirm of an entry its key already wrote answers `already_written`, at any token age (for an hour when it was timed "now"); the receipt's own id is a hash of the confirmed entry under the family key, so the row's later edits, deletion or privacy never change the answer, and a different entry under a reused key answers `idempotency_key_used`). Only this module stamps `ObservationSource.assistant` (`ClientObservationSource` /
`ClientSourceText` refuse it on every client schema), with `source_app` = the grant name frozen at
consent (`tokens.consent_label`: "Claude (claude.ai)"). Prompts (`prompts.py`):
`weekly_review(member_id)`, `doctor_visit_prep(member_id, days: 30|90|180)`,
`medication_check(member_id, medication_id?)`, built from the read functions and carrying
`PATIENT_INSTRUCTIONS`. Not exposed: cycle/reproductive, journal, genetics, insurance, intake,
inbox, support, document contents. Clients: web `AiAssistantsPage` + `ConnectAuthorizePage`,
Android `ui/AiAssistantsScreen.kt`, iOS `Screens/AiAssistantsScreen.swift`, copy twin
`aiAssistants` (`shared/TWINS.md`). No archive-viewer surface: the tables are credentials, excluded
from backup and archive like `personal_access_tokens`.

**Binding rules.**
- **Tools never commit.** They flush; the core owns the savepoint and the commit. A tool that
  commits closes the savepoint and turns a refusal into a 500.
- **Fence every user- or attacker-authored string** (names, titles, notes, document names, event
  attrs, rationale) with `shape.fence`, wherever it sits in the output, prompts included.
- **Tier-2 never leaves.** Patient reads go through the private-filtered service reads the public
  API uses (`exclude_private=True`, `private_egress.source_predicate`), dropping private rows in
  SQL before any limit, count, search hit or decrypt. Health records have one such read,
  `services/records.py read_records_for_egress`: its `decode` opens only the fields the caller
  shows, so `search` opens titles alone. A new read tool is an allowlist entry with
  a Tier-2 test.
- **One family.** Every patient handler resolves `member_id` through `members.get_member` inside
  the grant's `family_id` and checks `public_api` plus its own domain flag; a foreign or
  pending person answers `absent("unknown_person")`. Operator tools never touch patient data.
- **New tool or route checklist:** route policy review row, limiter and `cost_admission`, file
  egress row, audit actions in `_SECURITY_ACTIONS`/`_FIXED_REASON_TEMPLATES`/`audit-writers.json`,
  conftest `_TABLES` for new tables, `RETENTION_RULES`, backup/archive exclusions, the demo
  write-deny sweep, and the AI assistant guide (`devdocs/docs/how-to/integrating/connect-an-ai-assistant.md`).
