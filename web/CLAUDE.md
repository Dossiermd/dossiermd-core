# web/ — patient web SPA (CLAUDE.md)

The API's first client: React + TypeScript + Vite. The root CLAUDE.md's binding rules
(cross-platform parity, the twins list, contract codegen, the a11y / axis-label /
date-input conventions, security invariants) apply here. Domain feature architecture —
which models/endpoints power each page, and each feature's client components on all
three clients — lives in the guides in `app/guide/` (index in `app/CLAUDE.md`): read the
subject's guide before feature work. `src/components/ui/*` + `src/help/*` are thin re-export
shims onto `@dossiermd/shared`; build `shared` before this app and never hoist the
workspaces — see `shared/CLAUDE.md`.

**Hosted pages load through an extension slot (ADR-0063).** Pages and Settings cards that only
the hosted service offers are not part of this app's source. The app reaches them only through
the `#extension/web` import (`src/lib/eeRegistry.ts`): routes (`publicRoutes`, `shellRoutes`)
and component slots that are `null` in the community edition. `#extension/web` resolves to
`<DM_CLIENT_EXTENSION>/web/index.tsx` when `DM_CLIENT_EXTENSION` names an extension root
(`../shared/scripts/clientExtension.mjs`), else to `src/ee-stub/`. Unset is the community build
(build, vitest, Storybook); `DM_EDITION=community` forces the stub and `DM_EDITION=full` refuses
to build without an extension. `npm run typecheck`/`build` type-check with the extension's
`web/tsconfig.json` when it is set. Never import an extension's files by path: `src/ee-stub/eeStub.test.tsx` fails on it and checks the community
routes. A test that renders a slot mocks the extension import with a stand-in registry so it
reads the same in both editions. The plan card's billing part and upgrade offers
(`usePlanBilling`, `SettingsPlanCards`), the storage banner's upgrade link (`StorageUpgradeLink`),
plan picks and referral capture at sign-up (`signupPlan`, `signupReferral`) and the contact and
support links (`ContactLink`, `SupportLink`) are extension slots (`src/lib/eeRegistry.ts`); the
community build renders none of them.

**`web/src/lib/*` (and the pure components the viewer imports) are also the archive
viewer's code.** `viewer/` bundles them BY SOURCE (alias `@` → `../web/src`), so one
definition serves both the live app and the offline viewer inside every portable archive.
Two consequences bind every edit there: keep them **pure** — nothing viewer-reachable may
import `lib/api.ts`, `lib/prefs`, `providers/`, TanStack Query or a toast, or the viewer
build's module firewall fails — and **ANY** edit to them requires `npm run build:viewer`
plus committing `app/export/viewer_assets/` in the same unit of work (CI's `viewer` job
diffs the committed dist against a fresh build). See `viewer/CLAUDE.md`.

Account formatting lives in `src/lib/utils.ts` ↔ Android `ui/DateFormat.kt` ↔ iOS
`UI/DateFormat.swift`, tested against `tests/fixtures/account_format_v1.json`. AuthProvider
installs confirmed country, independent date/clock styles and timezone before user publication,
and clears on session replacement/teardown. Every component rendering dates/times uses the pure
`useFormatPreferences()` subscription (or receives a context-bearing formatter from a subscribed
parent); cached labels include the context in their dependencies. `legacyFormatPreferences.ts`
is an authenticated Settings import adapter, never a formatter/session dependency and never
viewer-reachable. Controlled and uncontrolled date/time inputs share `FormattedDateInput`, retain
ISO values/native accessibility and update their formatted descriptions without remounting.

## Web UI (`web/`)

React + TypeScript + Vite SPA — the API's first client. Stack: **Tailwind** with
CSS-variable theming (light/dark/system, `.dark` class, no-flash script in
`index.html`), **Radix UI** primitives (accessibility-first), **TanStack Query**
for server state, **React Router**. Talks to the API via `web/src/lib/api.ts`
(access token in memory only, refresh in an HttpOnly cookie via `lib/browserSession.ts`,
auto-refresh on 401). Build it the same way you
ship backend slices: `npm run build` typechecks (strict) before bundling.

- `providers/` — `ThemeProvider`, `AuthProvider` (holds `/me`), `UnitProvider`
  (the API is unit-scoped; the active unit drives every page).
- `components/ui/` — shadcn-style primitives (button, input, dialog, switch,
  tabs, disclosure, …). `Disclosure` is the **progressive-disclosure** building
  block: simple form by default, "Advanced" options collapsed.
- Pages: Login/Register (register surfaces the recovery code in plain language —
  never says "DEK"), Home, People & tree, Family history, Connections,
  Settings (theme + auto-share policy + account closure).
- **Global search** (`GlobalSearch` in the `AppShell` header ↔ Android `SearchScreen`):
  debounced `GET /families/{id}/search` (`app/api/search.py`). Tier-0 names matched in SQL
  (people, document + **scan-collection** names, lab panel types, meal presets, workout
  routines, custom-metric names); Tier-1 names decrypted through ONE bounded boundary open
  (record titles, supplement/**food**/**workout session+exercise** names, **event** titles).
  Result `kind` ∈ member/document/record/lab_panel/supplement/food/workout/event/measurement;
  clients map kind→icon+route. **Deliberately NOT searched**: global reference catalogs
  (food/exercise/supplement libraries — would flood) and Tier-1 lab panel display-names
  (panel_type already covers labs). When you add a user-named entity, add it here + both
  clients' kind maps. Perf: bounded per-type scan (encrypted-content search is O(rows); a
  real index is the scale path, tracked as an issue). **Sharing & access dashboard**
  (`SharingAccessCard` in Settings ↔ Android `SharingAccessCard`): lists every active
  outbound grant from `GET /families/{id}/shares/overview` (document/report links,
  connections, shared records) with one-tap revoke — the single place to review/kill
  external access. An accepted connection row opens the same `DisconnectDialog` as the
  Connections page (keep/remove their people and the revoke-records switch, chosen separately);
  a request that was never accepted (status read from the Connections list) gets the dialog's
  plain confirm: cancel one this family sent, decline one it received.
- **Home** (`pages/HomePage.tsx`, route `/`) is the one overview page; it replaced Me, What
  changed (`/digest`) and the Dashboard, and both old routes redirect to `/`. A dark band (the
  app's own `.dark` tokens scoped to that subtree) leads with the one-line answer
  (`lib/home.ts` `homeAnswer`), today's doses (`components/home/TodayDoses`, which logs through
  `QuickDoseDialog`, and whose due rows open `SupplementReminderDialog`) and the family timeline (`components/home/NowLine` over
  `lib/homeTimeline.ts`, which replays the signal sweep day by day to find when each finding
  began). Below it, "Behind you" (What needs you via `SignalList`, `WhatChanged`, Waiting on you)
  and "Now & ahead" (`ComingUpCard`, `MeasurementSparklines variant="panel"`); every card under the
  band is the one `components/home/HomeCard` shell (serif title, count, caption). It degrades on purpose: a
  one-person record gets lanes by kind of record, fewer than 3 markers become one sentence, a
  new account gets the first-steps list (`components/home/FirstStepsCard`), and a failed read never lets any part of the page say
  "nothing needs you". **Web-only**: Android/iOS keep their old screens (tracked as an issue).
- **Help center** (`web/src/pages/HelpCenter.tsx` + `web/src/help/`) — a scalable,
  searchable docs system that replaced the single-page `DocsPage`. **One component,
  two chromes:** logged-in it renders *inside* `AppShell` (which gained an optional
  `children` prop) so help feels integrated, not a separate site; logged-out it
  renders a standalone, crawlable layout (header/footer) — the routes `/help` and
  `/help/:slug` are **public** (and `/docs` redirects to `/help`). Content is a
  registry of `HelpArticle`s split by category under `shared/src/help/content/*.tsx` (aggregated
  in `shared/src/help/content/index.ts`, ~44 articles), with client-side `searchArticles`. Article
  bodies use shared building blocks from `shared/src/help/components.tsx`: `HelpLink` (inline app
  deep links), **`HelpAction`** (a "hand-holding" button that, when logged-in, jumps to
  a route and can auto-open a flow via a `?do=<intent>` param — wired through
  `lib/intent.useDoIntent`; `add-person` opens `AddMemberDialog`, `add-supplement` opens
  `AddSupplementDialog`, both made controlled-open), `Callout`, `Steps`, and
  **`IntegrationMatrix`** (the Web/Android/iOS support table). One concept, one place —
  add an article = add it to its category file. **Android mirrors it**: `ui/help/HelpScreen.kt`
  + `ui/help/HelpContent.kt` (the ported article registry) + a "Help" nav `Dest` in `AppRoot.kt`
  (in-app integrated form — search + categories + articles + deep-link buttons into the app).
- Pages: Login/Register, Home, People & tree, **Documents** (upload/filter/
  download/link-to-condition), Family history, Connections, Settings. Mutations
  write straight into the React Query cache (e.g. `setQueryData(["members", …])`)
  so new rows appear instantly, then revalidate.
- `DocumentViewer` previews files in-app: images, PDF (iframe), text, RTF
  (best-effort), **docx** (mammoth→sanitized HTML), and **uncompressed DICOM**
  (`lib/dicom.ts` rasterises to PNG). mammoth/dompurify/dicom-parser are
  dynamically imported (lazy chunks). Compressed DICOM/multi-frame fall back to
  download (a full viewer like cornerstone is the future path).
- **Inbox (email in)** (`pages/InboxPage.tsx` + `components/inbox/*`, routes `/inbox` and
  `/inbox/:itemId`, flag `email_in` — fail-closed in `operatorFlagValue`) ↔ Android
  `ui/InboxScreen.kt` ↔ iOS `Screens/InboxScreen.swift`.
  - Forwarded mail waits here, grouped by `lib/inbox.ts` `inboxSection`, until its owner files it
    (`POST …/inbox/{id}/file`).
  - Held items show `trustNote` and Accept / "Always accept from this sender" / Discard.
  - Appointment proposals are edited in the canonical `AddEventDialog` in draft mode (`draft` +
    `onSubmitDraft`).
  - "Add to your records" (`components/inbox/RecordDrafts.tsx`, in `InboxItemView`'s filing form)
    renders from the item's `can_add` AND `useFeatureFlags` (`insurance` for claims/expenses,
    `medications` for medications), and stays while drafts exist even when nothing is left to offer
    (no Add button then) — a draft is never sent unseen. Each record opens its canonical editor in draft mode
    (`hideTrigger`, controlled `open`/`onOpenChange`, `draft`, `onSubmitDraft`: no person field, no
    API call): `AddEventDialog`, `components/insurance/InsuranceClaimDialog.tsx` /
    `MedicalExpenseDialog.tsx` (moved out of `pages/InsurancePage.tsx`), and `AddSupplementDialog`
    plus its edit dialog. Update pickers read only once opened. While the filing is private the
    section shows `PRIVATE_RECORDS_NOTE` and the request carries no records. An update card holds
    `changedFields(target, body)`, not the editor's full body, and in draft mode the medication
    editors hide Keep private (the Inbox never adds or changes a private medication). A successful filing
    also invalidates `["insurance-claims", fid]`, `["medical-expenses", fid]` and
    `["supplements", fid]`. The Insurance page links a claim/expense `document_id` as "Attached
    file" (`/documents/:documentId`) through the one pure `components/insurance/AttachedFileLink.tsx`,
    which the offline viewer's Insurance section reuses. Claim/expense editors seed a policy/claim
    id missing from their list as none, so both hosts open an edit only once its lists are known
    (policies; an expense also claims) through the one `ListsWaitDialog` in
    `components/insurance/InsuranceDialogParts.tsx` — the Inbox's editors and the Insurance page's.
  - Attachments preview through `DocumentPreview`'s `load` prop. Private `.ics` parts are fileable
    attachments with no preview; non-private `.ics` parts remain proposals only. Password-needed
    parts reuse the upload password field and wrong-password copy at filing. Proposal times keep
    their own zone, labelled by `proposalZoneNote` when it differs from the account zone.
  - Retryable read failures use `LoadError`; only a typed 404 means the item is gone. Lost write
    responses use `writeOutcome`; confirmation POSTs are single-use and never auto-replayed.
    Settings address/sender caches and mutation effects are fenced to the signed-in session.
  - Around it:
    - Settings → `components/settings/EmailInCard.tsx`: the address, trusted senders, and the
      processor disclosure, which comes from the server. The empty Inbox renders the same card,
      so Email in turns on in place (Android/iOS embed `EmailInSettings` there too);
    - the public `/confirm-sender` page (`pages/ConfirmSenderPage.tsx`, built like `/reset`);
    - a Home "Waiting on you" row;
    - the `/inbox` nav badge (`AppShell` `counts`; `CountBadge` carries screen-reader text).
  - Architecture: `app/CLAUDE.md` → "Architecture: email in". Operator setup: `devdocs/docs/how-to/self-hosting/enable-email-in.md`.
- People & tree → **Tree is the default tab**. It toggles between a **DAG graph**
  (`FamilyTreeGraph`) and an accessible grouped **list** (`FamilyTree`).
  Clicking any node opens that person's page; every List row is a real link to the
  person's profile with a visible focus ring. The List groups people by blood degree
  (nearest first), then **"Other family"** (a recorded relationship path but no blood
  degree — partners, in-laws, step-relatives), then **"Not yet connected"** (nothing
  recorded yet) — `treeGroup` / `TREE_GROUP_COPY` in `lib/treeGraph.ts`, each group a named
  region. Nobody is ever presented as unrelated. The graph lays out by **generation**:
  `compute_tree` assigns each member a `generation` relative to the root (0 = your
  level — partners & siblings; -1 parents; -2 grandparents; +1 children) via a BFS
  that shifts ±1 across parent edges and 0 across sibling/partner edges. The graph
  places each generation on its own row (hand-rolled layout — no longer dagre) styled
  like a classic family tree: **partners sit adjacent with a marriage line**, and a
  couple's **joint children (both recorded as parents) descend from the couple's midpoint
  through a bracket bus** (stem → horizontal sibling bus → drops). Brackets anchor on a
  child's RECORDED parents only: a child recorded under one parent drops from that parent
  alone, so a parent's partner never joins a stepchild's or half-sibling's bracket. Rows are
  centred and ordered by parent-barycentre so children fall under their parents.
  `TreeNode.generation` carries the row to the client.
- **Tree nodes are labelled by *derived* kinship, not the static hint.** `/tree`
  computes `TreeNode.relation` per node relative to the root via
  `classify_relations` + `relation_label` (`app/services/tree.py`) — "Father",
  "Daughter", "Grandfather", "Father-in-law", "Aunt/Uncle", honouring `half`/
  `biological` (adoptive). This is correct regardless of the stored
  `relationship_label` (which is set only at create time and relative to whoever
  added the person, so it's often null/stale). Clients render
  `is_self ? "You" : relation ?? relationship_label ?? degreeLabel(degree)` — web
  `FamilyTree`/`FamilyTreeGraph`, Android `nodeSubtitle`. The cross-unit
  `/tree/connected` derives `relation` too (`ConnectedTreeNode.relation`, via the
  same deriver over the merged logical edges) — so a connected relative's spouse
  (degree `null`, blood-wise) appears as e.g. "Sister-in-law" instead of being a
  degree-less node dropped into an "Other" bucket; clients render partners/in-laws
  by `relation`. The connected tree (`ConnectedFamilyCard`, shared by Connections and
  People & tree) shows a directly linked household whole — its spouses and in-laws
  included — while farther households contribute close blood relatives only (the server
  trims; see `app/CLAUDE.md` → units & tree). A person with no row in a household the
  response names (a farther-only relative) is badged **"another family"** in the graph and
  the list — never guessed, never a `/people/<id>` link — and when the server's budget cut
  the walk (`truncated`) the card shows a partial-tree note.
- **Adding a person relates them to *any* member, not just you.** `AddMemberDialog`
  asks "[relation] of [member]" — e.g. *Father of <your partner>* — and creates the
  member + the relationship edge in ONE request (`FamilyMemberCreate.relationship`, built
  by `newMemberRelationship` in `web/src/lib/relationships.ts` from the gendered term →
  type and direction): saved together or not at all. On failure the dialog stays open with
  everything typed and an inline error, so a retry can't leave a duplicate. A relative's
  birth may be **Unknown** (`BirthDateField allowUnknown` — relatives only, never a login's
  own row); age-based features then say "Age unknown" rather than invent one.
  **Gendered terms pre-fill sex at birth** (Father→male, Mother→female, Sister→female,
  …), still editable. Only parent/sibling/partner are real edges, so indirect
  relations (grandparent, aunt, niece) are expressed by relating to the right person
  (a grandmother = "Mother of <your parent>"); the stored `relationship_label` reads
  "Father" (of you) or "Father of Jane" otherwise.
- **Relationships are editable per person**: `RelationshipsCard` on the person page
  lists that person's relationships (Parent/Child/Partner/Sibling, interpreted from
  their viewpoint) and adds/removes them, translating the person-centric choice into
  the stored `(from, to, type)` edge. Removing one asks first (`ConfirmDialog`); removing a
  sibling link also lists the parent links the two still share (`sharedParentLinks`) —
  those keep them shown as siblings and blood relatives — and lets the user tick any that
  are also wrong. Backed by `GET/POST/DELETE
  .../relationships`. `AddRelationshipDialog` on the People page remains for bulk
  linking.
- **Family history** (`FamilyHistoryPage`) follows the person selected in the header
  (`useMemberRoute` → `familyHistory(root_member_id)`), so degrees are counted from them.
  Shared rows read "Not a close blood relative" or "Relationship unknown" from
  `relatedness_known` (never "unrelated"), a share date is never shown as a clinical date,
  and an approximate onset date renders with the app's `~` prefix — here, on the person
  page (`sharedConditionItems`) and in `HereditaryConditions`.
- A person's page shows a **horizontal, filterable `PersonTimeline`** aggregating dated
  items across records (diagnoses/medications/allergies), calendar events, lab panels,
  and documents — newest first, with per-category toggle chips. Pure frontend over the
  existing endpoints.
- The person page surfaces **every per-person health domain** as a card in the (non-linked)
  grid: Records, **`AllergiesCard`**, Documents, `MeasurementsCard`, `GlucoseAnalyticsCard`
  (conditional), `LabResultsCard`, **`SupplementsCard` (rendered twice — `kind="medication"`
  for Medications + the default for Supplements)**, `DosesCard`, **`SleepCard`** +
  **`NutritionCard`** (compact summaries linking to the full pages via `?member=<id>`),
  `NutrientsCard`, `ExerciseCard`, and `RelationshipsCard`. The person-page cards are
  read-mostly summaries; full editors live on the dedicated pages. Android mirrors all of
  these in `PersonScreen.PersonHealthSections` (`SupplementStackSection` renders both
  Medications + Supplements; an Allergies section mirrors `AllergiesCard`).
- **One concept, one home (record types).** A type with a richer dedicated tool is added
  ONLY there, never via the generic "Add record": **allergies/intolerances** → Allergies
  page, **medications** → Medications page (`Supplement kind=medication`), **lab results**
  → Labs (`LabPanel`). So `AddRecordDialog` takes an `allowedTypes` prop defaulting to
  `GENERIC_RECORD_TYPES` (condition/procedure/visit/immunization/note); dedicated pages pass
  their own (the Allergies page passes `["allergy","intolerance"]`). The person-page Records
  card filters out allergy/intolerance/medication/lab_result so they show only in their own
  card (no double-display). Twin enforced on both clients (web `AddRecordDialog`, Android
  `WriteDialogs.kt` `GENERIC_RECORD_TYPES`). Allergy severity helpers live in one place per
  client (`web/src/lib/allergies.ts` ↔ Android `AllergiesScreen.kt` `allergySeverityRank`).
- **Sleep analytics** (`SleepPage` / Android `SleepScreen`, pure frontend over `sleep-entries`):
  a 7/30/90-night window selector drives summary tiles (avg duration, quality, latency,
  awakenings, nocturia, nights-logged), a **metric-switchable trend chart** (duration/quality/
  awakenings/nocturia/latency, reusing `MeasurementChart`), and a **sleep-schedule** section
  (avg bedtime/wake + a consistency label from bedtime variability). Shared compute lives in
  one place per client (`web/src/lib/sleep.ts`; helpers in `SleepScreen.kt`), reused by the
  person-page Sleep card.

## DICOM viewers (collections)

Document collections and single DICOM rows render through two viewers (the
Collections model is in `app/CLAUDE.md` → "Architecture: documents"):
- `DicomSeriesViewer` — the lightweight default **scrollable series stack** that
  loads slices a few at a time ahead of the scroll direction, cancels the ones scrolled
  past and keeps a bounded number of images. `lib/dicom.ts` draws them (uncompressed
  + browser-native JPEG, auto window/level); other compressed/multi-frame slices fall
  back to download. Pages call it through `lib/dicomRender.ts` `renderDicom`, which runs
  it in `workers/dicomWorker.ts` (in the page when the browser can't).
- `CornerstoneViewer` — the **advanced viewer** (`Microscope` button on a
  collection card and on single DICOM rows): embeds **Cornerstone3D** (OHIF's
  engine), **lazy-imported** so its ~3 MB of JS + WASM codecs (OpenJPEG/CharLS/
  libjpeg-turbo/OpenJPH) stay out of the main bundle. Handles **compressed**
  transfer syntaxes (JPEG 2000, JPEG-LS, …), with left-drag window/level,
  right-drag zoom, middle-drag pan, wheel stack-scroll. Fed by our authenticated
  download endpoint (`wadouri.fileManager.add(blob)` — files decrypted server-side
  through the crypto boundary, never sent out). Init is a session singleton;
  `lib/dicom.isViewableImageSlice` filters DICOMDIR/sidecars. Vite needs
  `optimizeDeps.exclude` for the cornerstone packages + `worker.format:"es"`
  (see `web/vite.config.ts`).

## Canonical components

- **One concept, one component (frontend).** A UI concept (event detail modal,
  record dialog, add-person form, avatar, status badge) is **one shared
  component/helper reused everywhere** — never duplicated per page (see
  design principles §4, `devdocs/docs/explanation/design/design-principles.md`). Reuse/extend the canonical one
  (`EventDetailDialog`, `RecordDetailDialog`, `AddMemberDialog` — which take a
  custom `trigger`/`onCreated` — `MemberAvatar`, `ConfirmDialog`); shared
  label/badge/format logic lives in `web/src/lib/` (`eventStatusBadge`,
  `eventTypeLabel`, `initials`). Consolidate duplication when you find it.
- **One choice from a long list is searchable** (`ui/searchable-select.tsx`; Android and iOS
  `SearchablePickerField`): pills are for up to about five short choices.
- **An add-or-edit dialog for one kind of record is `components/RecordDialog.tsx`**
  (`useRecordDialog` + `RecordDialog`): it owns opening, the keyed create, the edit, closing and
  clearing. The dialog keeps only its fields and builds the body. Every create form asks before it
  closes over an unconfirmed save, through `components/LeaveFormDialog.tsx`; its `GuardedDialog` is
  the ready-made frame. A refusal that stored nothing is not unconfirmed (`unconfirmed` of
  `useFormWrite`): the form closes at once. `CreateFormWriteRetry.test.tsx` checks each one and names the
  exceptions.
- **The logo is `@dossiermd/shared/brand/BrandMark`** — never a hand-built letter tile or a pasted
  SVG. Every header passes `boxed` (the D in its rounded box, at the old letter box's size); default
  `variant="auto"` follows `.dark`/`.high-contrast` via `--dm-mark-box*`; never below 24 px (it
  draws the small mark for a D under 24 px itself), hidden unless given a `title`. Kit + rules:
  `brand/UI.md`.
- **Family, consent and failure canonicals** (one definition each — reuse, never copy):
  `LoadError` (`components/ui/feedback.tsx` — every failed read, with fixed copy; a failed
  read never renders an empty or all-clear state); `ConnectionScopeNotice` +
  `connectionScopeText` (the one data-scope disclosure, before a connection request is sent
  or accepted, before a link is proposed or confirmed, and under the keep-connected
  toggles); `DisconnectDialog` (the ONLY disconnect UI — the Connections page and the
  Sharing overview both open it); `InviteLinkResult` (every invite result: the copyable
  link + `inviteDeliveryMessage`); `lib/age.ts` (`ageInYears` / `formatAge` / `lifespan` —
  a deceased person's age stops at their death); `lib/familyHistory.ts`
  (`mergeHereditaryExposures`, `sortSharedTimeline`, `sharedEntryDateLabel`,
  `sharedRelationLabel`, `sharedConditionItems`); `lib/realtime.ts` (`REALTIME_FANOUT`,
  `refreshQuery`, `refreshRealtimeResources`, `resyncAll`, `NEVER_AUTO_REFRESH`, and the
  own-write echo coalescing `ownWrite` / `handleFamilyEvent` / `applyFamilyEvent` /
  `setRealtimeStreamLive` / `OWN_ECHO_WINDOW_MS` / `awaitOwnRefresh` — every POST/PATCH/DELETE
  `/measurements` write goes through `ownWrite(qc, familyId, "measurements", send)` and never
  invalidates `["measurements", …]` itself: `ownWrite` refreshes once and absorbs the tab's own
  SSE echo, so a write refetches each view once. So do import commits, integration syncs, voice
  saves, chart notes, reference ranges and snoozes. The server marks the echo `own`
  (by the tab id of `lib/eventOrigin.ts`): someone else's change is never absorbed.
  Where the answer says that nothing was published, pass the `publishes` predicate. A mutation whose next tap reads the refreshed list returns
  `awaitOwnRefresh(qc, key)` from `onSuccess`);
  `lib/lifeDates.ts` (`lifeDatesProblem`, the assist twin of the server's life-date 422);
  `lib/caregiver.ts` (`caregiverStatus`); `lib/invites.ts` (`inviteDeliveryMessage`,
  `friendlyClaimError` / `PERSON_RESERVED_COPY` — never show the raw `person_reserved:`
  code).
- **`lib/linkedItem.ts`** is the one way a link lands on ONE item of a list page (Labs
  `?panel=<id>`, Medications/Supplements `?item=<id>` via `regimenItemPath`): the page wraps each
  item in `linkedItemDomId(id)`, marks the linked one with `aria-current` + `LINKED_ITEM_RING`, and
  `useLinkedItem` scrolls it into view. Home's rows use it, so a row never opens a whole list.
- **`RecentReadingRow` + `ViewAllReadingsLink`** (`components/RecentReadingRow.tsx`) are the one
  recent-reading row, used by `MeasurementsPage` and `MeasurementsCard`: date AND time, the
  humanised source, an in-range dot judged on both BP values (`bpBandStatus`), optional
  write-gated Edit/Delete (`deleting` blocks a second DELETE). The link states a total only when
  it is exact and opens the Data table on the series (`?metric=<series key>`).
- **`RegimenOverlayChips` + `useRegimenOverlayControl`** are the canonical pair for the
  measurement-chart regimen overlay, reused by MeasurementsPage, SleepPage,
  `MeasurementsCard` and `LabResultsCard` — the hook owns the scope-keyed selection, the
  feature-flag filter and the fetch gating so four call sites can't drift. The control is a
  **read** affordance: never place it inside a `<WriteGate>`, or a viewer-role co-member
  loses the ability to overlay data they can already see. The pure lane math lives in
  `lib/regimenOverlay.ts` (viewer-safe) and the I/O in `lib/useRegimenOverlay.ts` — keeping
  them apart is what stops the archive viewer's module firewall failing the build.

- **Hubs**: `components/hubs/HubTileFrame` (the ONE tile chrome) → `HubTileView` (the ONE
  kind→renderer dispatcher, PURE — print and the offline viewer use it too) inside `HubGrid`;
  new charts `OverlayChart` / `ScatterChart` / `CompareBars` + `StatTile`; `LeftOutNote` is the one
  "Left out of the printout" list — OWNER-only (print's on-screen preamble); the printed
  page never lists drops. Rich panels render their live cards in-app (`makeInApp`) and their
  split presentational halves (`GlucoseAnalyticsBody`, `InsulinChart`, `CarbsTrendChart`,
  `TriggerFindings`, `OrthostaticSummaryView`, `ScreeningStatusRow`) everywhere else. Hub I/O lives in
  `lib/useHubs.ts` (hub-data refreshes debounced 2 s via `HUB_DATA_SOURCES`); print is `hub-data` with
  `egress: true`. The pure helpers live in `lib/hubs.ts` (twins T1–T6, `HubCopy`), `lib/hubEditor.ts`, `lib/hubChart.ts`.
  Every tile leaving the editor goes through `draftToTile` (a foreign field is a 422). `hub_builder` fails
  CLOSED in `operatorFlagValue`. `pages/HubsPage` lists server hubs and templates; `pages/HubPage`
  owns view/edit state and `ConditionHubRedirect` preserves `/condition/:recordId` links.
  `HubPrintPage` prints the egress view; a hub has no share link. The old
  client catalog and fixed-template page are retired.


### Client signal and "Update required" (ADR-0062)

Twin: `app/services/client_signal.py` ↔ `lib/clientSignal.ts` ↔ Android `data/ClientSignal.kt` ↔
iOS `Data/ClientSignal.swift`, all pinned by `tests/fixtures/client_signal_v1.json`
(`clientSignal.test.ts` executes every table and fails on an unread one).

- **The signal.** Every API request carries `X-Client: web`, `X-Client-Version` and
  `X-Client-Capabilities` (`clientSignalHeaders()`): build constants only, identical for every
  user of one build. Never add anything read at run time. `request` and the assistant stream stamp
  them through `clientHeaders()`; the browser-session coordinator (refresh, sign-out, context
  probes) and the capability open go through `signalFetch` (`lib/clientUpgrade.ts`). A new raw
  `fetch` to the API must use one of the two. EventSource cannot set headers; the recovery
  service's public cancel endpoint and the Whisper weights origin are not the API and get none.
- **The version.** `CLIENT_VERSION` is the `__APP_VERSION__` define from `web/appVersion.ts`:
  `DM_APP_VERSION` at build time when set, else `package.json`'s. The three Vite/Vitest configs
  share that helper.
- **The store.** `lib/clientUpgrade.ts` (`markUpgradeRequired` / `clearUpgradeRequired`, hook
  `lib/useUpgradeRequired.ts`; the store file stays free of React because the capability bootstrap
  loads it first). It is raised by the start check (`checkClientPolicy` in `bootstrap.tsx`, a
  credential-less `GET /client-policy`; any failure does nothing), by DossierMD's own JSON 426
  `client_upgrade_required` on any request (`responseError`, `signalFetch`), and by a server mode
  this build does not know (`verifyServerKeys` via `tnoModeOf`, which then sends nothing).
  **Memory only and never a session end**: it clears no token, cookie or storage and fires no
  `LOCAL_PHI_CLEARED_EVENT`; a 426 on the token refresh is deferred like an unreachable server. A
  server-sent mode, suite or version the client does not recognise must refuse and raise this
  state, never fall through to an older or weaker branch.
- **`vault_key_epoch_mismatch` (428).** `isVaultKeyEpochMismatch` / `VAULT_KEYS_CHANGED` are in
  the same twin and fixture. `api.ts` answers it like the other vault 428 codes, once per request
  (`grantRetryCode` → `refreshFamilyKey`): re-read `GET /auth/vault-keys`, adopt THAT family's
  bundle through `unlockFromVaultKeys(vk, null, { onlyFamily })`, re-send once. The unlock path
  takes a bundle only at the epoch its wrap is bound to (`openFamilyKeyWrap`: signature + AAD) and
  never below the epoch already held (`heldKeyEpoch`; this now holds for every unlock). The
  body's `expected_key_epoch` only decides whether the refresh got far enough. **This browser
  keeps no login key after unlock**, so only a demo family refreshes automatically; anyone else
  gets `VAULT_KEYS_CHANGED` and the unlock prompt (`VAULT_LOCKED_EVENT`), whose password unlock
  adopts the new wrap under the same rules. Never a session end; other families' bundles are not
  touched. Tests: `lib/vaultKeyEpoch.test.ts`.
- **The screen.** The canonical `components/UpdateRequiredScreen.tsx`, rendered by `App` INSTEAD
  of every route while the state is set. Reload reloads the page; Check again re-reads the policy
  and clears the state only on an answered "not below the floor". There is no service worker or
  precache, so a reload fetches the current build.

### File safety

File previews and saves use `lib/fileSafety.ts` and canonical `components/DocumentPreview.tsx` / `SafeFilePreview`. Public links reuse that renderer. PDFs are painted by `components/PdfPages.tsx` over `lib/pdfPages.ts` (pdf.js, loaded only for a PDF): browsers show nothing for a PDF in a sandboxed frame, so never go back to a frame, embed or object, and never add pdf.js scripting, links or forms. DOCX/CDA prose uses a closed tag allowlist without attributes. Validate bytes before raster/DICOM decoders; original labels are text, saved names are opaque UUIDs. These shared lib inputs require an owner viewer rebuild.

### Password-never-sent sign-in and key custody (TNO) — web specifics

Twin: iOS `Security/VaultCustody.swift` / `App/MainViewModel.swift`, Android
`security/VaultCustody.kt`. Code: `lib/vaultCustody.ts`, `lib/tnoCrypto.ts`,
`workers/vaultSharedWorker.ts`, the auth block of `lib/api.ts`.

- **Pins.** `shared/tno-pins.json` (primary OR any `*_backup_*` value) or a confirmed first-use
  pin authenticate the server's issuer key and recovery key. `api.ts` `verifyServerKeys` runs
  before a login sends anything and before sign-up builds its key bundle; a mismatch, a declined
  prompt and a check that cannot be completed (`SERVER_KEYS_UNVERIFIED_MESSAGE`) all refuse. A
  pinned host with no recovery hash accepts no recovery key (`verifyPinnedRecoveryKey`).
- **Nobody is published while a sign-in is still opening its keys.** The session is active before
  the keys are, so a flow that signs in and then unlocks holds `holdForVaultOpening()` from the
  request that issues the session until the keys are open, never across a step that waits for the
  person, and `AuthProvider.refreshUser` waits for `vaultOpeningSettled()` before it reads `/me`.
  Without it the first record read answers `vault_locked` and opens the unlock prompt. Tests:
  `providers/AuthProvider.vaultOpening.test.tsx`.
- **A vault that stays locked fails the sign-in** (`unlockAfterOpaqueSignin` → `abandonSignin`,
  `VAULT_UNLOCK_FAILED_MESSAGE`; `signinAbandoned(err)` sends the factor steps back to the
  password form). The second-factor steps go through `api.completeOpaqueFactor`, which holds the
  pending key (five minutes in all) across the round's own session boundary.
- **Grants are minimal and the escalation is server-directed**: the standard key by default;
  the private key or the ingest seed only after that request's own 428, one re-send per code
  (`escalatedGrantScope`). The private ingest seed never rides without the private key.
- **Journal prose.** `mustSealOwnJournal` is the one rule: always, except in the public demo. A dictated note leaves as the day's whole sealed prose
  (`sealVoiceJournalAction`); with no key the save is refused, never sent as plain text.
  Words from another journal keep their seal until they change (`sealedAsWritten`) and are never shared.
- **Account flows (second pass).** `lib/opaqueAccount.ts` holds every flow after sign-in for a
  login (the password is never sent); the endpoints are thin `api.*` methods. Two rules bind
  all of them: (1) **no request carries the password** (or new password, or recovery phrase) in
  a URL, header or body: each flow has a test that fails if one does
  (`lib/opaqueAccount.test.ts`, `components/OpaqueAccountForms.test.tsx`, the new-mode cases in
  `pages/AcceptInvitePage.test.tsx` / `RegisterPage.test.tsx`, `pages/OpaqueResetPages.test.tsx`),
  all driven against the in-test server half `src/test/opaqueServer.ts` (`expectNeverOnWire`);
  (2) **a proof that cannot be built sends nothing** (`PasswordProofRefusal`, `nothingSent`).
  Whether the account also needs its Secret Key is read from its own `GET /auth/vault-keys`
  (`accountNeedsSecretKey`), and a server whose `tno_mode` is not exactly `enforce` is refused
  before the sign-in starts (`verifyServerKeys`).
  - **Re-auth is ONE helper.** `usePasswordProof()` / `useReauthPasskey(...).reauth(field, pw)`
    (`lib/useReauthPasskey.ts`) return the body fields for any sensitive form:
    `opaque_ceremony_id` + `opaque_ke3` with the password field sent
    EMPTY (left out via `usePasswordProofOmitting` for step-up and the reset-hold cancel, whose
    schemas refuse an empty one). Spread it LAST and build it last: one proof, one request. A
    new sensitive form uses it; it never puts a typed password in a body itself. An account with
    a Secret Key is asked for it by the one root-mounted `components/SecretKeyPrompt.tsx`.
  - **Sign-up and invitations** finish in the tab that started them: the ceremony (finished
    keys, no password) lives in memory only (`PendingOpaqueSignup`, `OpaqueInviteCeremony`),
    is wiped on leave, and a mailed link opened elsewhere is told so instead of being asked for
    a password.
  - **Waiting for a family key is a state, not an error.** `pending_family_keys` from
    vault-keys is kept in `vaultCustody` (`isAwaitingFamilyKey`), `components/FamilyKeyGate.tsx`
    replaces the shell's pages with the notice, and the unlock prompt is not raised for it. The
    same gate names a family whose sealed copy didn't open; every other family still unlocks. An
    owner/admin shares the key from the Logins inventory (`ShareFamilyKeyDialog`): named person,
    explicit click, never automatic.
  - **Email change** rebuilds the OPAQUE record under the new address in the same proof
    (`opaqueEmailChangeFields`: reauth/start returns the OPRF evaluation at the next
    `cred_version`, the key pair is kept and rewrapped). **Phrase-only recovery** is
    `OpaqueResetFlow authority="phrase"` on `/recover-account`: the phrase is the reset authority,
    sent once for the server to check, and the reset applies at once (no 72-hour hold).
  - **The 72-hour recovery** starts from the reset flow's "I don't have my recovery phrase"
    (`OpaqueResetFlow`, offered by `recoveryEscrowOffered`) and continues on `/recovery`
    (`pages/RecoveryEscrowPage.tsx`: none / waiting / ready / closed, test ids `recovery.*`;
    `components/RecoveryWaitingNotice.tsx` on sign-in and forgot-password). Rules and copy:
    `lib/recoveryEscrow.ts`; the device record (IndexedDB, seed under a non-extractable key, NOT
    wiped by `LOCAL_PHI_CLEARED_EVENT`) and the crypto: `lib/recoveryEscrowDevice.ts`. The
    release is asked for only at the finish or by "Check again" (a release starts the grant's
    one hour). `ResetHoldBanner` names reset / recovery / released recovery via `holdBanner`.
- **Emergency keys (ADR-0061).** `lib/outwardFlows.ts` `rekeyEmergencyGrant`
  makes keys only against an approval: `mode: "save"` (the grant form; bound to the contact key
  whose safety code it showed; an edit sends settings, keys and approval in one PATCH through a
  `send` the panel makes inside `withSharingAuth`) or `mode: "automatic"` (`useOutwardRefresh`
  and the Prepare button; the stored approval must open, match and not be older than the `seq`
  this browser remembers). A refusal leaves the row reading `EMERGENCY_REVIEW_REQUIRED` with a
  Review action, both only for `can_set_keys`. `BreakGlassPanel` shows the family's own safety
  code (from `vaultCustody.ownVaultPublicKey`, never a server-named key) and the contact's;
  server-custody families show none.
- **Copy.** No "zero-knowledge" / "end-to-end encrypted" wording anywhere under `web/src`
  (comments included): `tests/test_client_encryption_claims.py`.
