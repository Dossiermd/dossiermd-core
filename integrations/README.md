# Platform plugins

Plugins that let a **third-party home/automation platform** read from (and write to) a
DossierMD family over the public developer API (`/api/v1`).

Do not confuse these with the app's own **Integrations** page (`app/services/
integration_registry.py`): that is *inbound* health-data connectors (Withings, Oura,
Fitbit, Dexcom, LibreView, Health Connect…) which DossierMD itself pulls or receives.
What lives here is the other direction — a plugin that runs on someone else's platform
and treats DossierMD as the system of record.

| Plugin | Status | Path |
|---|---|---|
| Home Assistant | built | [`home-assistant/`](home-assistant/) |
| Homey | planned | — |
| MCP bridge (AI assistants) | built | [`mcp/`](mcp/) — not a platform plugin: it relays to the MCP endpoints, not `/api/v1`, so the contract below does not apply; see [Public API and MCP](../devdocs/docs/explanation/architecture/public-api-and-mcp.md) |

## The contract these share

Every plugin here is a client of the **public developer API** and nothing else. That is
what keeps them cheap to write and safe to ship:

- **Auth is a personal access token** (`Authorization: Bearer dmk_…`) the user mints in
  the app under Settings → Advanced → Developer, with a current-password prompt (and a code when two-factor is on). The token carries the family binding, the scopes
  and the role ceiling, all resolved server-side. A plugin never handles a password, a
  key, or a family id.
- **Show only what the token was granted.** Query `GET /api/v1/whoami` for the scope
  list and hide the surfaces the key cannot serve, rather than offering controls that
  fail when used.
- **Poll `GET /api/v1/measurements/latest`, not `GET /api/v1/measurements`.** It returns
  the newest reading of every active series in one request. A windowed read re-decrypts
  a dense series' whole history on every poll, and a most-recent-N read is swamped by the
  densest series — a CGM buries a monthly weigh-in.
- **Respect the rate limit.** 60 requests/minute and 5000/day per key by default; every
  response carries `X-RateLimit-*`, and a 429 carries `Retry-After`. Back off rather
  than retrying tightly.
- **Send `Idempotency-Key` on writes.** Automations re-fire; a retried push must not
  double-log. Derive the key from the reading so a genuine second reading still lands.
- **Tier-2 is filtered server-side.** Records and medications marked "Keep private" never
  cross the API. A plugin must not try to work around that.
- **Distinguish 401 from 403.** 401 means the token is dead (re-auth); 403 means it is
  valid but narrowly scoped (skip that domain and carry on).

Reference: [Public API and MCP](../devdocs/docs/explanation/architecture/public-api-and-mcp.md)
(design), [`openapi.json`](../openapi.json) at the repository root (the contract; a server serves
no interactive docs page), `examples/api/` (copy-paste scripts).
