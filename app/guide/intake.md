# Architecture: health-history intake questionnaire

A curated, body-system-grouped intake questionnaire that captures a person's health history,
reached three ways over ONE shared wizard + ONE question set:
- **Local** — the account holder fills it for a person (authenticated); applies immediately.
- **Intake link** — send a no-account relative a capability link; they fill the same wizard on
  a public page; answers land in a **pending submission the owner reviews and approves** —
  never a blind write.
- **Invitation** — a relative who'll co-manage accepts the existing invite (becomes a login
  member) and is routed into the wizard for their own person.

- **`app/services/intake_catalog.py`** — the ONE Tier-0 question set (grouped: demographics,
  conditions as a common-issues checklist **by body system** reusing `condition_catalog`,
  medications, allergies, procedures, family history, immunizations, lifestyle + AUDIT-C
  (and FINDRISC where the catalog has it) screeners **by key** from `questionnaire_catalog`). Served at `GET .../intake-catalog` and,
  identically, to the public filler (reference content — never PHI). Clients render it
  **generically** — never hardcode questions. Twin wizard: web `components/IntakeWizard.tsx` ↔
  Android `ui/IntakeWizard.kt` (same groups, same one-shot `IntakeAnswers` payload).
- **`app/models/intake.py`** — `IntakeSubmission` (Tier-0 `status`/`source` + Tier-1
  `answers_ciphertext`, AAD `intake_submission:<id>`, tiering mirrors `Assessment`) and
  `IntakeLink` (capability: **token stored hashed** like share-links, Argon2id password
  default-on, expiry/revoke, binds `family_id`+`member_id`).
- **`app/services/intake.py`** — `apply_intake` is the ONE mapping from answers → the canonical
  creators (demographics→`FamilyMember`, conditions/procedures/immunizations/family-history→
  `records.create_record` incl. `is_hereditary`, meds→`Supplement kind=medication`, allergies→
  `create_record`, screener→assessment), idempotent via a status guard. Plus the link
  mint/resolve/consume helpers (hash-at-rest, password, expiry — mirrors `share_link.py`).
- **`app/api/intake.py`** — authenticated: `GET intake-catalog`; `POST members/{id}/
  intake-submissions` (local = apply-now, `require_family_member`); review `GET intake-submissions
  ?status=` requires current member+ under the family lock (viewers, including self,
  receive generic 404). Live list/apply/replay and archive intake use the shared dataset
  policy before answers are opened; pending person erasure is filtered before decrypt.
  `POST .../{id}/apply|reject` remains admin-only; link `POST/GET members/{id}/
  intake-links` + `DELETE intake-links/{id}` (`require_family_admin`).
  **Admission:** a link carries `max_uses` (mint 1..100,
  default 10; legacy links kept `greatest(10, use_count)`); an exhausted link
  (`use_count >= max_uses`) is the ordinary unavailable 404 on meta/form/submit and is replaced
  by minting a NEW link (no reset). A family holds at most `INTAKE_PENDING_CAP` = 100 pending
  submissions: `submit_intake_link` takes the family lock, then the link row `FOR UPDATE`,
  rechecks current authority/expiry/limit/password hash, probes ≤ 100 pending ids, charges the
  use and stores in ONE transaction (409 `intake_pending_limit`, nothing charged). Every pending
  producer and apply/reject serialize on that family lock (`load_reviewable_submission`). The
  review list `GET intake-submissions` is a D2 keyset page of `IntakeSubmissionSummaryOut`
  METADATA only (`member_id`/`status` filters, no answers, no decrypt); answers come only from
  `GET intake-submissions/{id}` (member+, 404 otherwise, 8 MiB preflight). New answers take
  `TaxonomySystem` for `code_system`; legacy answers normalise in memory at apply
  (`normalise_intake_answers_for_application`, 422 `intake_answers_unprocessable` rather than
  slicing), stored records through `records.normalise_record_code_system` (also in v2 restore
  validation and portable import). Apply/reject answer 404 to a non-admin.
- **The unauthenticated inbound WRITE** lives in `app/api/public.py` (`/capabilities/intake/*`
  meta+form+submit). **This is the only inbound-write public path** — treat it as essential
  security: the token is resolved by hash and binds `family_id`+`member_id` server-side (the
  caller supplies neither — no IDOR); password-gated + rate-limited + size-capped + `no-store` +
  PHI-blind errors; the submit encrypts through the boundary under `Principal.worker("intake-link")`
  and creates **only a PENDING submission** (it never applies to the live chart and never reads
  back existing PHI). `IntakeSubmission` rides the backup; `IntakeLink` is backup-excluded (a
  capability token); both are registered in the DEK-rotation registry (answers re-encrypt).
  Android has all surfaces EXCEPT the public fill page (browser-only — Android mints + shares
  the link).
