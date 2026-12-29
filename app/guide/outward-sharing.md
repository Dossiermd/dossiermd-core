# Architecture: device-sealed outward sharing

ADR-0061 (Accepted); security summary in `SECURITY.md` → "Device-sealed
outward sharing". A recipient carries no vault grant, so doctor links,
document/collection links, scheduled runs and emergency snapshots are assembled during a member's
grant-carrying request, SEALED ON THE DEVICE, and stored as ciphertext. There is no other kind of
link.

- **Models** (`app/models/outward.py`): `OutwardBlob` (state
  reserved → ready → released/deleted, 10-minute lease, `flags`, `as_of`, `include_private`,
  `owner_id` = link/run/grant; bytes in the DB column or offloaded at `outward/{family}/{id}.dmos`),
  `OutwardSource` (the Tier-0 manifest: `SourceRef`s, one row per measurement SERIES, the
  `empty_manifest` marker, the subject), `ReportScheduleRun`, `EmergencySnapshot`. New columns:
  `blob_id`/`auth_salt`/`auth_verifier`/`activated_at` on both link tables;
  `kdf_salt`/`auth_verifier`/`wrapped_schedule_key`/`not_prepared_since` on
  `report_schedules`; `key_epoch`/`epoch_released`/`wrapped_emergency_key` on
  `break_glass_grants` (plus `sealed_approval`) (whose existing `wrapped_share_a`/`wrapped_share_b` hold the v4/v5
  shares). All four tables are excluded from backup and the
  portable archive with written reasons; erasure retires them in `cancel_subject_report_egress`.
- **Share B in the recovery service** goes when it can no longer be needed: at once after a decline,
  and otherwise by the daily `end_finished_emergency_holds` job, which asks the service what it
  still keeps and ends every hold whose request isn't waiting and whose released link can't be
  replaced any more. So a path that ends access needs no call of its own. A decline is final for that
  Share B; an ended request is not, and may be made again. The emailed link declines a released
  request too: the contact keeps the link they have, but can't replace it.
- **Services:** `app/security/outward_seal.py` (the `DMOS` v1 envelope, password KDF, CEK with the
  flags byte in `info`, the family-key wraps, emergency shares; the server uses only
  `parse_header` and `verify_auth`, the rest is reference + fixture generator
  `scripts/gen_outward_sharing_vectors.py`); `app/services/outward_manifest.py` (`collect_manifest`
  contextvar that `assemble_report` fills); `app/services/outward.py` (reserve, upload checks,
  `manifest_eligible` view-time check, `retire_*` + `sweep_outward` cron `outward_sweep`,
  `pending_work`, `sealed_auth_gate`); `report_schedule.prepared_run`/`_record_not_prepared` (never
  mail an unprepared run; notify, retry 72 h, skip); `breakglass.apply_emergency_keys`,
  `_release_sealed`, `_move_snapshot_to_release` (MOVE, never copy), `reissue_sealed_release`.
  Hooks: `private_egress.retire_source_egress`, the lab/supplement delete paths
  (`retire_sealed_for_sources`) and measurement edits/deletes (`retire_sealed_for_series`).
- **Endpoints** (`app/api/outward.py`, under `/families/{fid}`): `members/{mid}/report-links/prepare`,
  `documents/{id}/share-links/prepare`, `collections/{id}/share-links/prepare`,
  `PUT outward-blobs/{blob_id}`, `report-links/{id}/activate`, `share-links/{id}/activate`
  (`SealedLinkActivate`: auth salt + verifier only, NO email fields), `GET outward/pending`,
  `report-schedules/{sid}/runs/prepare` + `…/runs/{run_id}/activate`,
  `breakglass/grants/{gid}/snapshot/prepare` + `…/snapshot/activate`. Elsewhere: schedule
  PATCH takes `sealed_keys` (`app/api/reports.py`; create refuses them, since their AAD binds the
  schedule id, so a sealed schedule is created password-required); grant create/PATCH take
  `emergency_keys`;
  `GET /families/{fid}/break-glass-contacts/{cid}/key` (`app/api/breakglass.py`). **Approval:**
  `EmergencyKeys.approval` (required, b64u, ≤ 1,024 bytes, same slot as the emergency
  key) is the device-sealed record of the settings a person approved (AAD
  `dm-outward-eapproval-v1|{family_id}|{grant_id}`; JSON `{"v":1,"seq":N,…}`;
  `seal_approval`/`approval_json` are the reference). The server stores it in `sealed_approval` with the epoch, never opens it, clears it
  in `clear_emergency_keys` and the recovery registry, and returns it as
  `BreakGlassGrantOut.sealed_approval` to the owner family only (`_grant_out(owner_side=False)`
  for the grantee's list). `BreakGlassGrantOut.can_set_keys` is true only when the CALLER is the
  grant's creator (never names the creator; false on the grantee side), so clients offer Review
  only to the login that may send keys. Devices check a grant against it (twin `checkEmergencyApproval`) and
  show `safety_code` before making keys; fixture blocks `safety_code`/`approval`. Release returns
  `EmergencyReleaseOut`. Public: `POST /capabilities/report/sealed` and `/capabilities/document/sealed`
  (`app/api/capabilities.py`; `x-share-auth`; octet-stream, attachment, no-store); the meta routes
  add `as_of`/`kdf`/`needs_link_key`. Prepare = mint authority minus step-up for
  runs/snapshots; snapshots are owner/admin, a private grant's only its creator. A prepare grant
  carrying `DK_Private` is 400 `grant_scope_too_wide` unless it is a private snapshot. Hub-scoped
  sealed links are 409 `sealed_hub_unavailable`.
- **Clients:** web `lib/outwardSeal.ts` (crypto twin), `lib/outwardSharing.ts` (copy twin),
  `lib/outwardFlows.ts`, `lib/outwardOpen.ts`, `lib/outwardKdf.ts` + `workers/outwardKdfWorker.ts`,
  `lib/useOutwardRefresh.ts`; Android `security/OutwardSeal.kt`, `data/OutwardShares.kt`,
  `ui/OutwardSharing.kt` (pending work from `MainViewModel.refreshOutwardPending` and the reminder
  worker); iOS `Security/OutwardSeal.swift`, `Security/OutwardScope.swift`, `Data/OutwardShares.swift`,
  `UI/OutwardSharing.swift` (foreground only). One fixture: `tests/fixtures/outward_sharing_v1.json`.
  Tests: `tests/test_outward_{seal,links,schedules,emergency,migration}.py`,
  `tests/test_tno_outward_reports.py`.
