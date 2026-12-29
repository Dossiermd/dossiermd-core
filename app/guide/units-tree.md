# Architecture: units, identity & the health tree

See **`devdocs/docs/explanation/design/family-model.md`** (the
*why* — what a family is, the three ways people relate, and **why one account maps
to exactly one family**, now enforced — `apply_acceptance` rejects an existing
account trying to join a second family; co-membership is reached only by a new account
made through the invitation). **A single user IS a family unit of one**
(`Family.is_personal=True`) — there is no separate solo entity; never add a
parallel code path for solo users.

**New-account policy (2026-10-03):** `/auth/opaque/register/finish` and
`/auth/opaque/invitations/finish` both require `AccountAcceptanceRequest`: three strict-true
confirmations (18+, terms/privacy, explicit health-data processing) and current versions
from public `GET /auth/account-policy`. `app/services/account_acceptance.py` builds the
policy from `Settings` (`DM_ACCOUNT_*`: controller name, terms/privacy URLs and versions —
the controller defaults to "the operator of this server" and the links to none; each installation names its own) and records exact
wording, versions and server timestamps on `User`, with an ACCOUNT-level (no `family_id`)
`account_acceptance` audit event in the security retention class. Bump
the relevant version when accepted wording or linked policy text changes. The 18+ age rule
(`MINIMUM_ACCOUNT_AGE` in `app/schemas`, the only place the number lives) binds wherever a
login becomes a person: `apply_acceptance` (claim invites, both accept paths, under its
member lock), `claim_self_member`, a graduation, and the invite-minting and resend
endpoints (refused there with an inviter-facing sentence). Each refusal names what was
refused (`UNDERAGE_SIGNUP_MESSAGE` / `_CLAIM_` / `_INVITE_`). A stored DOB/year that
establishes under-18 (`is_underage`) is judged on the actor's own calendar day
(`AccountAcceptanceRequest.timezone` = the signing DEVICE's zone, else `User.timezone`, else
UTC). The teen-handover nudge fires from that same age (`TEEN_HANDOVER_MIN_AGE`), judged on
the day before the UTC date so the person is of age in every zone; a nudge dated before it
is stale (deleted by the daily pass, hidden at read until then). Existing users are neither prompted nor backfilled;
managed child records, demo and operator logins are unaffected. Native apps currently
offer sign-in only; invitation links use the web creation flow. Regressions:
`tests/test_account_acceptance.py`, `tests/test_schedule.py` (handover nudge),
`AccountAcceptanceFields.test.tsx`, `RegisterPage.test.tsx`, `AcceptInvitePage.test.tsx`.

Two distinct kinds of "together":

- **Co-membership** (built): several logins on *one* unit, sharing its key.
  `Invitation` (owner/admin issues, invitee accepts by token) → `Membership`.
  Owner/admin join invitations create a viewer with `pending_role`; an owner confirms or
  declines via `POST .../memberships/{user_id}/confirm-role` or `/decline-role`. Declining
  keeps viewer access. The role PATCH follows the same gate: an admin raising
  someone to admin only records `pending_role: "admin"` for an owner to confirm, and an owner
  raising someone to admin/owner needs their email trusted (else 409 `email_unverified`).
  Only owners manage owner-role invitations (create/resend/cancel).
  Only owners change or remove another owner/admin membership; admins retain control over
  members/viewers. Patient person delete/move-out refuses another login-owned person with
  409 `person_has_login`; that person departs through their own flow. Person delete
  (`DELETE …/members/{mid}`) re-authenticates like leave, with a JSON body
  (`MemberDeleteRequest`: password, TOTP code, owner-admission pair). Role-change, removal, move-out, leave and closure last-owner guards count active
  logins not awaiting login erasure. Default closure prefers an active successor.
  Pending invitations are revoked when their inviter departs or loses the required role,
  and acceptance rechecks the surviving inviter's authority, including graduation invites.
  Membership changes, departures, pending-role resolution and invitation mutations/acceptance
  take the family crypto transaction lock before fresh authority reads and row locks. Login
  closure, leave, move-out and existing-account acceptance freeze all of the affected login's
  existing families in sorted order before serializing the login row; growth retries the transaction.
  Member/viewer joins and graduation invitations keep their existing acceptance flows.
  Confirmation requires `trusted_email(user)`; an untrusted address returns 409
  `email_unverified`, while decline stays available. Completed email changes clear every
  pending elevation, audit ids and publish to each affected family. `MembershipOut.email_status`
  shares `/me`'s verified/unverified/unchecked vocabulary.
  Waiting-role copy and owner-action gating are twins: Android `ui/PendingMembership.kt`
  ↔ iOS `UI/PendingMembership.swift`, mirrored by web `UsersPage.tsx` + `AcceptInvitePage.tsx`
  (including email-verification copy, the disabled Confirm gate and the 409 refusal), using each
  client's `roleLabel`; web's shared label helper is `web/src/lib/roles.ts`. Pinned by
  `PendingMembershipTest.kt`, `PendingMembershipTests.swift` and
  `UsersPage.test.tsx`; native row/action behavior by `UsersRemovalConfirmationTest.kt`.
  Session/family-scoped `resolvedActivePerson`: Android `ui/PersonNavigation.kt` ↔ iOS
  `App/PersonSelection.swift`; realtime mapping/application `realtimeEffects`/`applyRealtimeEffect`: Android
  `ui/AppRoot.kt` ↔ iOS `App/AppSignals.swift` (remote events never refresh person rosters).
  Production callback wiring is `applyShellRealtimeEffect` ↔ iOS
  `App/MainShell.swift` `applyMainShellRealtimeResource`, pinned by `MembershipsRealtimeTest.kt`
  and `RealtimeClientTests.swift`.
  Pending-successor `newOwnerLabel`: Android `ui/StaysChooser.kt` ↔ iOS `UI/StaysChooser.swift`
  ↔ web `components/RetentionChooser.tsx` (web inlines the label and helper copy); choosing a pending candidate makes them an owner,
  and an unverified candidate's 422 detail is shown by the close/leave dialogs.
  - **Managed vs. login members:** a `FamilyMember` with `user_id` set has their
    own login; `user_id is None` = a *managed* person (child, grandparent). An
    invite with `Invitation.member_id` lets the invitee **claim** that exact
    person on accept (sets `user_id`) — so a manually-added relative who later
    makes an account keeps all history already recorded for them. "Self" lookups
    (tree root, family-history) match `user_id == caller` (preferring `is_self`),
    so a claimed member roots their own view.
  - **Email invite flow (built):** issuing an invite emails the invitee a link
    (`{web}/accept-invite?token=…`) via a pluggable sender (`app/services/email.py`
    — `ConsoleEmailSender` default *prints* the link so it works with no SMTP;
    `DM_EMAIL_BACKEND=smtp` + `DM_SMTP_*` to send real mail; best-effort, the token
    is still returned). The mail is sent AFTER the commit (`_send_invite_email` in
    `app/api/units.py`), spawned and waited on for at most `EMAIL_WAIT_S` (3 s) — never
    smtplib's per-operation 15 s: a stalled relay held the response past the client's
    deadline and the retry minted a second invitation. The create / graduation-invite /
    resend responses say what the send did — `InvitationOut.email_delivery`: `sent` (an
    SMTP relay accepted it — never proof of receipt), `not_configured` (console backend or
    no SMTP host: nothing left the server), `failed` (the send raised); `None` on lists and
    replays, and when the relay has not answered within the wait (the send carries on in
    the background) — so no client claims an email that didn't go. A failed send logs only
    the exception class, never the address or SMTP text. A resend keeps the replaced link
    (`invitations.previous_token`, its original expiry) until the relay accepts the new mail,
    so a failed send never strands the invitee; every use still needs a pending `status`, so a
    cancel stops both. A graduation link is the exception: see "Move-out & graduation". The `AcceptInvitePage` previews the
    invite via the public
    `POST /capabilities/invite/preview` (whose `family_id` identifies the family for join invites
    only, so web can recover a lost accept response; `keep_connected` flags a graduation invite
    that will send a pending connection request and person suggestion, so the page discloses
    the separate confirmations before sharing; `needs_key` says the link must carry a key, so the
    page calls a link without one incomplete before it shows a form) then either
    starts inbox proof with a uniform 202 (`POST /auth/opaque/invitations/start`). The newest
    code or mailed fragment link, with the OPAQUE registration of the recipient's own
    password, completes `/auth/opaque/invitations/finish` before any
    login, claim, session or handover phrase is created. A join creates no separate personal
    family. Existing accounts sign in normally, request fresh invite-bound inbox proof at
    `/invitations/accept/start`, then submit it to `/capabilities/invite/accept`; a graduation to an
    existing account requires a different invited address. Accept logic remains shared in
    `app/services/invitations.py` (`apply_acceptance`). Claiming a person (accept, claim-self) goes through
    `journal.claim_journal_for`, and minting an invite for a person whose journal a
    removed login wrote is refused up front when it would go to a different account (an
    invite back to that login's own account is the rejoin path; a graduation invite always
    goes to a new account, so it is always refused) — 409 `person_reserved` (see
    "Architecture: daily journal"). Web renders every invite result through `InviteLinkResult` (the
    copyable link + `inviteDeliveryMessage`).
  - **Move-out & graduation (built — `app/services/moveout.py` +
    `moveout_purge.py`):** the reverse of claiming — a person leaves with their
    own copy of the data instead of joining a household. `POST /families/{id}/
    members/{id}/move-out` builds a per-member portable archive, stands up a
    fresh personal family via `create_unit`, imports it re-encrypted under the
    new DEK, then detaches the old membership *last* (one transaction, atomic).
    `MoveOutRequest.retention` picks what the OLD family keeps: `full_copy`
    (default) / `placeholder` / `placeholder_hereditary` (also keeps records
    flagged hereditary); a placeholder mode purges the rest via
    `moveout_purge.py`, drift-tested against every member-scoped model.
    Self move-out hands back the new family's recovery phrase, so `MoveOutRequest` also carries
    the leave re-auth fields (`password`, `totp_code`, `preauth_nonce`, `attempt_grant`, plus the
    passkey assertion on a passkey-only account), checked by `prepare_reauth` after the person
    checks and before any archive work. `POST /units` re-authenticates the same way.
    Each client hands the answer to its one accepted-leave result host, above the pages: the person
    page closes the form as soon as the moved person is read again. A lost answer says so and points
    to Settings → Security, where the new family's owner makes a new phrase.
    **Graduation** is the same machinery for a *managed* person who never had a
    login: `Invitation.kind='graduation'` + `POST .../graduation-invite` →
    `POST /auth/opaque/invitations/start` starts independent inbox proof;
    `/auth/opaque/invitations/finish` completes it with the OPAQUE registration before
    creating the login, running move-out and revealing the recovery phrase once to the
    graduate. Making the link folds every waiting one-way batch, so it needs the ingest seed (428
    without). Each link has its own key (`Invitation.graduation_key`, ADR-0087): the person's
    later one-way batches are sealed to it too (`VaultBatch.graduation_wrap`, written only in
    `open_public_family_cipher`), so a new writer must open its batch with that person's
    `member_id` and hold only their entries. When a batch has no copy, accepting answers 409
    `graduation_entries_waiting`; a member who may edit clears it by opening the person's record.
    The link holds the key to the record: `InvitationOut.link_key`, returned once beside `token`
    and put in the fragment as `&gk=` (`invitationLink` on every client). The server keeps only
    what it sealed and no email carries the link, so the inviter sends it themselves. A resend
    runs the same checks, seals again under a new key and ends the previous link at once. Start
    refuses a missing or wrong key (400 `graduation_key_invalid`) before a code is mailed. A
    person with private items gets no link (409 `graduation_private_items`, naming the kinds),
    checked when it is made and again on accept.
    The sender-held invitation alone authorizes none of these effects. Both optionally
    create a **pending** `UnitConnection` and person suggestion via `connection_authority.request_bridge`.
    Self move-out proposes new→old under the actual departing login; graduation proposes
    old→new under the still-authorized inviter. Neither fills the other side's responder,
    confirmed person or confirmer. The other family must accept and separately confirm the
    person before sharing. Both families are pre-locked in sorted order before final import;
    accept/confirm/revoke refresh rows and current authority under those same family locks. The per-member transport archive is built
    under `Principal.worker("moveout")` (`_TRANSPORT_PRINCIPAL`), so the person's
    private journal always travels whoever runs it; the old family's copy is then
    sealed (or released to the caregivers when it has no entries), and a person whose
    journal a different login wrote can't be moved/graduated to another account (409
    `person_reserved`; the graduation then creates nothing). A login-owned person must run their own departure: owner/admin person delete or move-out
    for another login refuses with 409 `person_has_login` before staging and again under
    the final locks. Owners/admins manage only people without a login; their handover uses
    the separately proven graduation invitation. Self move-out and graduation reveal the
    new family's phrase only to that login. Legacy `FamilyKey.recovery_phrase_disclosed`
    protection remains for phrases previously disclosed by admin-run moves. Web: the
    person page's "Move to a separate family" (`MoveOutDialog`) and "Hand their record over"
    (`GraduateDialog`) sections share the 3-option `RetentionChooser`;
    `AcceptInvitePage` has the graduation accept branch; `UsersPage` badges a
    pending graduation invite "Own account"; the `moved_out` notification kind
    covers the person-becomes-managed side. Android/iOS `MoveOutDialog` and
    `ConnectionsScreen` carry the same pending-request ceremony and one-time phrase result.
  - **Erasure / leaving / account closure:** one request engine cuts access before
    returning 202 and finishes deletion asynchronously. See "Architecture: erasure &
    retention" below for the shared core, choices, restore safeguards and drift gates.
- **Connection** (built — `app/api/connections.py`, `UnitConnection`): *separate*
  units link into a graph via two-sided consent (request → accept/reject, either
  side may revoke). They do NOT share keys. At most one active connection per pair
  (partial unique index + app-level both-directions check); revoked rows stay as
  history.

**Biological tree (built — slices 3–4).** The genetic graph is over *people*
(`FamilyMember`), not units. Non-login relatives (Mother/Father/grandparents)
are ordinary `FamilyMember` rows with optional demographics (`sex`, `birth_year`,
`is_deceased`); record their conditions like anyone's, flagging `is_hereditary` +
`inheritance_pattern` (Tier-0; the condition name stays encrypted).

- `app/models/relationship.py` `MemberRelationship` — `parent`/`sibling`/`partner`
  edges within a unit (`CHILD` is just inverse of `PARENT`, never stored).
  **Shared-parentage maintenance:** creating a relationship auto-adds the implied
  parent edges so full siblings actually sit under the same parents — a new
  `sibling` edge links both to each other's parents; a new `parent` edge links
  that parent to the child's existing siblings (so adding a parent *later* still
  reaches them), but never to a recorded half-sibling or as anyone's third blood parent
  (an edge that makes linked full siblings clash, over parents or a half link, is a 422, `splits_full_siblings`).
  An import or backfill (`closure_parent_edges`) has nobody to ask, so it shares parents
  only between people RECORDED as full siblings, never because two children share a parent. Pure logic in `app/services/tree.py` `shared_parent_edges`
  (mirrors the parent→sibling inference, the other direction), applied in
  `create_relationship`, gated by `RelationshipCreate.link_shared_parents`
  (default on). The extra edges are ordinary, individually removable parent edges.
  **Half-/step-siblings:** `MemberRelationship.half` marks a
  sibling edge as half; `shared_parent_edges` excludes half edges from its
  full-sibling set, so propagation skips them *permanently* (a parent added later
  won't reach them either). Turning off the "share parents" toggle when adding a
  sibling records them as half (`AddMemberDialog`/`AddRelationshipDialog`/
  `RelationshipsCard` send `half`; the card labels them "Half-sibling"). `half`
  affects propagation/layout only — half-siblings are still degree-1 relatives in
  `compute_tree` (relatedness goes through `_adjacency`, which counts them), though the
  walk never continues from a half-sibling into their OTHER parent.
  **Adoptive/step (non-blood):** `MemberRelationship.biological` (default true) is the *opposite* of `half` — a parent/sibling edge with
  `biological=false` is shown in the tree and spans generations for layout, but is
  **excluded** from `_adjacency` (no degree-of-relatedness) and from
  `shared_parent_edges`, so no heritable variant travels it and no auto-share/nudge
  fires. The "Biological relative" toggle (default on; parent/sibling only, hidden
  for partner) on `AddMemberDialog`/`AddRelationshipDialog`/`RelationshipsCard`
  (web) and `PeopleDialogs`/`PersonScreen` (Android) sets it; non-biological edges
  read "Adopted …". `biological` (and `half`) ride export/import + the portable
  archive.
  **Write guards (`app/api/members.py`):** `POST /members` takes an optional
  `relationship` (`NewMemberRelationship`) created in the SAME transaction as the
  person (`_add_relationship`, shared with `POST /relationships`), so a failure — e.g. a
  target outside the path family, 404 — leaves no unlinked person behind. A new edge,
  explicit or implied by shared parentage, that would make someone their own ancestor
  (EVERY parent edge counts, biological or not) or make two people both BLOOD siblings and
  BLOOD ancestor and descendant is a 409 (`tree.EdgeGuard`; checked per unit only — a
  cross-unit check would reveal another family's edges) under a per-family row lock
  (`quota.lock_family`). Create and PATCH refuse impossible life dates (a future birth or
  death, death before birth) and a living person born more than 120 years ago with a 422 list
  detail (`services/life_dates.py life_date_errors`); PATCH validates the MERGED values, and only
  when a life-date field changes, so legacy rows stay editable. Both drop a date of passing on a
  living person. Importers and disconnect-keep keep a too-old birth: only the death is missing. Web assist twin (never the guard):
  `web/src/lib/lifeDates.ts`. **Every path that writes people or edges goes through these
  two**: intake leaves an impossible birth out, both importers and disconnect-keep leave out
  what they refuse (counted as `life_dates_skipped` / `relationships_skipped`, clients:
  `importLeftOut`), and the data-quality page lists what is already stored (`problems`).
  A backup restore and a move-out copy keep stored data as it is.
- `app/models/member_link.py` `MemberLink` — cross-unit *identity* ("my Brother
  person" == "his self"), two-sided over an accepted connection. This is how two
  units' graphs merge without sharing keys.
- `app/services/tree.py` `compute_tree` — pure degree-of-relatedness over
  **consanguineous** paths only (full sibling = 1; implicit siblings from a shared
  parent). The BFS is *phased* over `(node, can_ascend)`: up to a parent only while
  ascending, sideways to an explicit full sibling, down to a child (which locks ascent
  off). A HALF sibling move — an explicit `half` edge, or an implicit sibling through
  one shared parent — is "up to the shared parent, then down": taken only while
  ascending and landing descending, so a half-sibling's other parent and their line get
  no degree (vectors in `tests/fixtures/blended_family_degrees_v1.json`, shared
  with the viewer's port). That
  "descending forbids further ascent" rule is what stops a path going down to a
  shared child and back up to a **co-parent**, so spouses/in-laws are NOT blood
  relatives — a condition in you reaches your kids/parents/siblings but not your
  spouse's lineage (your spouse's diagnosis reaches *their* blood relatives). This
  drives auto-share **and** the family-history nudge, both via
  `assemble_connected_tree`. Still approximate (a half-sibling still counts as degree 1).
  Note: `generation` (layout) is computed separately and *does* span partner edges
  to place spouses on the same row — that's display only, not relatedness.
  APIs in `app/api/members.py` (`/tree`) and `app/api/links.py`.

**Cross-unit tree & sharing (built — slices C–F).**
- `app/services/family_tree.py` — union-find collapses linked members into one
  logical person; households are loaded level by level across confirmed links over
  accepted connections, nearest first (ties by family id), with `max_units` (default
  50) a HARD load budget spent before the next level is read — `AssembledTree.truncated`
  records that a reachable household was left out; `max_degree` bounds the degree walk.
  `GET /families/{id}/tree/connected` trims its output with **`visible_logical_ids`** (the
  ONE scope rule): the root household and the households it is itself linked with
  (`direct_units`) are shown whole; farther households only as the root's blood relatives
  (degree ≤ `DEFAULT_MAX_DEGREE`, whatever `max_degree` was asked). `units` and each node's
  `representations` list direct households only — a farther family id
  never leaves the server, so a farther-only person has
  `representations: []` — edges run only between shown people, and `truncated` is set
  (clients show a partial note, never a count). Another family's name that only its own devices
  can open is null (clients say "Relative from {family}"). Never put a hereditary or medical fact on
  a tree node. Propagation and family history walk the same tree and so share its
  50-household budget; disconnect-keep copies only `visible_logical_ids`, loads the disconnected
  household first and skips anyone the caller's tree still shows without that connection.
  A link between someone copied and someone skipped can't be stored (both ends must be in one
  family), so `ConnectionRevokeOut.relationships_not_kept` counts it, with the links the
  caller's own tree contradicts or holds in a weaker version, and every client says so (`linksNotKeptMessage`). It counts
  only links between people the caller was shown.
- **Frontend member-linking (built):** the Connections page shows a "Linked
  people" panel per accepted connection (`ConnectionLinks`): you propose one of
  your members, the other side confirms with one of theirs (`app/api/links.py`;
  `MemberLinkOut` carries `a_member_name`/`b_member_name`, so both sides display without
  cross-tenant member access). The combined tree is
  surfaced as a degree-grouped `ConnectedFamilyCard` (from `/tree/connected`),
  shown once ≥2 units are linked. This is the keystone that lets a connected
  family actually *appear* — and, being a confirmed link, also unblocks
  hereditary auto-share/nudges. Proposing a link creates a **`link_request`**
  `Notification` for the other unit (shown in `NotificationsBell`) that
  **deep-links to a focused review page** — `GET /connections/:connectionId`
  (`ConnectionReviewPage`), which renders just that one connection via the shared
  `ConnectionCard` with its linking panel expanded (`ConnectionLinks defaultOpen`).
  The notification resolves its `source_record_id` (the proposed `MemberLink`) to
  carry `connection_id`/`link_id` (`NotificationOut`) so the bell can target that
  page directly. Proposing also publishes realtime `links` + `notifications`
  events to both units, so the request appears live without a reload;
  confirm/remove clears it. `ConnectionCard` (row + accept/reject + links panel)
  is shared by `ConnectionsPage` and `ConnectionReviewPage` — one component, not
  duplicated. `MemberLinkOut`'s names are resolved so each side sees who's linked.
  If you need to link a relative who isn't in your tree yet, `ConnectionLinks`
  offers inline person-creation via `AddMemberDialog` (custom `trigger` +
  `onCreated`) on both the propose and confirm sides.
  **Who a link is about:** a family that holds its own keys has names only its devices can
  open, so `app/services/link_names.py` seals the person's name once for the other family, on
  the link (`a_name_ciphertext`, read by family b; `b_name_ciphertext`, read by family a), when
  the person is offered or confirmed (ADR-0090). It is a snapshot: a rename never changes it, and
  it goes when the link is removed, the families disconnect or the person is erased. Nobody
  sees the other family's people to choose from: the proposer offers its own person, and the
  other family's owner or admin says who that is. `MemberLinkOut` sends null for a name that can't be
  read, and the clients show a stand-in (`relativeName`), never a blank; a confirm without a
  readable name is a 409, and the clients offer only Dismiss. Until an offer is answered, only
  owners and admins of the other family see whose it is. The link routes name the acting family
  in their path, because the apps send a family's keys only on its own paths. An offer
  is refused (409) when the other family's allowance of one-way writes is used up.
  `MemberLink.suggested_b_member_id` is set only by a move-out; it **pre-fills** the
  confirmer's choice and `b_member_id` stays null until they confirm.
- `app/models/share.py` `SharedRecord` + `app/services/sharing.py` — per-share
  **CEK**: payload encrypted under a fresh CEK; the CEK is wrapped under each
  unit's DEK via the boundary, so the recipient reads with *its own* key, never
  the owner's. Revoke nulls `cek_wrapped_recipient`. `app/api/sharing.py`.
- **Revoke-vs-keep** on disconnect: `POST /connections/{id}/revoke?family_id=&mode=&revoke_shares=`
  — two INDEPENDENT choices. `family_id` is required: the family that is disconnecting, which
  the caller must own or administer. It decides who keeps copies, whose shares end and which
  audit log records it; the server never picks a side, because one person can administer both.
  A caller who may not act gets the same 404 whatever the reason. Send `expected_status` (the
  status on screen): anything else by then is a 409 `connection_changed` and nothing changes. A
  received pending request is declined (`/reject`), never revoked. `mode=preserve` copies the other family's people the tree
  shows into the caller's family as managed members (`remove`, the default, just
  severs). The caller's family decides how a copy's name is stored: it is sealed to that
  family's own vault key. The other family's sealed names can't be read, so those copies are
  named "Relative from {family}" (twins `keptNamesNote`); `revoke_shares=true` revokes only the records the CALLER's family shared with
  the other (`sharing.revoke_outgoing_shares`) — incoming shares stay until their owner
  revokes them. Whatever is chosen, emergency access ends in both directions
  (`breakglass.sever_emergency_access`: grants off, pending requests cancelled, released
  report links revoked). The audit reason carries counts only; the endpoint commits, then publishes (see
  "Architecture: real-time updates"). And `POST /auth/close-account {shared_data:
  revoke|keep}` (revokes only shares the closing user created).
- **Emergency (break-glass) access** (`app/api/breakglass.py` +
  `app/services/breakglass.py`): the owner family keeps standing grants under
  `/families/{fid}/break-glass-*`; the grantee works under `/connections/{cid}/break-glass`.
  Every grantee call names the family it acts for (`?family_id=`, required): one person can belong to
  both sides, so the server never guesses. `connection_authority.require_connection_side` checks the
  role in that family, then that it is a side; every refusal is the same 404. Clients key what they
  hold (released links included) by family as well as connection.
  Only an owner/admin of the grantee side can request, and only THEIR `GET …/break-glass`
  poll resolves a due request — releasing it mints the one-time, password-less report link;
  anyone else's poll is a pure read (`url` null; the request stays vetoable). A lost link is
  replaced by `POST /connections/{cid}/break-glass/{request_id}/reissue` (owner/admin,
  rate-limited, audited): same scope and the SAME `expires_at`, no new veto window, the
  previous link revoked; the one 404 once the connection, grant or link is gone or expired. That
  404 does not mean the old link is dead (a sealed copy still opens after its owner made new
  keys), so clients keep a held link on a refusal and offer a new request beside it. Disconnect
  severs every grant between the pair. A family being deleted can't be given access or use what it
  has, and the other family's grants list and request history leave it out; the sweep then severs the
  grants before it deletes the connection, or a released link would open again without its request. A grant whose connection is no longer accepted is FROZEN —
  `PATCH …/break-glass-grants/{id}` accepts only `active=false` (anything else → 409 "this
  connection has ended — emergency access can only be switched off"), so the ex-family's request
  history can't be fed new terms. **A released link never outgrows its grant:** a
  POST upsert or PATCH that changes sections or `include_private` revokes every live link beyond the
  new terms (`link_exceeds` → `end_links_beyond_terms`, audited `report_link_revoke`, bells deleted);
  widening or a window/expiry change leaves it alone, and a reissue whose old link goes beyond the
  current terms is `emergency_unavailable()`. `BreakGlassGrantOut.live_release` (owner view only)
  carries the live link's scope so each client's grant dialog asks first (twin `web/src/lib/breakGlass.ts`).
  `BreakGlassRequest.member_name`/`sections`/`include_private` snapshot the request
  (sections/private overwritten with what was minted at release); the grantee's history reads them.
  The owner family's activity log names the people: who asked (`break_glass_request`), who declined
  (`break_glass_veto`) and the admin whose poll or reissue received the link (`break_glass_release`,
  not written when a grant without keys hands nothing over). An actor from the other family is stored
  with `AuditLog.actor_family_id` and labelled "Connected family: X · name" while the two are
  connected, "Another family · name" afterwards (`app/api/audit.py`).
  A link follows its receiver: `BreakGlassRequest.received_by_user_id` is set at each release and
  reissue, and `report_share.current_report_link` checks that login's role and policy at each
  opening. The person who asked can lose their role without ending somebody else's link.
  Every write here (grant, request, sealed copy, release, reissue) checks the caller's session again
  under the family locks (`refresh_current_user`), and `secops/response.end_planted` relies on that:
  it ends a secured account's grants, links and pending requests, also those already under way.
  The services never publish — the API publishes after commit, to owner AND grantee (the other
  family only while the connection is accepted). Create/edit stay owner/admin, but the covered person's own login (member role
  or higher; viewers only list) can list, veto and delete grants and requests about themselves.
  `include_private` for a person with a login other than the caller is refused 403
  `include_private_subject_only` (rechecked under the grant row lock). The `break_glass` flag is
  enforced on the server: off, create/edit/request/poll/reissue answer 404 "feature not available",
  a due request in a family whose flag is off is cancelled, and list/veto/switch-off/delete still
  work.
- **Family history** (`GET /families/{fid}/family-history`, `app/api/history.py`):
  incoming hereditary shares with provenance, degrees counted from `root_member_id`
  (default the caller's own person; checked against the path family before any share is
  decrypted — 404 `root member not in this unit`). `relatedness_known` is true for a blood
  degree, or for a recorded relationship path in a tree NOT cut by the budget (then a null
  degree means "not a close blood relative"); false = unknown, never "unrelated".
  `occurred_on_approximate` rides new share payloads (older shares read exact) and the
  hereditary-risk items (`GET …/members/{id}/hereditary-risk` + the report).
  `GET /families/{fid}/records?is_hereditary=` narrows on the Tier-0 flag, so hereditary
  views (the pedigree) reach old or undated records past the capped page.
- **Export/import** of the tree: exporter includes relationships + hereditary
  flags; `POST /families/{id}/import` rebuilds members/relationships/records with
  id remapping (`app/export/importer.py`).

**Policy-based auto-share (built — `app/services/propagation.py`, `app/models/policy.py`):**
creating a hereditary record hands it to `dispatcher.propagate` (the worker's
`propagate_record_job`), which shares it as an ordinary audited `SharedRecord` with each
connected unit holding a blood relative of the subject within the owner unit's
`SharingPolicy.max_degree` — gated by an enabled policy (hereditary-only by default), a
record not `exclude_from_processing`, an accepted connection and a confirmed link, and skipped
for a unit already holding an active share of it. Someone whose waiting deletion removes them
completely no longer counts, in either family, nor does a way that runs through them; someone whose
place is kept does (`assemble_connected_tree(after_deletions=True)`). Recipients read it through the Family
history endpoint above.

`create_unit` in `app/services/units.py` is the single path for making any unit
(personal or not): Family + owner Membership + optional "self" FamilyMember +
provisioned key + one-time recovery code. Both `auth.register` and `POST /units`
go through it — keep it that way.

**UI model: one account = one family (enforced).** An account belongs to exactly
one family. `apply_acceptance` rejects an existing account joining a second family
(409, "use a separate login"); the only co-membership on-ramp is an
invitation accepted with a new account (a new person joins the inviting family as their *only* one).
`CreateUnitDialog` and the dashboard "units" grid are gone, and `UnitSwitcher` is a
no-op (renders nothing) — one account = one family, so there is nothing to switch.
(A legacy account that somehow holds >1 family is a data anomaly to clean up, not a
case to build switching UI for.) The backend `POST /units` still exists (register uses
`create_unit`; tests/programmatic use remain) but isn't a product surface. A "unit"
*is* a family; prefer "family" in user-facing copy. See `devdocs/docs/explanation/design/family-model.md`
for why the caregiver/custody/record-keeping cases don't need multi-family.

Key endpoints: `GET /me` (user + units), `POST /units`, `GET /units`,
`POST /units/{id}/invitations`, `POST /invitations/accept`.
