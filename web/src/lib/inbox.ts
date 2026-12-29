/**
 * Email in — the Inbox's shared copy and small rules.
 *
 * TWIN: Android `ui/Inbox.kt` ↔ iOS `UI/Inbox.swift` (↔ this file). Every function marked TWIN,
 * and every string it returns, is the canonical definition, pinned on the SAME vectors in `inbox.test.ts` ↔ `TwinLogicTest.kt` ↔
 * `TwinLogicTests.swift` — change all three together. The helpers below the "web-only" line build
 * the web filing request; mobile builds the same body with its own local helpers.
 */
import type { SupplementCreateBody, SupplementUpdateBody } from "@/components/AddSupplementDialog";
import type { Claim, Expense } from "@/lib/insurance";
import { confirmingDuplicate, type DuplicateReview, duplicateReview } from "@/lib/regimenCreation";
import type { Schemas } from "@/lib/schema";
import type { DocumentType, EventDraft, Supplement } from "@/lib/types";

export { proposalZoneNote } from "@/lib/zoneNote";

export type InboxItem = Schemas["InboxItemOut"];
export type InboxPart = Schemas["InboxPartOut"];
// The server always sends `parts` (a default-empty list, at most 201), which the
// generated contract marks optional; narrowed here so every reader keeps one array.
export type InboxItemDetail = Schemas["InboxItemDetailOut"] & { parts: InboxPart[] };
export type InboxProposal = Schemas["InboxProposalOut"];
export type InboxCounts = Schemas["InboxCountsOut"];
export type InboxSection = "ready" | "held" | "failed" | "paused" | "processing";
export type ProposalAction = "add" | "update" | "cancel" | "cancel_series" | "skip";

const DAY_MS = 86_400_000;

// TWIN: Android ui/Inbox.kt ↔ iOS UI/Inbox.swift.
export const PRIVATE_PROPOSALS_NOTE =
  "A private item doesn't add appointments to the calendar. Add one yourself if you need it.";

/** TWIN: Android ui/Inbox.kt ↔ iOS UI/Inbox.swift. Shown only for an explicitly unscanned server. */
export const ATTACHMENTS_UNSCANNED_NOTE =
  "This server doesn't check attachments for viruses. Only open files you were expecting.";

/** TWIN — the order sections appear in the list. */
export const SECTION_ORDER: readonly InboxSection[] = ["ready", "held", "failed", "paused", "processing"];

/** TWIN — whole days until an item expires, rounded UP, never negative. */
export function deletesInDays(expiresAtMs: number, nowMs: number): number {
  return Math.max(0, Math.ceil((expiresAtMs - nowMs) / DAY_MS));
}

/** TWIN */
export function deletesInLabel(days: number): string {
  if (days <= 0) return "Deletes today";
  if (days === 1) return "Deletes tomorrow";
  return `Deletes in ${days} days`;
}

/** TWIN — which list section a server status belongs to (anything unknown reads as processing). */
export function inboxSection(status: string): InboxSection {
  if (status === "policy_paused") return "paused";
  if (status === "ready" || status === "held" || status === "failed") return status;
  return "processing";
}

/** TWIN — a section's heading; an unknown key reads raw. */
export function sectionLabel(section: string): string {
  switch (section) {
    case "ready":
      return "Ready to file";
    case "held":
      return "From an unknown sender";
    case "failed":
      return "Couldn't read";
    case "paused":
      return "Processing paused";
    case "processing":
      return "Reading…";
    default:
      return section;
  }
}

/** TWIN — the "lab values found" chip; null when there is nothing to say. */
export function labHintLabel(n: number): string | null {
  if (n <= 0) return null;
  return n === 1 ? "About 1 lab value found" : `About ${n} lab values found`;
}

/** TWIN — why a part was left out; null reads "Left out", an unknown reason reads raw. */
export function dropReasonLabel(reason: string | null | undefined): string {
  switch (reason) {
    case "logo":
      return "Logo or signature image";
    case "tracking_pixel":
      return "Tracking image";
    case "signature":
      return "Email signature file";
    case "vcard":
      return "Contact card";
    case "too_many_parts":
      return "Too many attachments";
    case "infected":
      return "Blocked by the virus check";
    case "blocked_type":
      return "Blocked: this file type can run code";
    case "blocked_container":
      return "Blocked: it may contain files that run code";
    case "unscanned":
      return "Couldn't be checked for viruses";
    default:
      return reason ?? "Left out";
  }
}

/** TWIN — an unknown kind reads raw. */
export function proposalKindLabel(kind: string): string {
  switch (kind) {
    case "new":
      return "New appointment";
    case "reschedule":
      return "Changed appointment";
    case "cancel":
      return "Cancelled appointment";
    case "cancel_series":
      return "Cancelled repeating appointment";
    default:
      return kind;
  }
}

/** TWIN — the Home "Waiting on you" line; null when nothing is waiting. */
export function homeInboxLine(n: number): string | null {
  if (n <= 0) return null;
  return n === 1 ? "1 forwarded email to file" : `${n} forwarded emails to file`;
}

/** TWIN — the note shown on a held item. */
export function trustNote(
  trust: string | null | undefined,
  fromAddress: string | null | undefined,
): string | null {
  if (trust === "unknown") return "From an unknown sender. We haven't opened it.";
  if (trust === "unverified") {
    const who = fromAddress && fromAddress.trim() ? fromAddress : "this sender";
    return `We couldn't confirm this came from ${who}. Only accept it if you expected it.`;
  }
  return null;
}

/** TWIN — everything that needs the user (nav badge, Home row): ready + held + failed. */
export function inboxAttentionCount(
  counts: InboxCounts | null | undefined,
): number {
  if (!counts) return 0;
  return counts.ready + counts.held + counts.failed + (counts.paused ?? 0);
}

/** TWIN — a count badge's text alternative. */
export function waitingLabel(n: number): string {
  return `${n} waiting`;
}

/** TWIN — an item's title: its subject, else the sender, else a neutral name. */
export function inboxItemTitle(
  subject: string | null | undefined,
  fromAddress: string | null | undefined,
): string {
  if (subject && subject.trim()) return subject;
  if (fromAddress && fromAddress.trim()) return fromAddress;
  return "Forwarded email";
}

/** TWIN — the bell heading for the two Email-in notification kinds; null for any other kind. */
export function inboxNotificationTitle(kind: string): string | null {
  switch (kind) {
    case "inbox":
      return "A forwarded email is ready to file";
    case "inbox_held":
      return "An email from an unknown sender is waiting";
    default:
      return null;
  }
}

/** TWIN — what the user may do with one appointment proposal, default first. */
export function proposalActions(kind: string, matched: boolean): ProposalAction[] {
  if (kind === "reschedule") return matched ? ["update", "add", "skip"] : ["add", "skip"];
  if (kind === "cancel") return matched ? ["cancel", "skip"] : ["skip"];
  if (kind === "cancel_series") return matched ? ["cancel_series", "cancel", "skip"] : ["skip"];
  // A new date for a series whose last visit was cancelled: a rebooked visit, or the open one moved.
  return kind === "new" && matched ? ["add", "update", "skip"] : ["add", "skip"];
}

/** TWIN */
export function defaultProposalAction(kind: string, matched: boolean): ProposalAction {
  return proposalActions(kind, matched)[0];
}

/** TWIN — an unknown action reads raw. */
export function proposalActionLabel(action: string, kind: string, matched: boolean): string {
  switch (action) {
    case "add":
      return kind === "reschedule" && matched ? "Add as new" : "Add to calendar";
    case "update":
      return "Update this event";
    case "cancel":
      return kind === "cancel_series" ? "Cancel only this visit" : "Cancel this event";
    case "cancel_series":
      return "Cancel the whole series";
    case "skip":
      return "Skip";
    default:
      return action;
  }
}

/** TWIN — the chip beside a trusted sender in Settings → Email in. */
export function trustedSenderChip(origin: string, confirmed: boolean): string {
  if (origin === "accepted") return "Added from Inbox";
  return confirmed ? "Confirmed" : "Pending";
}


// TWIN: Android ui/Inbox.kt ↔ iOS UI/Inbox.swift; tests: inbox.test.ts / EmailInSettingsTest / EmailInConsentTests.
export const EMAIL_IN_CONSENT_LABEL =
  "I agree to this US processing of emails I choose to forward, including health information.";
export const EMAIL_IN_SELF_HOSTED_CONSENT_LABEL =
  "I agree to the email processing described above, including health information.";
export const EMAIL_IN_ENABLE_LABEL =
  "Agree and turn on Email-in";
export const EMAIL_IN_NOT_NOW =
  "Not now";
export const EMAIL_IN_PAUSED_NOTE =
  "Email-in is paused until you review the current email-processing policy. Your existing Inbox items are still available.";
export const EMAIL_IN_PROCESSING_PAUSED_NOTE =
  "Email-in processing is paused. Your existing Inbox items are still available.";
export const EMAIL_IN_FORWARDING_CHANGED_NOTE =
  "Your forwarding address has changed. Update any forwarding rules to use your new address.";
export const EMAIL_IN_UNAVAILABLE_NOTE =
  "Email-in receiving is unavailable on this deployment. Your existing Inbox items are still available.";
export const EMAIL_IN_SENDERS_NOTE = "Confirmed and accepted senders can be processed automatically when sender checks pass. Other emails wait for your approval.";
export const EMAIL_IN_SETUP_OFF_NOTE =
  "Turn on Email-in to get your forwarding address, then add the address you will forward from.";

/** TWIN — a deliberate choice for the exact displayed policy; never infer historical consent. */
export function canSubmitProcessorConsent(
  version: string | null, fingerprint: string | null, setupAvailable: boolean, agreed: boolean, busy: boolean,
): boolean {
  return !!version?.trim() && /^[a-f0-9]{64}$/.test(fingerprint ?? "") && setupAvailable && agreed && !busy;
}

/** TWIN — freeze the reviewed pair and the binding being rotated in the request. */
export function processorConsentAction(
  action: "enable" | "rotate", version: string | null, fingerprint: string | null,
  previousAddressId: string | null, setupAvailable: boolean, agreed: boolean, busy: boolean,
): Schemas["InboundAddressAction"] | null {
  if (!canSubmitProcessorConsent(version, fingerprint, setupAvailable, agreed, busy)) return null;
  if (action === "rotate" && !previousAddressId?.trim()) return null;
  return {
    action,
    processor_consent: { accepted: true, version: version!, fingerprint: fingerprint! },
    ...(action === "rotate" ? { previous_address_id: previousAddressId } : {}),
  };
}

/** TWIN — acceptance never bypasses sender checks. */
export function trustedSenderExplanation(origin: string, confirmed: boolean, address: string): string {
  if (origin === "accepted") return "You chose to accept this sender. Emails can be processed automatically when sender checks pass.";
  if (confirmed) return "Emails from this confirmed address can be processed automatically when sender checks pass.";
  return `Check ${address} for a confirmation email and open its link. Until confirmed, emails from this sender wait for your approval.`;
}

// TWIN: Android ui/Inbox.kt ↔ iOS UI/Inbox.swift — "Add to your records".
// Copy is verbatim on every client.
export const RECORDS_HEADING = "Add to your records";
export const RECORDS_HINT = "Anything you add is saved when you file.";
export const RECORDS_ADD = "Add";
export const PRIVATE_RECORDS_NOTE = "Private items are filed as documents only.";
export const LINKED_FILE_LABEL = "Linked file";
export const EMAIL_FILE_LABEL = "This email";
export const NO_FILE_LABEL = "No file";
/** Client-only sentinel for an explicit "No file" choice; the wire sends null. */
export const NO_FILE = "none";

export type RecordKind = "appointment" | "claim" | "expense" | "medication";
export type RecordOp = "create" | "update";
export interface RecordMenuItem {
  kind: RecordKind;
  op: RecordOp;
  label: string;
}

const RECORD_MENU: readonly RecordMenuItem[] = [
  { kind: "appointment", op: "create", label: "New appointment" },
  { kind: "claim", op: "create", label: "New insurance claim" },
  { kind: "claim", op: "update", label: "Update an insurance claim" },
  { kind: "expense", op: "create", label: "New expense" },
  { kind: "expense", op: "update", label: "Update an expense" },
  { kind: "medication", op: "create", label: "New medication" },
  { kind: "medication", op: "update", label: "Change a medication" },
];

/** The Add menu: what the server advertises (`can_add`) AND the client's composed flag. */
export function recordMenuItems(
  canAdd: readonly string[],
  flagOn: (kind: RecordKind) => boolean,
): RecordMenuItem[] {
  return RECORD_MENU.filter(
    (item) => canAdd.includes(item.kind) && (item.kind === "appointment" || flagOn(item.kind)),
  );
}

export function recordDraftTitle(kind: RecordKind, op: RecordOp): string {
  switch (kind) {
    case "appointment":
      return "New appointment";
    case "claim":
      return op === "create" ? "New insurance claim" : "Insurance claim update";
    case "expense":
      return op === "create" ? "New expense" : "Expense update";
    case "medication":
      return op === "create" ? "New medication" : "Medication change";
  }
}

export const draftEditLabel = (title: string): string => `Edit ${title}`;
export const draftRemoveLabel = (title: string): string => `Remove ${title}`;

export type PickerKind = Exclude<RecordKind, "appointment">;
export function pickerTitle(kind: PickerKind): string {
  return kind === "claim" ? "Which claim?" : kind === "expense" ? "Which expense?" : "Which medication?";
}

/** Shown on an update card whose record isn't the "File to" person's — or, for a claim or an
 *  expense, the family's. The server would refuse the whole filing (409). */
export const RECORD_OTHER_PERSON = "That record is for someone else.";
/** On an update, no new file keeps the record's current link. */
export const KEEP_FILE_LABEL = "Keep current file";

export function pickerNoun(kind: PickerKind): string {
  return kind === "claim" ? "claims" : kind === "expense" ? "expenses" : "medications";
}
export function pickerEmpty(kind: PickerKind, name: string): string {
  return `No ${pickerNoun(kind)} for ${name}.`;
}

/** May an update of a record owned by `targetMemberId` be filed to `memberId`? */
export function updateTargetFits(
  kind: PickerKind,
  targetMemberId: string | null | undefined,
  memberId: string,
): boolean {
  return targetMemberId === memberId || (kind !== "medication" && targetMemberId == null);
}

/** May this draft be filed to `memberId`? A new record is made for whoever is picked at filing;
 *  an update must still fit its record's person (`updateTargetFits`). TWIN: Android
 *  ui/Inbox.kt ↔ iOS UI/Inbox.swift `draftFits` (each over its own draft type). */
export function draftFits(d: RecordDraft, memberId: string): boolean {
  return d.op === "create" || updateTargetFits(d.kind, d.target.member_id, memberId);
}

/** The server's 422 for an update that sets nothing and links no file (filing.py
 *  `NOTHING_TO_CHANGE`), verbatim — a client↔server twin, like "Nothing to file". */
export const NOTHING_TO_CHANGE = "Nothing to change";
/** The medication picker leaves private medications out: the Inbox never changes one. */
export const PRIVATE_MEDICATIONS_NOTE = "Private medications aren't listed. Change them from Medications.";

/** Missing, undefined, null and "" all say "blank". */
const blank = (v: unknown) => v === undefined || v === null || v === "";
const isRecord = (v: unknown): v is Record<string, unknown> =>
  typeof v === "object" && v !== null && !Array.isArray(v);

/** Whether two wire values say the same thing: blanks are one value, numbers compare as numbers,
 *  arrays element by element in order, objects key by key over both sides' keys (so a missing
 *  member is a blank one, and key order never matters). A number never equals a string. */
function same(a: unknown, b: unknown): boolean {
  if (blank(a) || blank(b)) return blank(a) && blank(b);
  if (Array.isArray(a) && Array.isArray(b)) return a.length === b.length && a.every((x, i) => same(x, b[i]));
  if (isRecord(a) && isRecord(b)) {
    return [...new Set([...Object.keys(a), ...Object.keys(b)])].every((k) => same(a[k], b[k]));
  }
  const scalar = (v: unknown) => typeof v === "number" || typeof v === "string" || typeof v === "boolean";
  return scalar(a) && typeof a === typeof b && a === b;
}

/** Some of an update body's fields; a cleared one may be an explicit null. */
export type Changes<T> = { [K in keyof T]?: T[K] | null };

/** What an update editor's body changes in the record it was opened on, field by field: only those
 *  fields go on the wire (`update`). A field cleared to blank is sent as an explicit null (or the
 *  editor's own ""): a key whose value is undefined would vanish from the JSON. The person and the
 *  link never ride an update, and nor does Keep private — the filing decides it.
 *  TWIN: Android ui/Inbox.kt ↔ iOS UI/Inbox.swift `changedFields`. */
export function changedFields<T extends object>(record: object, body: T): Changes<T> {
  const before = record as Record<string, unknown>;
  const out: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(body)) {
    if (key === "member_id" || key === "document_id" || key === "exclude_from_processing") continue;
    if (!same(value, before[key])) out[key] = value === undefined ? null : value;
  }
  return out as Changes<T>;
}

/** An update that sets nothing and links no file: the server refuses it (`NOTHING_TO_CHANGE`).
 *  `linkedFile` is the `file` the request sends for it (null = none); a medication links none.
 *  TWIN: Android ui/Inbox.kt ↔ iOS UI/Inbox.swift `changesNothing`. */
export function changesNothing(kind: PickerKind, changes: object, linkedFile: string | null): boolean {
  return Object.keys(changes).length === 0 && (kind === "medication" || linkedFile === null);
}

/** The Linked file select's no-new-file option. */
export function noFileLabel(isUpdate: boolean, hasCurrentFile: boolean): string {
  return isUpdate && hasCurrentFile ? KEEP_FILE_LABEL : NO_FILE_LABEL;
}

/** The first included attachment, else the email when kept, else no file. */
export function defaultLinkedFile(
  keepEmail: boolean,
  includedAttachmentIds: readonly string[],
): string | null {
  return includedAttachmentIds[0] ?? (keepEmail ? "email" : null);
}

/** The file a claim/expense draft links once the user's choice is checked against what is
 *  actually being filed — a stale choice falls back to the default, never goes on the wire. */
export function effectiveLinkedFile(
  choice: string | null | undefined,
  keepEmail: boolean,
  includedAttachmentIds: readonly string[],
): string | null {
  if (choice === NO_FILE) return null;
  if (choice === "email" && keepEmail) return "email";
  if (choice != null && choice !== "email" && includedAttachmentIds.includes(choice)) return choice;
  return defaultLinkedFile(keepEmail, includedAttachmentIds);
}

// ---------------------------------------------------------------------------------------------
// web-only
// ---------------------------------------------------------------------------------------------

/** Items grouped into SECTION_ORDER, empty sections dropped. */
export function groupBySection<T extends { status: string }>(
  items: readonly T[],
): { section: InboxSection; items: T[] }[] {
  return SECTION_ORDER.map((section) => ({
    section,
    items: items.filter((i) => inboxSection(i.status) === section),
  })).filter((g) => g.items.length > 0);
}

/** A proposal as the canonical event form's draft (title falls back to the clinician). */
export function proposalDraft(p: InboxProposal, memberId: string): EventDraft {
  return {
    member_id: memberId,
    scheduled_for: p.date,
    scheduled_time: p.time ?? null,
    title: p.title ?? p.clinician ?? null,
    location: p.location ?? null,
  };
}

export interface PartChoice {
  include: boolean;
  document_type: DocumentType;
  /** Used only to unlock a password-protected attachment at filing. */
  password?: string;
}

export interface ProposalChoice {
  action: ProposalAction;
  event_id?: string | null;
  /** Set once the user edited the proposal in the event form. */
  draft?: EventDraft;
}

/** Every kept attachment starts included, typed as the server suggested (else a letter). */
export function initialPartChoices(parts: readonly InboxPart[]): Record<string, PartChoice> {
  return Object.fromEntries(
    parts
      .filter((p) => p.kind === "attachment")
      .map((p) => [p.part_id, { include: true, document_type: p.suggested_type ?? "letter" }]),
  );
}

/**
 * What each proposal will do: the user's choice while the proposal still offers it, else the
 * default. The server matches a proposal with an appointment every time the email is read, so
 * the appointment always comes from the proposal on screen.
 */
export function proposalChoices(
  proposals: readonly InboxProposal[],
  chosen: Record<string, ProposalChoice> = {},
): Record<string, ProposalChoice> {
  return Object.fromEntries(
    proposals.map((p) => {
      const matched = p.match_event_id != null;
      const choice = chosen[p.proposal_id];
      const action =
        choice && proposalActions(p.kind, matched).includes(choice.action)
          ? choice.action
          : defaultProposalAction(p.kind, matched);
      return [p.proposal_id, { ...choice, action, event_id: p.match_event_id ?? null }];
    }),
  );
}

/**
 * A record added in "Add to your records", held in the filing form until File.
 * A new record's `body` is exactly what its canonical editor collected in draft mode. An
 * update keeps the record it was picked from, `target` (it supplies the id, and reopens the editor
 * on `target` with `changes` laid over it), and only what the editor changed in it:
 * `changes = changedFields(target, body)`, which is what the request sends. `file` is the
 * linked-file choice of a claim or expense (unset = the default).
 */
export type RecordDraft =
  | { key: string; kind: "appointment"; op: "create"; body: Schemas["InboxFileNewAppointment"] }
  | { key: string; kind: "claim"; op: "create"; file?: string | null; body: Schemas["InsuranceClaimCreate"] }
  | { key: string; kind: "claim"; op: "update"; target: Claim; file?: string | null; changes: Changes<Schemas["InsuranceClaimUpdate"]> }
  | { key: string; kind: "expense"; op: "create"; file?: string | null; body: Schemas["MedicalExpenseCreate"] }
  | { key: string; kind: "expense"; op: "update"; target: Expense; file?: string | null; changes: Changes<Schemas["MedicalExpenseUpdate"]> }
  | { key: string; kind: "medication"; op: "create"; body: SupplementCreateBody }
  | { key: string; kind: "medication"; op: "update"; target: Supplement; changes: Changes<SupplementUpdateBody> };

/** An update draft the server would refuse with `NOTHING_TO_CHANGE`: it changes nothing and its
 *  request links no file — `effectiveLinkedFile` over what is filed now, as `buildFileRequest`
 *  sends it. A new record is never one. */
export function draftChangesNothing(
  d: RecordDraft,
  keepEmail: boolean,
  includedAttachmentIds: readonly string[],
): boolean {
  if (d.op !== "update") return false;
  const file = d.kind === "medication" ? null : effectiveLinkedFile(d.file, keepEmail, includedAttachmentIds);
  return changesNothing(d.kind, d.changes, file);
}

/** The kept attachments being filed (`include !== false`), in the item's own order. */
export function includedPartIds(
  parts: Record<string, PartChoice>,
  partOrder: readonly string[],
): string[] {
  return partOrder.filter((id) => parts[id] !== undefined && parts[id].include !== false);
}

/** The POST …/inbox/{id}/file body. An edited draft rides only on add/update. */
export function buildFileRequest(input: {
  memberId: string;
  keepEmail: boolean;
  private: boolean;
  parts: Record<string, PartChoice>;
  proposals: Record<string, ProposalChoice>;
  /** "Add to your records" drafts; a private filing sends none and keeps them. */
  records?: readonly RecordDraft[];
  /** The item's part ids in its own order — a Record lists integer-like ids ("2") before
   *  "1.2", and a claim's default file is the FIRST included attachment as listed. */
  partOrder?: readonly string[];
}): Schemas["InboxFileRequest"] {
  const records = input.private ? [] : (input.records ?? []);
  const included = includedPartIds(input.parts, input.partOrder ?? Object.keys(input.parts));
  const file = (choice: string | null | undefined) =>
    effectiveLinkedFile(choice, input.keepEmail, included);
  return {
    member_id: input.memberId,
    keep_email: input.keepEmail,
    private: input.private,
    parts: Object.entries(input.parts).map(([part_id, c]) => ({
      part_id,
      include: c.include,
      document_type: c.document_type,
      ...(c.password !== undefined ? { password: c.password } : {}),
    })),
    appointments: Object.entries(input.proposals).map(([proposal_id, saved]) => {
      const c: ProposalChoice = input.private ? { action: "skip" } : saved;
      return {
        proposal_id,
        action: c.action,
        event_id: c.action === "add" || c.action === "skip" ? null : (c.event_id ?? null),
        ...(c.draft && (c.action === "add" || c.action === "update")
          ? {
              date: c.draft.scheduled_for,
              time: c.draft.scheduled_time,
              title: c.draft.title,
              location: c.draft.location,
            }
          : {}),
      };
    }),
    new_appointments: records.flatMap((d) => (d.kind === "appointment" ? [d.body] : [])),
    claims: records.flatMap((d) =>
      d.kind !== "claim"
        ? []
        : [
            d.op === "create"
              ? { claim_id: null, file: file(d.file), create: d.body }
              : { claim_id: d.target.id, file: file(d.file), update: d.changes },
          ],
    ),
    expenses: records.flatMap((d) =>
      d.kind !== "expense"
        ? []
        : [
            d.op === "create"
              ? { expense_id: null, file: file(d.file), create: d.body }
              : { expense_id: d.target.id, file: file(d.file), update: d.changes },
          ],
    ),
    // The ONE cast: the generated SupplementCreate/SupplementUpdate mark the server-defaulted
    // `frequency` and `reminder_days_before` required, and the dialog never sends them. A new
    // medication is for the person picked NOW, which may have changed since the draft was made.
    medications: records.flatMap((d) =>
      d.kind !== "medication"
        ? []
        : [
            d.op === "create"
              ? { supplement_id: null, create: { ...d.body, member_id: input.memberId, kind: "medication" } }
              : { supplement_id: d.target.id, update: d.changes },
          ],
    ) as Schemas["InboxFileMedication"][],
  };
}

/** A filing with the reviews the person answered "Add another" to, by the medication's position in the
 *  request. TWIN: Android ui/Inbox.kt ↔ iOS Screens/InboxScreen.swift `confirmingMedications`. */
export function confirmingMedications(
  req: Schemas["InboxFileRequest"],
  reviews: Readonly<Record<number, DuplicateReview>>,
): Schemas["InboxFileRequest"] {
  return {
    ...req,
    medications: (req.medications ?? []).map((m, i) => ({
      ...m,
      ...(m.create ? { create: confirmingDuplicate(m.create, reviews[i] ?? null) } : {}),
      ...(m.update ? { update: confirmingDuplicate(m.update, reviews[i] ?? null) } : {}),
    })),
  };
}

/** Which medication of a refused filing needs its duplicate review: null for any other refusal. */
export function reviewedMedication(error: unknown, memberId: string): { position: number; review: DuplicateReview } | null {
  const review = duplicateReview(error, { member_id: memberId, kind: "medication" });
  const position = (error as { detail?: { medication?: unknown } } | null)?.detail?.medication;
  return review && typeof position === "number" ? { position, review } : null;
}

/** Files with those reviews. When the entries one was confirmed against are gone there is nothing left
 *  to review, so it goes again without that confirmation (`sendRegimen`'s rule). */
export async function sendFiling<R>(
  req: Schemas["InboxFileRequest"],
  reviews: Readonly<Record<number, DuplicateReview>>,
  send: (req: Schemas["InboxFileRequest"]) => Promise<R>,
): Promise<R> {
  try {
    return await send(confirmingMedications(req, reviews));
  } catch (error) {
    const refused = reviewedMedication(error, req.member_id);
    if (!refused || refused.review.candidates.length > 0 || !(refused.position in reviews)) throw error;
    const { [refused.position]: _gone, ...rest } = reviews;
    return sendFiling(req, rest, send);
  }
}

/** Mirrors the server's 422 "Nothing to file": no email, no attachment, every appointment
 *  skipped, no record. */
export function nothingToFile(req: Schemas["InboxFileRequest"]): boolean {
  const anyPart = (req.parts ?? []).some((p) => p.include !== false);
  const anyAppointment = (req.appointments ?? []).some((a) => a.action !== "skip");
  const anyRecord = [req.new_appointments, req.claims, req.expenses, req.medications].some(
    (list) => (list ?? []).length > 0,
  );
  return req.keep_email === false && !anyPart && !anyAppointment && !anyRecord;
}
