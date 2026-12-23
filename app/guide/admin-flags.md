# Architecture: admin console & feature flags

**The operator console is a SEPARATE app with a SEPARATE auth realm.** Site
administration does NOT live in the patient web SPA or the Android app — it is a
standalone frontend (`admin/`, a lean Vite/React/TS/Tailwind app, dev port **7402**)
that talks only to the API and authenticates against its own credential store. This
is deliberate defence-in-depth: a patient credential and an operator credential
share no table, no token, and no code path.

- **`app/models/admin_user.py`** — `AdminUser` (separate from patient `User`):
  email, password_hash (Argon2id), `display_name`, `role` (`AdminRole`:
  `super_admin > admin > support`, stored `native_enum=False`), `is_active`,
  `token_version`, `last_login_at`. `ADMIN_ROLE_RANK` orders the roles.
- **Token realm** (`app/security/tokens.py`): every JWT now carries a `realm` claim
  (`"user"` default, or `"admin"`). `decode_token(expected_realm=…)` rejects a
  mismatch, so an admin token can never authenticate a patient request and vice
  versa — on top of the separate tables. Patient `get_current_user` expects
  `"user"`; admin `get_current_admin` expects `"admin"`.
- **`app/api/admin_auth.py`** — `/admin/auth/login` · `/refresh` · `/me` (admin
  realm, rate-limited, audited as `ActorType.admin`).
- **`app/deps.py`** — `get_current_admin` / `require_admin` (any active operator,
  for reads) / `require_admin_role(AdminRole.admin|super_admin)` (factory, for
  writes / operator management). `CurrentAdmin` carries the `AdminUser`.
- **`app/api/admin.py`** — re-gated to the admin realm: instance stats, the
  **patient**-user directory (activate/deactivate only; site-admin is no longer
  granted here), the **operator** directory (`/admin/admins` CRUD, super_admin
  only, can't remove the last super_admin or lock yourself out), the **feature-flag
  registry** (`/admin/feature-flags` CRUD), and the food/code ingestion controls +
  global audit log (now resolves `ActorType.admin` actor names too).
- **Bootstrap**: `python -m app.cli create-admin --email … --enrollment-file …`
  (`app/operator_cli.py`; prompt or private `--password-file`) creates the FIRST operator once
  and writes a one-use passkey enrollment code to a new 0600 file; later operators need
  `--offline-recovery --reason-code operator_recovery --role ROLE`. The same flags on an
  existing email reset the password only: the stored role, name and active state stay unless
  `--role` / `--name` / `--activate` are passed. `issue-admin-enrollment` and
  `reset-admin-factor` mint codes for a factorless / lost-passkey operator. There is no env
  bootstrap. Sign-in is password -> UV passkey (`POST /admin/auth/factor/complete`, the only
  issuer, `admin_factors.complete_operator_signin`); admin access is always session-bound
  with `AdminSessionAssurance`.
- **An operator's own credentials** (`app/services/admin_account.py`, `POST /admin/auth/password`,
  `/admin/auth/passkeys…`, console page Your account): each change spends its own step-up purpose
  (`own_password`, `own_passkey_add`, `own_passkey_remove`; any role, own account only), writes an
  `admin_account_update` audit row and a security notice, and is emailed. A password change and a
  removal revoke every session; a removal is confirmed with a different passkey and never takes the
  last one. A **phone** (the operator app, ADR-0084; `app/services/admin_phones.py`,
  `/admin/auth/phone…`) is an `AdminWebauthnCredential` of kind `phone`: paired with a one-use code
  (`own_phone_add`) plus the password, it signs in with its key, and with the password again after
  30 days or a password change. `admin_factors._may_answer` decides which kind a challenge takes;
  `PHONE_KEY_PURPOSES` / `PHONE_REFUSED_PURPOSES` decide what a phone's session may confirm, and a
  new step-up purpose needs the password there unless you list it. The QR text is a twin of the
  app's parser (`admin/src/lib/phonePairing.ts`, `tests/fixtures/operator_pairing_v1.json`).
  `PATCH /admin/admins/{id}` refuses a password for the caller's own row.
- **Instance settings (operator-tunable config)**: `InstanceSetting` (`app/models/
  instance_setting.py`) is a tiny `key→JSON` KV for config that shouldn't
  need an env change + restart, read via `app/services/instance_settings.py` (resilient: missing
  table/row → defaults). First use: the **assistant chat provider** — `GET/PUT /admin/ai-settings`
  (any operator reads; only `super_admin` writes; `extractive`|`openai` + base_url + model)
  is forwarded by `app/api/assistant.py`
  into each `ai/` `/chat` call as per-request overrides, so an operator switches provider/model
  live (the LLM **API key stays in the `ai/` service env — never stored in the DB or sent from the
  API**). The admin console surfaces it on **Data sources → AI assistant** (live health + provider
  toggle). Patients see read-only status via `GET /families/{id}/assistant/status` (web/Android
  show a "grounded excerpts / AI answers / service offline" line). Secrets never go in
  `instance_settings`.
  Chat checks the sidecar and any console-saved forwarding host with the shared fail-closed
  `app/services/ai_egress.py` classifier. External hosts require `DM_AI_EXTERNAL_ENABLED`
  and a host-only `rag_query` disclosure audit committed before sending context. Without
  a saved URL, chat preserves the sidecar's trusted deployment env defaults; its
  `DM_AI_CHAT_BASE_URL` must be internal unless external AI is enabled. PUT and the
  synthetic admin-role connection test validate http/https URLs with a valid IDNA hostname
  and no userinfo. PUT rejects external hosts with external AI disabled and audits the
  host; the console disables edits for
  non-super-admin operators and shows plain 422 explanations.

**Feature flags gate a feature across the whole stack — "all its arms".**
`app/models/feature_flag.py` (`FeatureFlag`: `key`, `description`, `default_enabled`,
`rules` JSON, `updated_by`) + `app/services/feature_flags.py` (the one evaluator).
A flag's resolution for a subject `(user_id, family_ids, country)`:

0. on a billing-enabled instance, a key in the family's **plan** `features_disabled`
   list → **off**, always (`plan_disabled_features` — forced into the resolved map even
   with no flag row; demo accounts exempt; see "Architecture: hosted-only features");
1. a **deny** match (by user id / family id / country) → **off**, always;
2. else if the **allow** side has any target → on **iff** the subject matches
   (allowlist mode);
3. else → `default_enabled`.

This maps to the product ask: **all users** (default on, no targets) / **a subset**
(allow users+families) / **a geolocated set** (allow countries). Country comes from
the user's **self-declared `User.country`** (ISO-3166 alpha-2, set in patient
Settings → Profile; PATCH `/me`) — no IP geolocation. (Profile also carries
`User.timezone`; the timezone + date/time-format-on-INPUT rendering rules live in
the root CLAUDE.md → "Binding client conventions".) `KNOWN_FLAGS` is the curated
registry of gateable features (exercise, nutrition, supplements, sleep, labs,
measurements, documents, connections, family_history, reports); the admin flag list
ensures these rows exist. **A feature with no flag row is treated as enabled** by
the clients (a flag only gates once a row exists), so a feature is never hidden by
accident.

**Six features are held back from launch and DO ship switched off**: `year_review`,
`genetics`, `insurance`, `screening`, `travel`, `treatments`. Their `KNOWN_FLAGS`
default is `False` **and** the migration baseline seeds the rows that make
that real — both halves are required, because the default alone is inert (nothing seeds
rows at startup; `ensure_known_flags` runs only when an operator opens the admin flags
page, which would otherwise flip them off retroactively for everyone). An operator
re-enables any of them from the admin console, globally or per user/family/country. If
you change one of those defaults, change the migration in the same unit of work.

- **Patient surface**: `GET /feature-flags` (`app/api/users.py`) returns the
  resolved `{key: bool}` map for the caller. `require_flag("key")` (`app/deps.py`)
  can 404 a feature's backend endpoint when off. Clients fetch the map once and gate
  the **nav + routes**: web `web/src/lib/featureFlags.tsx` (`useFeatureFlags` +
  `RequireFlag` route guard; nav filtered in `AppShell`); Android `Session.flag(key)`
  (loaded in `loadSession`, `Dest.flag` filters `navGroups` in `AppRoot`).
  These two are cross-platform twins — change both together. **Nav is grouped into labelled
  sections** (Track / Records / Schedule / Sharing / **Data** / System — Data = Integrations +
  Import data + Your data), plus a per-user **Favourites** group under the top block —
  starred condition hubs (`me.favorite_hubs`, synced like `hidden_features`; star via
  `FavoriteHubButton` on the hub page / hubs index) — web `NAV_GROUPS` in `AppShell.tsx`
  ↔ Android `navGroups` in `AppRoot.kt`; a section with all items flagged-off is hidden. Keep the
  two group lists in lockstep when adding a feature.
  - **User-hidden features (personal declutter, composed with operator flags).** On top of the
    operator gate, a patient can hide optional pages from their **own** nav (Settings → **Menu
    features**). `User.hidden_features` (JSON list, on `MeResponse`/`ProfileUpdate`,
    PATCHed via `/me`, synced across devices via the `profile` realtime event) holds the hidden keys;
    the clients show a feature **iff its operator flag resolves on AND its key isn't hidden**
    (`useFeatureFlags` composes `useOperatorFlag()` × `hidden_features`; Android `Session.flag`
    does `(featureFlags[key] ?: true) && key !in me.hidden_features`). Hiding is UI-only — it never
    gates the backend (`require_flag` ignores it), so the data/endpoints stay reachable. The
    hideable-feature registry (key→label→group) is a twin: `web/src/lib/features.ts` `HIDEABLE_FEATURES`
    ↔ Android `HIDEABLE_FEATURES` in `ui/AppRoot.kt` — keys must match the nav `flag` keys; keep them
    in sync when adding a gateable page.
- **Admin surface**: the `admin/` app's Feature flags page (CRUD + a targeting
  editor for allow/deny users/families/countries). Its server types
  (`Schemas[...]`) are the web app's generated file, `web/src/lib/api.gen.ts`.

When you add a new gateable feature: add its key to `KNOWN_FLAGS`, gate the nav +
route on **both** clients, and (optionally) `require_flag` the backend endpoint.

**Integrations reuse the flag engine — one admin page per registry.** External health
integrations (Withings/Oura/Fitbit/Dexcom OAuth, LibreView CGM, Health Connect, **Samsung Health**
(via the Health Connect bridge — `com.sec.android.app.shealth` is a HC writer, so its data rides
the same on-device HC sync + is `source_app`-attributed "Samsung Health"; Android `SamsungHealthCard`),
file import; WHOOP/Garmin/Apple Health registered as *planned*) are enabled/disabled — for all users, a
subset, or by country — through a **feature flag keyed `integration_<key>`**, reusing the
whole targeting engine (no new model/migration). `app/services/integration_registry.py` is the
ONE registry (`INTEGRATIONS` + `flag_key` + `ensure_integration_flags` + `integration_enabled_for`);
the admin console's **Integrations page** (`admin/src/pages/IntegrationsPage.tsx`, nav `/integrations`,
served by `GET /admin/integrations` + `PUT /admin/integrations/{key}` → the underlying flag) manages
it, and the **Feature flags page filters `integration_*` out** so there's one home. The patient
clients hide a disabled integration's card (web `IntegrationsPage` + Android `IntegrationsScreen`
gate each card on `integration_<key>`; prefix twin: `web/src/lib/integrations.ts` ↔
`admin/src/lib/integrations.ts` ↔ registry `FLAG_PREFIX`), and the **connect endpoints enforce it**
(`app/api/integrations.py` OAuth authorize/complete + LibreView connect → 404 when off, via
`integration_enabled_for`). The `configured` flag on `IntegrationAdminOut` surfaces whether the
operator's server-side prerequisites (OAuth client id/secret, `DM_LIBREVIEW_ENABLED`) are present —
distinct from the on/off flag. An available but unconfigured server-side OAuth integration
resolves off in `GET /feature-flags` via `integration_configured`, whatever its flag row says;
phone-only LibreView, platform sync, file import and planned integrations keep their existing
flag resolution. OAuth and LibreView configuration refusals
answer 404, never a session-ending 401/403. `beta` on `IntegrationAdminOut` (and on the patient `IntegrationOut`) is the registry's validation status, `IntegrationDef.beta`: derived on every read, never stored, never operator-editable; the console shows it as a generic Beta badge, and validating a provider flips the registry plus the web/Android/iOS `BETA_INTEGRATIONS` twins and its marketing-site card in one change. **Disabling hides the card + blocks NEW connects; already-connected
syncs keep flowing** (the generic batch/import paths aren't gated). Audited `integration_set`.

**Connection-status twin (patient clients).** `web/src/lib/integrations.ts`
`integrationStatus`/`integrationCallbackMessage`/`integrationSyncMessage`/`connectActionLabel`
↔ Android `ui/IntegrationsScreen.kt` ↔ iOS `Screens/IntegrationsScreen.swift` (same four names).
Every cloud connector is a direct pull, so the rules are shared: the status label is the row's
`status`, except that a vendor-retired row (`DISCONTINUED_STATUS`, the first branch, from the
Fitbit stop-gap) reads "Not syncing" with `canSync` false; nothing polls the Integrations
list (the generic settled poll stays for exports and break-glass), a manual sync reports its synchronous result ("Sync
failed." on `error`), and Connect/Reconnect is scoped to the selected member AND provider. The
wording differs by platform and is pinned per platform (web says "Synced" and an unnamed
"Reconnect"; Android/iOS say "Synced — N readings." and "Reconnect Polar") by
`web/src/lib/integrations.test.ts` ↔ `IntegrationStatusTest.kt` ↔ `IntegrationStatusTests.swift`.
Change all three together.
Beside it, `FITBIT_RETIRED_NOTE`/`retiredConnectNote` (same three files, from the Fitbit
stop-gap) replace the Fitbit connect action with a note; keep the string byte-identical.
