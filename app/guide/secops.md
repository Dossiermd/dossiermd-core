# Architecture: security operations

Design: ADR-0053. Called **secops** in code so it is never confused with the patient-facing
`app/services/security_alerts.py` or `auth_security_notices`. Security model: `SECURITY.md`
→ "Security operations". Console: `admin/CLAUDE.md`. Operator-only,
so web/Android/iOS parity and the archive-viewer rule do not apply. **`DM_SECOPS_ENABLED`
defaults to false**: off, `emit()` is a no-op. `.env.dev.example` sets it true for development,
never `docker-compose.yml`, which is also the self-hoster's file.

```
hook sites --emit()--> per-process collector --every 15 s--> secops_events (coalesced upsert)
audit_logs ----------- rediscovery (3 h lookback, no cursor) ------^
audit_logs(key_unwrap) rollup --> secops_unwrap_hourly             |  secops_tick (minute,
Postgres catalogs ---- DB sensors ---------------------------------+  single flight)
                                                                   v
                             secops_alerts --> secops_notify (own job) --> mail + signed webhook
tick --> off-host heartbeat        API _snapshot_loop --> dead-man if the tick stops
kms GET /tripwires --> tick --> exfil.family_key_request (an extension may add exfil.key_sweep)
kms GET /tripwires --> worker kms_alarm --> webhook (no store, ignores the switch)
audit_logs --> secops_audit_rules (own job, ignores the switch) --> owner mail, webhook, listed mailboxes
```

**Layout** (`app/services/secops/`, one service layer under the console and the CLI):

- Models: `app/models/secops.py` (`SecopsEvent`, `SecopsAlert`, `SecopsMute`, `SecopsBlock`,
  `SecopsUnwrapHourly`; the decoy table is a model of the extension). No `family_id`
  column, no foreign keys, no free-text column. Tick state, feed payloads and the DB baseline are
  `instance_settings` rows, one key per writer, read through `state.py` and never `get_setting`,
  which turns a failure into "no tick ever".
- Collection: `signals.py` (`SignalKind`, `SIGNALS`, `RouteClass`), `route_class.py`,
  `pseudonym.py`, `collector.py` (`emit`, `note_active`), `flusher.py`, `threat_ranges.py`,
  `feeds.py`, `db_sensors.py`, `kms_tripwires.py`, `rediscovery.py`, `sensors.py`.
- Detection: `rules.py` (`RULES`, the core's 17: 9 threshold, 8 custom, all live; an extension adds
  more through `Extension.secops_rules`/`secops_detectors`),
  `detectors/` (`threshold.py`, and `ato`, `exfil`, `database`, `insider`, `platform`),
  `engine.py`, `alerts.py`, `mutes.py`.
- Delivery: `notify.py`, `deadman.py`, `kms_alarm.py`. Response: `blocks.py` (`NetworkBlockMiddleware`),
  `response.py`, `entities.py`, `actors.py`. Always on: `audit_rules.py`. Reads: `queries.py`, `posture.py`, `views.py`.
  Upkeep: `prune.py`, `erasure.py` (`scrub_login`, called from the login sweep), `jobs.py`.
  Numbers: `constants.py`.
- Surfaces: `app/api/admin_secops.py` (`/admin/secops`, gates `secops_health_gate`,
  `secops_read_gate`, `secops_respond_gate`, `secops_transition_gate`, `secops_mute_gate`; closed
  limiters `admin.secops.read.user` and `admin.secops.respond.user`), `app/schemas/secops.py`,
  `app/secops_cli.py` (`python -m app.cli secops status | test-alert | block | unblock |
  secure-account | revoke-token | subject-report | after-restore`).

**Jobs** (`jobs.py`, registered unconditionally in `app/worker/main.py`, so each stops at the flag):
`secops_tick` and `secops_notify` every minute (`timeout=55`, `max_tries=1`), `secops_feeds` every
6 hours, `secops_prune` nightly at 04:05. Two are exceptions and run with the switch off:
`secops_audit_rules` (every minute, see Detection under account-takeover defences), and
`secops_prune`, which first runs `alerts.auto_resolve`, because the tick that normally does is stopped. The
flusher loop runs per process (API lifespan, worker `on_startup`, a synchronous flush at CLI exit).
The API's loop also refreshes blocks every 15 s, and every loop reloads feeds every 300 s.

**Tick order** (`engine.py`): flush, audit rediscovery, unwrap rollup, erased sweep, DB sensors
(with decoy seeding), key service, sensor readings, rules, settle DB and key service deltas,
close-out (mute expiry, promotion, auto-resolve), heartbeat, state. Each rule has its own session, `statement_timeout` and try/except.
Only the flush stage is guarded: any other stage failing aborts the tick loudly, so every rule
waits and the dead-man reports it, rather than stamping a healthy tick over a dead stage. Windows
end 30 s before now. A one-shot rule (threshold 1) widens back to the last evaluated window, up to
the 3-hour lookback, so evidence from a worker outage still fires; a counted rule keeps its fixed
window.

**Key service tripwires** (ADR-0053, `SECURITY.md` → "Keeping key service alarms visible").
`kms_tripwires.py` reads `GET /tripwires` with `read_report()`, which never raises and opens no
session, and `apply_report` turns it into `KmsDeltas` against `secops_kms_baseline`, the one
writer's row. The key rules fire from `context.kms`, never from a `secops_events` row, because
database write is the attacker this exists for; those rows serve Activity and the alert drawer. A
process starts from a known zero, unlike `pg_stat`, so a missing or malformed baseline re-alerts and
never rebaselines. `kms_alarm.py` is a second reader in the worker, started from
`on_startup`, never `_periodic`, so it ignores `DM_SECOPS_ENABLED`. Keep it off both stores at run
time, directly or through a helper: its point is that an attacker holding them cannot rewrite it,
though it still dies with the worker, which exits when Redis goes. Its cursor
stays in memory, advances only on a delivered post, and resets on a new `boot_id`. No identifier
goes in a kms or exec signal. `exec.unexpected` carries the closed `exec_guard.BinaryClass`, never a
path or argument; `runtime.unexpected` (the wider tripwire) carries the closed `exec_guard.Sign` and
`exec_guard.Detail`, never a host, path or module.

**`emit` rules (binding).**

- `emit()` does no I/O, never raises and takes only a short `threading.RLock`, because envelope code
  runs in worker threads. It is reentrant because the exec audit hook can emit on a thread already
  inside the lock, and a plain `Lock` would hang that launch. Keep it that way; a hook adds nothing
  else to the request path.
- Emit **after the commit**, so a rollback never counts. Skip demo accounts. A database or socket
  fault must not read as an attack: an outage is sensor state, not a signal.
- Pass `user_id` when the account exists, else `subject`; `_capture` keeps them apart, so they never
  share a row. `threat_match=False` is for `_emit_first_session` alone.
- Attrs are small closed values declared in `SIGNALS`; `_clean_attrs` drops anything else. Never add
  a free-text field, a route template, a path, an email, a raw IP or a family id in the clear.
- Hooks without a `Request` read the network from the `ContextVar` `AccessLogMiddleware` binds
  (`collector.bind_scope`). An `emit` in an endpoint body joins that route's `direct_calls`, so
  regenerate `tests/snapshots/route-policy.json` after moving one.
- Tor never produces a per-event tag. `user_id` and `subject_hash` never share a row. `/shared/*`
  never reaches `target_hash`. The detector never calls `open_family_cipher`.

**Add a signal kind.** Add it to `SignalKind` and `SIGNALS` (category, priority, retention, attrs),
call `emit(SignalKind.X, …)` at a real hook, and have a rule or `queries.BOARD_KINDS` read it. Add
it to `ActivityTab`'s Kind list. `tests/test_secops_drift.py` fails on a kind with no producer, one
nobody consumes, or a list that drifted. For an audit-sourced kind, name `audit.<action>` in a
rule's `kinds` (or `BOARD_AUDIT_KINDS`): `rediscovery_actions()` derives from those, so nothing else
registers it; put non-operator ones in `AUDIT_CATEGORIES`. A new `route_class` value also changes
`ck_secops_events_route_class`, which needs a migration.

**Add a rule.** Add a `Rule` to `RULES`: id, title, category, severity, ATT&CK id (in `ATTACK_IDS`),
entity type, shape, `description`, a `runbook` paragraph an operator can follow, and **mode**.
Anything that could be noisy starts `shadow`: it records and counts but never notifies. Promotion and
threshold changes are PRs. A threshold rule needs nothing more. A `custom` rule adds its id to its
category's `DETECTORS` map in `detectors/`, a function of `(session, rule, window, context)`
returning `Fire`s; read events through `detectors/common.py`, which honours the current `key_id`.
Set `unmutable` for anything an attacker would want silenced. In the category's rule test file add
`test_<suffix>_fires` and `test_<suffix>_near_miss`: `tests/test_secops_drift.py` requires both, and a
firing test must drive the real hook with `emit` banned. An audit-sourced rule uses `record_audit`
with the real writer's action and actor, then real rediscovery. Sequence logic orders on
`first_seen_at`, and events within 120 s cannot raise a critical. A network is known once a
`login.success` or `session.network_change` was seen on it, one definition for every account rule.

**Alert lifecycle.** One active row per `(rule_id, entity_type, entity_key)`; a re-fire adds to
`occurrences`. 25 new alerts per rule per tick and 500 active rows per rule, past which fires fold
into the rule's summary row. Only an operator's closure starts a cooldown or swallows a fire, and a
fire reopens only on evidence newer than `resolved_at`. Low and medium auto-resolve after 14 quiet
days; a suppressed high or critical does too, but open or acknowledged ones never do. Closing a
high or critical needs step-up; closing a critical data or database alert needs a
`breach_assessment`. Reopening an alert on a panel entity takes a step-up receipt, because those
alerts earn entity access. With the switch off the one mutation left is a `resolve`. `notify_state`
stays `pending` on a closed alert, so a closure cannot cancel off-host delivery.

**Touchpoints when secops changes.** `tests/conftest.py` `_TABLES`; `RETENTION_RULES`; the backup and
archive exclusions; `_SECURITY_ACTIONS`, `_FIXED_REASON_TEMPLATES` and
`tests/snapshots/audit-writers.json` per new action; the route policy review file, limiters and
`cost_admission` for a new route; `tests/pg_races.py` for a new Postgres node, because
`test_every_secops_pg_test_is_required_by_the_strict_lane` fails otherwise. Postgres tests declare
`secops_pg_clean`, never run under `-n`, and a `SKIPPED` line naming a secops file counts as a
failure. `app/services/secops/**` is under a cipher gate: never name a variable `boundary` there.
Corners cut are tracked as issues.
