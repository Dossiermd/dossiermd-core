# integrations/ — platform plugins (CLAUDE.md)

## Platform plugins (`integrations/` — Home Assistant, Homey later)

**The inverse direction of the patient-integrations registry (`app/CLAUDE.md` → "Integrations reuse the flag engine").** `app/services/integration_registry.py`
is *inbound* connectors DossierMD pulls/receives (Withings, Oura, Health Connect…);
`integrations/` holds plugins that run on **someone else's platform** and treat DossierMD as the
system of record. **Home Assistant is built** (`integrations/home-assistant/`, with its own
README); **Homey is planned**. `integrations/README.md` is the shared contract — read it before
adding a second plugin.

The binding rule: **a plugin is a client of the public developer API (`/api/v1`) and nothing
else** — no direct DB/service access, no new auth path, no new trust model. It authenticates with
a user-minted PAT (`Authorization: Bearer dmk_…`), so the family binding, the scopes, the role
ceiling, Tier-2 filtering and the audit trail are all the ones the public API already
defines (`devdocs/docs/explanation/architecture/public-api-and-mcp.md`). Concretely: query `GET /api/v1/whoami` for the granted scopes and **hide surfaces the
key can't serve** (rather than offering controls that fail); poll
**`GET /api/v1/measurements/latest`**, never a windowed `GET /measurements` (see below); send
`Idempotency-Key` on writes (automations re-fire); back off on `429`; and treat **401 as a dead
token** (re-auth) but **403 as a narrowly-scoped one** (skip that domain, keep going).

**`GET /api/v1/measurements/latest`** (`app/api/v1/measurements.py` → `latest_per_series` in
`app/services/measurement.py`) is the polling primitive this exists for: the newest reading of
every active series, one entry per `(member, metric_type, custom_metric)`. Neither existing read
works for a timer-driven dashboard — a windowed read re-decrypts a dense series' whole history
every poll, and `?limit=N` is swamped by the densest series (a CGM buries a monthly weigh-in).
Series discovery is Tier-0 and cheap (DISTINCT over `measurement_daily_rollups`' identity
columns, unioned with a short raw-table window for un-backfilled instances), then one
`read_series(limit=1)` per series inside a **single** boundary open, capped at
`LATEST_SERIES_CAP`. Chunk-aware for free.

The Home Assistant plugin's **metric map is a twin of `MetricType`**: `custom_components/
dossiermd/const.py` `METRIC_SPECS` (label/device class/allowed units/icon per metric) is kept
**free of `homeassistant` imports** so `tests/test_home_assistant_integration.py` can import it
and fail when the backend enum gains a metric the plugin doesn't label. Add a `MetricType` value
→ add a `METRIC_SPECS` entry **and** the `services.yaml` selector option, in the same unit of
work. The web↔Android↔iOS parity rule does NOT apply here (this is a developer/integrator
surface, like the API itself).

## MCP bridge (`integrations/mcp/`)

The one exception to "a client of `/api/v1` and nothing else": `integrations/mcp/` holds the
client side of the two MCP servers (`app/CLAUDE.md` → "Architecture: MCP servers"; user guide
`devdocs/docs/how-to/integrating/connect-an-ai-assistant.md`). It still adds no auth path or trust model of its own — it is a thin client of an
endpoint that does all the checking.

- **`dossiermd_mcp_bridge.py`** — a stdlib-only, Python 3.9+ stdio ↔ HTTP relay for MCP clients that
  only start local programs (Claude Desktop). It reads one JSON-RPC message per line, POSTs it to
  `DOSSIERMD_MCP_URL` with `Authorization: Bearer $DOSSIERMD_MCP_TOKEN`, and writes one answer line
  (none for a notification or a 202). It holds no keys and no database, and exactly ONE credential
  (a patient `dmc_` token). Binding behaviour, each pinned by
  `integrations/mcp/tests/test_bridge.py` (local `http.server` fixture): refuses to start without
  both variables or with a non-https URL (http only to loopback); never follows a redirect (urllib
  would resend the Authorization header); a non-2xx JSON-RPC error body passes through with the
  request's id, anything else becomes a `-32000` error for that id (`http_status`, and
  `retry_after_seconds` on 429); a 401 is explained on stderr; a network failure or timeout
  (120 s) answers that id and the loop carries on; answers over 8 MiB are refused; the token never
  reaches stderr. **The filename and both env names are part of a contract**: the AI assistants
  page on every client prints a Claude Desktop config naming them (`claudeDesktopConfig` in the
  `aiAssistants` twin), so renaming any of them is a three-client change. Those tests are in
  pytest's `testpaths`, so every backend shard collects them; run them alone with
  `python -m pytest integrations/mcp/tests`.
