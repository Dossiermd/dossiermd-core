# admin/ — operator console (CLAUDE.md)

A standalone, lean Vite/React/TS/Tailwind app (dev port **7402**) for site OPERATORS —
a SEPARATE app with a SEPARATE auth realm (`admin_users` table + the JWT
`realm="admin"` claim; a patient credential and an operator credential share no table,
no token, no code path). Site administration never lives in the patient
web/Android/iOS apps, and the patient parity rule does not apply here — admin parity
is "the console stays in sync with the admin API". Backend realm + endpoint detail:
`app/CLAUDE.md` → "Architecture: admin console & feature flags".

- Server types come from `src/lib/schema.ts`, which reads the web app's generated
  `web/src/lib/api.gen.ts` (types only, so nothing of the web app is bundled).
- Pages: Feature flags (CRUD + allow/deny targeting; `integration_*` keys are filtered
  out — the Integrations page is their one home), Integrations, Data sources
  (food/code/DSLD ingestion + AI-assistant settings), Email in (counts, times and fixed codes only,
  never an address or content; warns with the fix when ClamAV fails its limits check), the patient/operator directories (super admins also see families without an owner there and can make a member the owner) +
  global audit log, and Your account (every role: own password and passkeys). Hosted builds add their own pages through the extension registry (below).
- **Hosted pages (two-repository split, ADR-0063).** Pages that only the hosted service offers are not part
  of this app's source; they reach the console only through the `#extension/admin` import. It
  resolves to `<DM_CLIENT_EXTENSION>/admin/index.ts` when `DM_CLIENT_EXTENSION` names an extension
  root (as in `web/CLAUDE.md`) and to `src/ee-stub/` (registers nothing) otherwise;
  `DM_EDITION=community` forces the stub (`npm run build:community`, and `DM_EDITION=community npm test`). The registry
  exports `eeAdmin` (`src/lib/eeRegistry.ts`): `nav` entries (each slots in `after` a core entry),
  `routes` (a path absent from the registry falls through to the dashboard) and `securityTabs`
  (appended after Response, each with an optional `useCount` badge hook). Nothing under `src/`
  imports an extension's files by path: `src/ee-stub/eeStub.test.tsx` checks it, and the
  community edition's routes and navigation.
- **Security** (`src/pages/SecurityPage.tsx`, route `/security/*`, nav `Security`, `admin` and
  above): the operator page of security operations. Backend, rules and invariants:
  `app/CLAUDE.md` → "Architecture: security operations". Five tabs live in the URL, one panel
  mounted at a time, all under `src/pages/security/`:
  - `OverviewTab`: needs-attention list, open counts, trends, posture checks. `/security` lands on
    Alerts when any alert is `open`, else here, so a console with only acknowledged alerts lands
    here. A failed read says it failed and never reads as the all-clear.
  - `AlertsTab` + `AlertDrawer`: the queue and one alert's evidence, runbook, ATT&CK link and
    entity panel. `TransitionDialog` does acknowledge, assign, close and reopen.
  - `ActivityTab`: aggregates and the events explorer of non-personal fields.
  - `DetectionTab` + `MuteDialog`: rules, threat feeds, and sensors with what each cannot see.
  - `ResponseTab`: active blocks, response history, `BlockDialog`.
  - One flow each: `EntityLookup` (button + `EntityLookupDialog` + `EntityPanel` in a `Drawer`)
    mounts on Alerts and Response. `EntityPanel` owns the response actions for the entity on
    screen (`SecureAccountDialog`, `RevokeTokenDialog`, `BlockDialog`), so every path into it can
    contain. With no alert it hides the reveal-email button, because that route needs an alert.
  - Shared pieces in `src/components/`: `Tabs` (tablist only; `SecurityPage` owns the tabpanel and
    sets `aria-controls`, because `Tabs` has no seam for it), `Drawer`, `DataTable` (ignores a click
    from a nested control, so rows can hold buttons), `LineChart` (titled axes, text alternative;
    every chart here needs both), and `SecopsHealthBanner`, mounted once in `AdminShell` between the
    header and `main` on every page.
  - `src/lib/`: `secopsApi.ts` is the client, `secopsTypes.ts` the DTO names, and
    `secopsLabels.ts` the labels, tones, `formatUtc`/`formatLocal` and `refusalMessage`. Read a
    refusal through `refusalMessage`, never `REFUSAL_COPY` directly: the shared admission refusals
    are a sentence on 429 and a dict on 503.
  - Rules the page depends on. Every verdict is the server's: never derive sensor or tick state
    from the browser clock, and a failed health read says unknown, never green (a Redis outage and
    an unreachable API look the same here). Times show UTC with seconds first, local second.
    `shadow_fires_24h` and `fires_30d` are lower bounds, so the page says "at least". The banner
    stops polling after 5 minutes without input, because a poll can refresh the session and renew
    its idle deadline, and it does not notice the switch turning on until reload. Every console
    poll (the banner, Observability, and any extension page that polls) goes through `src/lib/usePresencePoll.ts` for that
    reason — never a bare `setInterval` that calls the API.
  - `useStepUp()` with purpose `security_response` guards blocks and lifts, securing an account,
    revoking a token, lookups, mutes, closing a high or critical alert, and reopening an alert on a
    panel entity. Acknowledge, assign and closing a low or medium alert take no receipt, so
    `TransitionDialog` calls them directly. A cancel after the action is out waits for that action's
    answer. Refusal states are real states: a suppressed or resolved alert skips the entity read and
    shows a neutral note, and an alert that moved after loading renders the 404
    `entity_not_reachable` as a refusal.
  - Network keys come only from an entity panel of the same level. A key does not carry across
    `network` and `coarse`: a key from the wrong level makes a live row that refuses nobody.
  - Entity mutes start from the Detection tab only, and `summary` rows offer none.
- **Recent errors** (`components/RecentErrors.tsx`, `lib/bugReport.ts`) turns a server error into a report for the
  public bug form. The person sees every word before it leaves. Never add a field that could hold a URL, an error
  message, an address or anything about a person (`app/observability/recent_errors.py` keeps none).
- The console consumes `@dossiermd/shared` (today only `brand/BrandMark`, its logo): build
  `shared` first (`npm run build:admin` at the root does; CI and the release build have
  the step) and never hoist the workspaces — see `shared/CLAUDE.md`.
