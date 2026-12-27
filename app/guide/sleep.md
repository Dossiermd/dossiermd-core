# Architecture: sleep (nightly log + sensor corroboration)

`app/models/sleep.py`, `app/api/sleep.py`, `app/services/sleep.py`. **ONE `SleepEntry` per
person per night.** Tier-0 is `night_of` (the date you WOKE UP — orderable/filterable
without a key, and exactly the day a morning reminder nudges, so `satisfied_sleep_days`
lines up) plus `source`/`source_app`; everything else — `sleep_start`, `sleep_end`, `duration_min`,
`duration_basis`, `legacy_duration_min`, `quality` 1–5, `awakenings`, `nocturia`,
`latency_min`, `journal`, `tz_offset_min`, `stages` — is one AES-GCM Tier-1 blob listed in `PAYLOAD_FIELDS` (**add a key there or the
portable archive silently drops it**; the mapper-walk drift tests in
`tests/test_scaling_backup.py` + `tests/test_viewer_emit.py` enforce it). Sensor-derived
sleep (a Health Connect / HealthKit `SleepSession`, stages included) and a self-reported
morning check-in share the row. The phones send a night ONLY here, never also as a custom
`sleep` reading.

**Cloud connector seam:** `app/services/connector_activity.py` writes through the canonical
sleep services. Night ownership requires `source=device` and `source_app` equal to the
provider label; a manual, phone-synced or other-source night wins. The internal-only Tier-1
`vendor_sha256` makes an identical replay "unchanged" (no write or invalidation); patient fields
(`journal`, `quality`, latency, awakenings, nocturia) survive vendor corrections. The seam reuses
one cipher per sync via `family_cipher_scope`; the fingerprint never reaches API/portable/viewer
output, while encrypted backup retains it.
**Deleted stays deleted:** both DELETE endpoints call `remember_deleted` under the family crypto
lock; for a connector-owned night or workout it writes a Tier-0 `ConnectorDeletion` (person,
provider, `night:<vendor's date>` or the `external_id`; never a medical value, never expired, kept
across reconnect). `drop_deleted` filters each pull before route requests and again under the lock.
Any new way to delete a night or workout must call `remember_deleted` too. Moving a synced night to
another date records its vendor date the same way and keeps it in `SleepEntry.synced_night_of`;
recreating the night (Undo) forgets the record. Undo, the portable archive and a move-out carry
`synced_night_of` so a recreated night stays moved; never infer it from the night's times, because
the web editor stores a corrected time in UTC. A synced workout has no Undo: create cannot restore
it whole. `log_sleep`
also refuses the phone's copy of a deleted synced night. The records are backed up and follow a
move-out and a claimed profile, but are not in the portable archive.
**Skipped rows withhold coverage:** a mapper reports malformed rows through `_note_skipped`, which
names the endpoint in `FetchResult.skipped`; a night or workout the canonical service refuses goes
in `FetchResult.rejected`. The sync stores the affected kinds in `Integration.coverage_withheld`
(server-only) and `device_precedence` accepts the phone's copy until a clean complete pull. That
pull restores only the period it read (`next_withheld`), so an older skipped row stays the phone's.
**A long outage leaves a hole:** a complete pull that could not reach back to the last one
(`next_withheld`) withholds the days between for good, so a phone re-import restores them.
A measurement without a value is no data, not a skip; an Oura night without a sleep total is a
skip, because the phone may have it. Never put a skip in `unavailable`: the clients read
that as "reconnect".
**One bad row costs only itself:** a mapper goes through `_map_rows`; only a wrong top-level shape
fails its endpoint. A pulled reading whose stored one can't be corrected safely (another unit, two
stored readings, a stored reading at that time that can't be read, a copy in another
family that was edited, is unreadable or is read-only) is counted in
`PulledCounts.conflicts`, stays as stored and never holds the cursor. A batch is refused, and the
cursor held, only when a retry can help: an incomplete dedup read, or a copy's family that can't be
opened now. A night or workout whose stored row can't be decrypted marks `<kind>:persist`.
**An unreadable stored row, by path:** an `overwrite` upload replaces the row it matches, readable or
not. It names that very reading and never compares or keeps what it replaces, so nothing more is lost
and the day can be read again. A sync leaves the row: a correction has to compare the old value and
carry its note. On a `tno_v3` family a custom series' exact name is only in the ciphertext, so an
unreadable one is never matched and the upload is stored beside it. Its `custom_metric` index keeps
the exact spelling (`_index_input` in `app/security/tno_metadata.py`), so two series that differ
only in case stay apart. A typed name takes the stored spelling before it is indexed, which needs
the keys: `custom_metric_names` opens one reading per index. A file import leaves out, and
reports, every file reading that unreadable stored data may already hold (`UnreadableStored`).

**Endpoints:** `POST` / `GET` / `PATCH` / `DELETE /families/{id}/sleep-entries`. `PATCH`
(`SleepEntryUpdate`, all-optional, no `member_id` — a night can't change person) is a
read-modify-write of the whole blob inside ONE `open_family_cipher` call, validated BEFORE
re-encrypting so a rejected edit leaves the stored ciphertext untouched. Editing exists
because the alternative — delete-and-recreate — destroys the night's encrypted note.

**`UNIQUE(member_id, night_of)`.** `POST` on a night already logged returns **409** with a
structured `detail` carrying `entry_id`, so the client offers "edit that night" instead of
creating a second row. Before this, a double-tapped Save or a wearable syncing a night the
user had typed in produced two rows that every average double-weighted, and "nights logged"
could exceed the window it was counted over. Naps would make this `(member_id, night_of,
seq)` (tracked as an issue).

**Validation and provenance live in one place** — `services/sleep.py` prepares creates,
merged PATCHes, sensor writes and archive imports. `duration_min` is supplied asleep time:
`device` for independently recorded totals, `reported` for explicit patient totals, `unknown`
otherwise. Bed/wake-only logs derive output-only `in_bed_min` from UTC instants, including
DST and non-whole-hour offsets, and leave asleep time unknown. New/changed totals must be
finite, positive, ≤1440 and no greater than a valid recorded span. Latency is compared with
the span, never subtracted from an asleep total. Unchanged historical fields survive note
edits; imported inconsistencies remain visible and are excluded from calculations.

**Legacy reads are conservative.** `sleep_payload_for_read` preserves an
unqualified old total in `legacy_duration_min`, with unknown basis and null asleep time.
Source labels alone never establish asleep provenance.

Client statistics use `web/src/lib/sleep.ts` ↔ Android `ui/SleepScreen.kt` ↔ iOS
`Screens/SleepScreen.swift`. Asleep means, debt, readiness and short-night factors use only
eligible totals. With none, Sleep shows **Time in bed — asleep time not recorded**, with
separate timed/eligible counts. Exact efficiency requires a device total and valid span;
quality/latency/awakenings remain independent. `holisticSleepQuality` carries coverage/partial.
There is no `/sleep/summary` or rollup path. Physician reports use the same eligibility core,
keep separate averages/counts before their recent-table cap, and share assembly across live,
print and public links. Offline reports use the client reducer. Tests: `tests/test_sleep.py`,
`tests/test_report_builder.py`, portability suites and native twin vectors.
