# Architecture: extension points

`app/extensions.py` is how a separately installed package adds to the server (ADR-0063). The
loader imports ONLY the modules named in `DM_EXTENSIONS` (comma-separated, default empty) and
never looks for installed packages, because whatever it imports runs beside the master key. Each
named module defines `EXTENSION`, an `Extension`, built for `EXTENSION_API_VERSION`; any other
version, a name that cannot be imported and a flag key the core already has all stop start-up
(`ExtensionError`). **Bump `EXTENSION_API_VERSION` whenever an extension point changes shape.**

Extension points so far, each empty with no extension: model modules (imported at the end of
`app/models/__init__.py`), routers (`app/api/__init__.py`, before the wildcard routes), worker
functions and crons (`app/worker/main.py`, wrapped by the worker's `instrument`), a settings check
run inside `validate_for_production`, feature flags appended to `KNOWN_FLAGS`, on-demand OCR
capacity (`ocr_burst`, used by `documents.vision_read`), an `ErasureParticipant` (family-cut
effects, the two-family bridge sweep and its table names, the login sweep, and handlers for outbox
side-effect kinds), retention rules merged into `RETENTION_RULES` (a rule may carry `clock_expr`),
tables left out of the encrypted backup and the portable archive, openers for mailed-link
capabilities (`capability_openers`: purpose to opener; a purpose with none answers the uniform 404),
and whole-database restore policies merged into `recovery/registry.py` `TABLE_POLICIES`. Also: the
security-monitoring database decoy (`Decoys`: the collector, the flusher, the engine tick and the `db.decoy_credential` detector
ask `extensions.decoys()`; none means no decoy row and no decoy match. Its `table` is the only place
the decoy table is named: the DB sensors watch it and the regional backup's `pg_dump` leaves its
rows out, and the core names no decoy table, model or migration) and agent triage
(`OperatorAgent`: called when an operator's sessions are revoked, in the secops login scrub and in
the secops prune). A registry entry for a key
the core already has stops start-up. An outbox side-effect kind with no handler loaded fails and
is retried, never completed: the kind names stay in the core's `SIDE_EFFECT_KINDS`.

The API and the worker log the loaded set at start-up. An extension's top-level module may import
`app.extensions` and nothing else from `app` (it is imported while `app.models` is still loading);
everything else comes from callables that run later. Nothing under `app/` imports an extension
by name. The stand-in `tests/fixtures/sample_extension/` uses every extension point and
`tests/test_extensions.py` runs it: extend both when you add an extension point.

**The hosted edition is one more extension**, kept outside this tree. The hosted image and test
configuration name it in `DM_EXTENSIONS`; run the suite with `DM_EXTENSIONS=` (empty) for the core
alone. The source-scanning gates (`test_audit_callsites.py`, `test_form_write_inventory.py`,
`test_security_foundation_workflow.py`, `test_export_recent_auth.py`, `test_mcp_realm_guard.py`)
read every extension's sources as well as `app/`. The reviewed route policy lives once, in
`tests/snapshots/route-policy-review.json`: the types and checks are in `scripts/route_policy.py`,
the tests load the review through `scripts/generate_route_policy.py`, and none of it ships in the
server. `route-policy.json` beside it is the generated inventory: how each route is registered
(order, middleware, dependencies, direct calls, cost evidence). An extension keeps the review,
sealed baseline, debt ledger and inventory of its own routes in `route_policy_review/` in its
package, so no file under `app/` names an extension package and the core's files describe only core
routes. The reviewed limiters are in `scripts/limiter_policy.py`; an extension's own are in its
`limiter_policy` module (`limiters(settings)`, and `CAPABILITY_ADAPTERS` for the handlers it mounts
under /capabilities). Run the check with
`DM_EXTENSIONS` empty and with the hosted extension: both must pass.

**The public demo is in the hosted extension.** The core reaches it through four extension points:
`demo_enabled()` (the demo-family key check in `app/security/boundary.py`), `demo_user_resolver()`
(`POST /auth/demo-session` and `GET /instance-info`, both still declared in the core, answer "not
available" and false without it), `run_queue_ready(pool)` (start-up work once the job queue is
reachable: the demo's auto-seed) and `extension_cli_commands()` (commands added to
`python -m app.cli`). The `is_demo` column, the read-only refusal in `app/deps.py` and the demo
exclusions in core services stay.
The source-scanning security gates walk the extensions too (`tests/source_roots.py`): use
`python_sources()` in a new gate instead of globbing `app/`.
**An extension's tables must not outlive it unnoticed** (`app/services/extension_guard.py`). Each
start records in `instance_settings` (`extension_tables_v1`) the tables mapped by every loaded
extension's `model_modules`. When a recorded extension is not loaded and one of its tables still
exists, the API, the worker, the daily retention sweep and the `erase`, `erase-closed-accounts`,
`restore` and `reapply-erasures` commands refuse in production and warn elsewhere, because erasure and retention
would skip those tables and report success. `python -m app.cli purge-extension --name <module>`
(typed phrase, one `extension_purge` audit row) drops them on an instance that will not load the
extension again; it never drops a core table. Pinned by `tests/test_extension_guard.py` (one
test per entry point). An erasure side effect whose kind no loaded extension handles is never
completed: it logs an error, retries and goes stuck (`tests/test_erasure_outbox.py`).

**An extension migrates its own tables** (`app/extension_migrations.py`).
`Extension.migrations` names an Alembic script directory and a version table
`alembic_version_<suffix>`; `upgrade_extensions()` runs every loaded chain after the core's, at API
start-up (`DM_AUTO_CREATE_SCHEMA`) and in `python -m app.cli migrate`. An extension's baseline
creates its missing tables and never drops one. A change to an extension's table is a revision in
that extension's chain, not in `migrations/`.
Every deploy and CI step runs `python -m app.cli migrate`. The core chain starts at
`0001_core_baseline`, built from the core alone; there is no upgrade path from a database
made by the pre-split chain, which is dropped and recreated. Pinned by `tests/test_extension_migrations.py`.

**A moved route keeps its reviewed policy.** A route that moves into an extension moves its
review row to that extension's `route_policy_review/route-policy-review.json`. Sealed baselines
and debt ledgers are not edited for a move: list old name to new name in the extension's
`route_policy_review/route-policy-moved-handlers.json` (checked by the extension's own seal
test), then run `scripts/generate_route_policy.py --write`.
