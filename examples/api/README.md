# DossierMD API examples

Copy-paste starting points for the public developer API (`/api/v1`).

1. Create an API key in the web app (**Settings → Advanced → Developer**) or the Android or iOS app
   (**Settings → Advanced → API keys**). Creating one asks for your current password and, when two-factor
   is on, an authenticator or recovery code.
   (read-only is enough for the export example; the push example needs
   `measurements:write` — pick "Read & write" or a custom scope).
2. Export it, point the scripts at your server:

   ```bash
   export DOSSIERMD_URL="https://dossiermd.example.com"   # your server's URL
   export DOSSIERMD_API_KEY="dmk_..."                  # shown once at creation
   ```

- `quickstart.sh` — whoami, list the family roster, push one weight reading
  (with an `Idempotency-Key`, so re-running never double-logs).
- `export_measurements.py` — page a metric's readings into a CSV
  (stdlib only, Python 3.10+; no third-party dependencies).

For a ready-made integration rather than a script, see `integrations/` — the
**Home Assistant** plugin is built on these same endpoints.

The full contract is `openapi.json` at the repository root, and the developer documentation
(`devdocs/`) renders it as the HTTP API reference. A server does not serve an interactive docs
page.
Rate limits are per key — watch the `X-RateLimit-*` response headers and back off
on `429` (a `Retry-After` header says how long).

Licensed under the PolyForm Shield License 1.0.0
(https://polyformproject.org/licenses/shield/1.0.0).
Required Notice: Copyright 2026 DossierMD (https://github.com/Dossiermd/dossiermd-core)
