import * as consent from "./inbox";
/**
 * Email in — the Inbox twin. Every TWIN vector below is the canonical table, pinned identically in Android `TwinLogicTest.kt` and iOS `TwinLogicTests.swift`.
 * Twin files: web lib/inbox.ts ↔ android ui/Inbox.kt ↔ ios UI/Inbox.swift — change all three
 * together. Describe blocks marked "web-only" cover web-only helpers.
 */
import { describe, expect, it } from "vitest";
import type { SupplementUpdateBody } from "@/components/AddSupplementDialog";
import type { Claim, Expense } from "@/lib/insurance";
import type { Schemas } from "@/lib/schema";
import type { Supplement } from "@/lib/types";
import {
  ATTACHMENTS_UNSCANNED_NOTE,
  EMAIL_FILE_LABEL,
  KEEP_FILE_LABEL,
  LINKED_FILE_LABEL,
  NOTHING_TO_CHANGE,
  NO_FILE,
  NO_FILE_LABEL,
  PRIVATE_MEDICATIONS_NOTE,
  reviewedMedication,
  sendFiling,
  PRIVATE_PROPOSALS_NOTE,
  PRIVATE_RECORDS_NOTE,
  RECORDS_ADD,
  RECORDS_HEADING,
  RECORDS_HINT,
  RECORD_OTHER_PERSON,
  SECTION_ORDER,
  buildFileRequest,
  changedFields,
  changesNothing,
  defaultLinkedFile,
  defaultProposalAction,
  deletesInDays,
  deletesInLabel,
  draftChangesNothing,
  draftEditLabel,
  draftFits,
  draftRemoveLabel,
  dropReasonLabel,
  effectiveLinkedFile,
  groupBySection,
  homeInboxLine,
  inboxAttentionCount,
  inboxItemTitle,
  inboxNotificationTitle,
  inboxSection,
  includedPartIds,
  initialPartChoices,
  proposalChoices,
  labHintLabel,
  noFileLabel,
  nothingToFile,
  pickerEmpty,
  pickerNoun,
  pickerTitle,
  proposalActionLabel,
  proposalActions,
  proposalDraft,
  proposalKindLabel,
  proposalZoneNote,
  recordDraftTitle,
  recordMenuItems,
  sectionLabel,
  trustNote,
  trustedSenderChip,
  updateTargetFits,
  waitingLabel,
  type InboxPart,
  type InboxProposal,
  type PartChoice,
  type PickerKind,
  type RecordDraft,
  type RecordKind,
} from "./inbox";

const DAY = 86_400_000;
const NOW = 1_790_000_000_000;

describe("inbox twin — deletesInDays / deletesInLabel (TWIN)", () => {
  // [expiresAtMs, expected days]
  const DAYS: [number, number][] = [
    [NOW - 5000, 0],
    [NOW - 1, 0],
    [NOW, 0],
    [NOW + 1, 1],
    [NOW + DAY, 1],
    [NOW + DAY + 1, 2],
    [NOW + 30 * DAY, 30],
  ];
  it.each(DAYS)("expires at %d → %d days", (expires, days) => {
    expect(deletesInDays(expires, NOW)).toBe(days);
  });

  const LABELS: [number, string][] = [
    [-3, "Deletes today"],
    [0, "Deletes today"],
    [1, "Deletes tomorrow"],
    [2, "Deletes in 2 days"],
    [30, "Deletes in 30 days"],
  ];
  it.each(LABELS)("%d days → %s", (days, label) => {
    expect(deletesInLabel(days)).toBe(label);
  });
});

describe("inbox twin — sections (TWIN)", () => {
  const SECTIONS: [string, string][] = [
    ["ready", "ready"],
    ["held", "held"],
    ["failed", "failed"],
    ["received", "processing"],
    ["processing", "processing"],
    ["filed", "processing"],
    ["weird", "processing"],
  ];
  it.each(SECTIONS)("status %s → section %s", (status, section) => {
    expect(inboxSection(status)).toBe(section);
  });

  it("orders the sections", () => {
    expect([...SECTION_ORDER]).toEqual(["ready", "held", "failed", "paused", "processing"]);
  });

  const HEADINGS: [string, string][] = [
    ["ready", "Ready to file"],
    ["held", "From an unknown sender"],
    ["failed", "Couldn't read"],
    ["processing", "Reading…"],
    ["weird", "weird"],
  ];
  it.each(HEADINGS)("section %s → heading %s", (section, heading) => {
    expect(sectionLabel(section)).toBe(heading);
  });
});

describe("inbox twin — labels (TWIN)", () => {
  it("keeps the unscanned attachment disclosure identical across clients", () => {
    expect(ATTACHMENTS_UNSCANNED_NOTE).toBe(
      "This server doesn't check attachments for viruses. Only open files you were expecting.",
    );
  });

  it("pins the private proposals note (TWIN)", () => {
    expect(PRIVATE_PROPOSALS_NOTE).toBe("A private item doesn't add appointments to the calendar. Add one yourself if you need it.");
  });

  const LAB: [number, string | null][] = [
    [-2, null],
    [0, null],
    [1, "About 1 lab value found"],
    [6, "About 6 lab values found"],
  ];
  it.each(LAB)("lab hint %d → %s", (n, label) => {
    expect(labHintLabel(n)).toBe(label);
  });

  const DROP: [string | null, string][] = [
    ["logo", "Logo or signature image"],
    ["tracking_pixel", "Tracking image"],
    ["signature", "Email signature file"],
    ["vcard", "Contact card"],
    ["too_many_parts", "Too many attachments"],
    ["infected", "Blocked by the virus check"],
    ["blocked_type", "Blocked: this file type can run code"],
    ["blocked_container", "Blocked: it may contain files that run code"],
    ["unscanned", "Couldn't be checked for viruses"],
    [null, "Left out"],
    ["weird", "weird"],
    ["constructor", "constructor"],
  ];
  it.each(DROP)("drop reason %s → %s", (reason, label) => {
    expect(dropReasonLabel(reason)).toBe(label);
  });

  const KIND: [string, string][] = [
    ["new", "New appointment"],
    ["reschedule", "Changed appointment"],
    ["cancel", "Cancelled appointment"],
    ["cancel_series", "Cancelled repeating appointment"],
    ["weird", "weird"],
  ];
  it.each(KIND)("proposal kind %s → %s", (kind, label) => {
    expect(proposalKindLabel(kind)).toBe(label);
  });

  const HOME: [number, string | null][] = [
    [0, null],
    [1, "1 forwarded email to file"],
    [3, "3 forwarded emails to file"],
  ];
  it.each(HOME)("home line %d → %s", (n, line) => {
    expect(homeInboxLine(n)).toBe(line);
  });

  const UNKNOWN = "From an unknown sender. We haven't opened it.";
  const THIS_SENDER =
    "We couldn't confirm this came from this sender. Only accept it if you expected it.";
  const TRUST: [string | null, string | null, string | null][] = [
    ["unknown", "x@example.com", UNKNOWN],
    ["unknown", null, UNKNOWN],
    [
      "unverified",
      "maya@example.com",
      "We couldn't confirm this came from maya@example.com. Only accept it if you expected it.",
    ],
    ["unverified", null, THIS_SENDER],
    ["unverified", "", THIS_SENDER],
    ["trusted", "a@example.com", null],
    [null, null, null],
  ];
  it.each(TRUST)("trust %s from %s → %s", (trust, from, note) => {
    expect(trustNote(trust, from)).toBe(note);
  });

  const WAITING: [number, string][] = [
    [1, "1 waiting"],
    [4, "4 waiting"],
  ];
  it.each(WAITING)("badge text %d → %s", (n, text) => {
    expect(waitingLabel(n)).toBe(text);
  });

  const TITLE: [string | null, string | null, string][] = [
    ["Your results", "clinic@example.com", "Your results"],
    ["", "clinic@example.com", "clinic@example.com"],
    ["  ", null, "Forwarded email"],
    [null, null, "Forwarded email"],
  ];
  it.each(TITLE)("title from subject %j / sender %j → %s", (subject, from, title) => {
    expect(inboxItemTitle(subject, from)).toBe(title);
  });

  const NOTIFICATION: [string, string | null][] = [
    ["inbox", "A forwarded email is ready to file"],
    ["inbox_held", "An email from an unknown sender is waiting"],
    ["support", null],
  ];
  it.each(NOTIFICATION)("notification %s → %s", (kind, title) => {
    expect(inboxNotificationTitle(kind)).toBe(title);
  });

  const CHIP: [string, boolean, string][] = [
    ["accepted", true, "Added from Inbox"],
    ["accepted", false, "Added from Inbox"],
    ["own", true, "Confirmed"],
    ["own", false, "Pending"],
  ];
  it.each(CHIP)("sender %s (confirmed %s) → %s", (origin, confirmed, chip) => {
    expect(trustedSenderChip(origin, confirmed)).toBe(chip);
  });
});

describe("inbox twin — proposalZoneNote (TWIN)", () => {
  // web lib/inbox.ts ↔ Android ui/Inbox.kt ↔ iOS UI/Inbox.swift.
  const ZONES: [string | null, string | null, string | null][] = [
    ["America/New_York", "Europe/London", "New York time"],
    ["Europe/London", "Europe/London", null],
    [null, "Europe/London", null],
    ["America/Argentina/Buenos_Aires", "Europe/Berlin", "Buenos Aires time"],
    ["Europe/London", null, null],
  ];
  it.each(ZONES)("proposal zone %s / account zone %s → %s", (tz, accountTz, note) => {
    expect(proposalZoneNote(tz, accountTz)).toBe(note);
  });

  it.each(["", " \t\r\n"])("suppresses the note for a blank zone %j", (blank) => {
    expect(proposalZoneNote(blank, "Europe/London")).toBeNull();
    expect(proposalZoneNote("Europe/London", blank)).toBeNull();
  });
});

describe("inbox twin — counts and proposal actions (TWIN)", () => {
  it("counts ready + held + failed, never processing", () => {
    expect(inboxAttentionCount({ ready: 2, held: 1, failed: 1, processing: 5, paused: 0 })).toBe(4);
    expect(inboxAttentionCount({ ready: 0, held: 0, failed: 0, processing: 3, paused: 0 })).toBe(0);
    expect(inboxAttentionCount(null)).toBe(0);
  });

  // [kind, matched, actions, default]
  const ACTIONS: [string, boolean, string[], string][] = [
    ["new", false, ["add", "skip"], "add"],
    ["new", true, ["add", "update", "skip"], "add"],
    ["reschedule", true, ["update", "add", "skip"], "update"],
    ["reschedule", false, ["add", "skip"], "add"],
    ["cancel", true, ["cancel", "skip"], "cancel"],
    ["cancel", false, ["skip"], "skip"],
    ["cancel_series", true, ["cancel_series", "cancel", "skip"], "cancel_series"],
    ["cancel_series", false, ["skip"], "skip"],
    ["weird", false, ["add", "skip"], "add"],
  ];
  it.each(ACTIONS)("%s (matched %s) → %j, default %s", (kind, matched, actions, dflt) => {
    expect(proposalActions(kind, matched)).toEqual(actions);
    expect(defaultProposalAction(kind, matched)).toBe(dflt);
  });

  // [action, kind, matched, label]
  const ACTION_LABELS: [string, string, boolean, string][] = [
    ["add", "new", false, "Add to calendar"],
    ["add", "reschedule", true, "Add as new"],
    ["add", "reschedule", false, "Add to calendar"],
    ["update", "reschedule", true, "Update this event"],
    ["cancel", "cancel", true, "Cancel this event"],
    ["cancel", "cancel_series", true, "Cancel only this visit"],
    ["cancel_series", "cancel_series", true, "Cancel the whole series"],
    ["skip", "new", false, "Skip"],
    ["weird", "new", false, "weird"],
  ];
  it.each(ACTION_LABELS)("%s on %s (matched %s) → %s", (action, kind, matched, label) => {
    expect(proposalActionLabel(action, kind, matched)).toBe(label);
  });
});

describe("inbox twin — add to your records (TWIN)", () => {
  it("pins the copy", () => {
    expect({
      RECORDS_HEADING,
      RECORDS_HINT,
      RECORDS_ADD,
      PRIVATE_RECORDS_NOTE,
      LINKED_FILE_LABEL,
      EMAIL_FILE_LABEL,
      NO_FILE_LABEL,
      NO_FILE,
      KEEP_FILE_LABEL,
      RECORD_OTHER_PERSON,
      NOTHING_TO_CHANGE,
      PRIVATE_MEDICATIONS_NOTE,
    }).toEqual({
      RECORDS_HEADING: "Add to your records",
      RECORDS_HINT: "Anything you add is saved when you file.",
      RECORDS_ADD: "Add",
      PRIVATE_RECORDS_NOTE: "Private items are filed as documents only.",
      LINKED_FILE_LABEL: "Linked file",
      EMAIL_FILE_LABEL: "This email",
      NO_FILE_LABEL: "No file",
      NO_FILE: "none",
      KEEP_FILE_LABEL: "Keep current file",
      RECORD_OTHER_PERSON: "That record is for someone else.",
      // The server's own 422 detail (filing.py), verbatim — like "Nothing to file".
      NOTHING_TO_CHANGE: "Nothing to change",
      PRIVATE_MEDICATIONS_NOTE: "Private medications aren't listed. Change them from Medications.",
    });
  });

  // An update sends only what the person changed (V1–V11), pinned identically in TwinLogicTest.kt /
  // TwinLogicTests.swift. Compared as maps: key order is not asserted. Strict, so a clear that
  // would vanish from the JSON (an undefined value) can't pass for an explicit null.
  type Wire = Record<string, unknown>;
  const CHANGED: [string, Wire, Wire, Wire][] = [
    [
      "V1",
      { id: "c1", provider: "City Hospital", status: "submitted", billed_amount: 240, currency: "USD" },
      { provider: "City Hospital", status: "paid", billed_amount: 240, currency: "USD" },
      { status: "paid" },
    ],
    ["V2", { billed_amount: 240, policy_id: "p1" }, { billed_amount: null, policy_id: null }, { billed_amount: null, policy_id: null }],
    ["V3", { notes: null }, { notes: "" }, {}],
    ["V4", { claim_number: "A1" }, { claim_number: "" }, { claim_number: "" }],
    ["V5", { amount: 40 }, { amount: 40.0 }, {}],
    [
      "V6",
      { schedule: { pattern: "daily", slots: [{ time: "08:00", label: null }], tz: null } },
      { schedule: { slots: [{ time: "08:00" }], pattern: "daily" } },
      {},
    ],
    ["V7", { reminder_times: ["08:00", "20:00"] }, { reminder_times: ["20:00", "08:00"] }, { reminder_times: ["20:00", "08:00"] }],
    [
      "V8",
      { member_id: "m1", document_id: "d1", exclude_from_processing: true, name: "Metformin" },
      { member_id: "m2", document_id: null, exclude_from_processing: false, name: "Metformin" },
      {},
    ],
    ["V9", { dose: 500 }, { dose: "500" }, { dose: "500" }],
    ["V10", { id: "s1", created_at: "2026-10-01T00:00:00Z", name: "A" }, { name: "B" }, { name: "B" }],
    ["V11", {}, { currency: "EUR" }, { currency: "EUR" }],
  ];
  it.each(CHANGED)("changedFields %s", (_vector, record, body, changes) => {
    expect(changedFields(record, body)).toStrictEqual(changes);
  });

  it("sends a cleared field as an explicit null, never as a key the JSON drops", () => {
    const changes = changedFields({ notes: "Physio" }, { notes: undefined });
    expect(changes).toStrictEqual({ notes: null });
    expect(JSON.parse(JSON.stringify(changes))).toEqual({ notes: null });
  });

  // [kind, changes, the file the request links, changesNothing]
  const NOTHING: [PickerKind, Wire, string | null, boolean][] = [
    ["medication", {}, null, true],
    // A medication change links no file, so a linked-file value never rescues an empty change.
    ["medication", {}, "email", true],
    ["medication", { dose: 2 }, null, false],
    ["claim", {}, "email", false],
    ["claim", {}, null, true],
    ["expense", { notes: null }, null, false],
    ["expense", {}, "1.2", false],
  ];
  it.each(NOTHING)("changesNothing(%s, %j, %s) → %s", (kind, changes, linkedFile, nothing) => {
    expect(changesNothing(kind, changes, linkedFile)).toBe(nothing);
  });

  // The list-noun, record-scope and no-file vectors, pinned identically in TwinLogicTest.kt /
  // TwinLogicTests.swift.
  it("names the picker lists (pickerNoun) and builds the empty line from them", () => {
    expect(pickerNoun("claim")).toBe("claims");
    expect(pickerNoun("expense")).toBe("expenses");
    expect(pickerNoun("medication")).toBe("medications");
    expect(pickerEmpty("expense", "Alex")).toBe("No expenses for Alex.");
  });

  // [kind, the record's member_id, the "File to" person, fits]
  const FITS: [PickerKind, string | null, string, boolean][] = [
    ["claim", null, "m1", true],
    ["claim", "m1", "m1", true],
    ["claim", "m2", "m1", false],
    ["expense", null, "m1", true],
    ["medication", "m1", "m1", true],
    ["medication", null, "m1", false],
    ["medication", "m2", "m1", false],
  ];
  it.each(FITS)("updateTargetFits(%s, %s, %s) → %s", (kind, target, member, fits) => {
    expect(updateTargetFits(kind, target, member)).toBe(fits);
  });

  const NO_FILE_LABELS: [boolean, boolean, string][] = [
    [false, false, "No file"],
    [false, true, "No file"],
    [true, false, "No file"],
    [true, true, "Keep current file"],
  ];
  it.each(NO_FILE_LABELS)("noFileLabel(%s, %s) → %s", (isUpdate, hasCurrentFile, label) => {
    expect(noFileLabel(isUpdate, hasCurrentFile)).toBe(label);
  });

  // Verbatim.
  const DEFAULT: [boolean, string[], string | null][] = [
    [true, ["2"], "2"],
    [true, [], "email"],
    [false, [], null],
    [false, ["2", "3"], "2"],
  ];
  it.each(DEFAULT)("defaultLinkedFile(%s, %j) → %s", (keepEmail, ids, file) => {
    expect(defaultLinkedFile(keepEmail, ids)).toBe(file);
  });

  const EFFECTIVE: [string | null, boolean, string[], string | null][] = [
    ["none", true, ["2"], null],
    ["email", true, ["2"], "email"],
    ["email", false, ["2"], "2"],
    ["3", true, ["2"], "2"], // stale part falls back
    [null, false, [], null],
  ];
  it.each(EFFECTIVE)("effectiveLinkedFile(%s, %s, %j) → %s", (choice, keepEmail, ids, file) => {
    expect(effectiveLinkedFile(choice, keepEmail, ids)).toBe(file);
  });

  const ALL = ["appointment", "claim", "expense", "medication"];
  const insuranceOff = (kind: RecordKind) => kind !== "claim" && kind !== "expense";
  const labels = (canAdd: string[], flagOn: (kind: RecordKind) => boolean) =>
    recordMenuItems(canAdd, flagOn).map((item) => item.label);

  it("lists the Add menu in order from can_add AND the composed flags", () => {
    expect(labels(ALL, () => true)).toEqual([
      "New appointment",
      "New insurance claim",
      "Update an insurance claim",
      "New expense",
      "Update an expense",
      "New medication",
      "Change a medication",
    ]);
    expect(labels(ALL, insuranceOff)).toEqual(["New appointment", "New medication", "Change a medication"]);
    expect(recordMenuItems([], () => true)).toEqual([]);
  });

  it("offers only what the server advertises, and never gates an appointment on a flag", () => {
    expect(labels(["appointment", "medication"], () => true)).toEqual([
      "New appointment",
      "New medication",
      "Change a medication",
    ]);
    expect(labels(["appointment"], () => false)).toEqual(["New appointment"]);
    expect(recordMenuItems(["claim"], () => true)).toEqual([
      { kind: "claim", op: "create", label: "New insurance claim" },
      { kind: "claim", op: "update", label: "Update an insurance claim" },
    ]);
  });

  const TITLES: [RecordKind, "create" | "update", string][] = [
    ["appointment", "create", "New appointment"],
    ["claim", "create", "New insurance claim"],
    ["claim", "update", "Insurance claim update"],
    ["expense", "create", "New expense"],
    ["expense", "update", "Expense update"],
    ["medication", "create", "New medication"],
    ["medication", "update", "Medication change"],
  ];
  it.each(TITLES)("recordDraftTitle(%s, %s) → %s", (kind, op, title) => {
    expect(recordDraftTitle(kind, op)).toBe(title);
  });

  it("names a draft card's buttons after the card", () => {
    expect(recordDraftTitle("claim", "update")).toBe("Insurance claim update");
    expect(draftRemoveLabel(recordDraftTitle("expense", "create"))).toBe("Remove New expense");
    expect(draftEditLabel(recordDraftTitle("medication", "update"))).toBe("Edit Medication change");
  });

  it("titles the pickers and says when one is empty", () => {
    expect(["claim", "expense", "medication"].map((k) => pickerTitle(k as "claim"))).toEqual([
      "Which claim?",
      "Which expense?",
      "Which medication?",
    ]);
    expect(pickerEmpty("medication", "Alex")).toBe("No medications for Alex.");
    expect(pickerEmpty("claim", "Alex")).toBe("No claims for Alex.");
    expect(pickerEmpty("expense", "Alex")).toBe("No expenses for Alex.");
  });
});

// --- web-only helpers -------------------------------------------------------------------

const part = (over: Partial<InboxPart>): InboxPart => ({
  part_id: "2",
  filename: "results.pdf",
  content_type: "application/pdf",
  size: 1000,
  kind: "attachment",
  drop_reason: null,
  password_needed: false,
  infected: false,
  suggested_type: null,
  lab_hint: 0,
  ...over,
});

const proposal = (over: Partial<InboxProposal>): InboxProposal => ({
  proposal_id: "txt:0",
  kind: "new",
  date: "2026-10-14",
  time: "10:40",
  end_time: null,
  tz: "Europe/London",
  title: null,
  clinician: "Dr Patel",
  location: "Outpatients B",
  confidence: 0.9,
  source: "text",
  match_event_id: null,
  ...over,
});

describe("groupBySection (web-only)", () => {
  it("keeps section order and drops empty sections", () => {
    const groups = groupBySection([
      { id: "a", status: "processing" },
      { id: "b", status: "held" },
      { id: "c", status: "ready" },
      { id: "d", status: "ready" },
    ]);
    expect(groups.map((g) => [g.section, g.items.map((i) => i.id)])).toEqual([
      ["ready", ["c", "d"]],
      ["held", ["b"]],
      ["processing", ["a"]],
    ]);
  });
});

describe("filing request (web-only)", () => {
  it("sends cleared fields as explicit null for edited add/update proposals", () => {
    const body = buildFileRequest({
      memberId: "m",
      keepEmail: false,
      private: false,
      parts: {},
      proposals: {
        edited: {
          action: "update",
          event_id: "evt",
          draft: {
            member_id: "m",
            scheduled_for: "2026-10-15",
            scheduled_time: null,
            title: null,
            location: null,
          },
        },
        unedited: { action: "add" },
      },
    });
    expect(JSON.parse(JSON.stringify(body.appointments))).toEqual([
      {
        proposal_id: "edited",
        action: "update",
        event_id: "evt",
        date: "2026-10-15",
        time: null,
        title: null,
        location: null,
      },
      { proposal_id: "unedited", action: "add", event_id: null },
    ]);
  });

  it("carries the optional attachment password without adding one to other parts", () => {
    const body = buildFileRequest({
      memberId: "m",
      keepEmail: false,
      private: false,
      parts: {
        locked: { include: true, document_type: "lab_report", password: "test-password" },
        ordinary: { include: true, document_type: "letter" },
      },
      proposals: {},
    });
    expect(JSON.parse(JSON.stringify(body.parts))).toEqual([
      { part_id: "locked", include: true, document_type: "lab_report", password: "test-password" },
      { part_id: "ordinary", include: true, document_type: "letter" },
    ]);
  });

  it.each(["cancel", "cancel_series", "skip"] as const)("omits a stale draft when the action becomes %s", (action) => {
    const body = buildFileRequest({
      memberId: "m",
      keepEmail: false,
      private: false,
      parts: {},
      proposals: {
        p: { action, event_id: "evt", draft: proposalDraft(proposal({}), "m") },
      },
    });
    expect(body.appointments).toEqual([
      { proposal_id: "p", action, event_id: action === "skip" ? null : "evt" },
    ]);
    expect(nothingToFile(body)).toBe(action === "skip");
  });

  it("seeds attachment choices from the suggested type, skipping dropped and ics parts", () => {
    const choices = initialPartChoices([
      part({ part_id: "2", suggested_type: "lab_report" }),
      part({ part_id: "3", suggested_type: null }),
      part({ part_id: "4", kind: "dropped", drop_reason: "logo" }),
      part({ part_id: "5", kind: "ics", filename: "invite.ics" }),
    ]);
    expect(choices).toEqual({
      "2": { include: true, document_type: "lab_report" },
      "3": { include: true, document_type: "letter" },
    });
  });

  it("drafts a proposal for the canonical event form", () => {
    expect(proposalDraft(proposal({}), "mem_1")).toEqual({
      member_id: "mem_1",
      scheduled_for: "2026-10-14",
      scheduled_time: "10:40",
      title: "Dr Patel",
      location: "Outpatients B",
    });
    expect(proposalDraft(proposal({ title: "Eye clinic", time: null }), "mem_1").title).toBe(
      "Eye clinic",
    );
  });

  it("follows the appointment the server matches now, not the one the form opened with", () => {
    const cancel = proposal({ proposal_id: "txt:1", kind: "cancel", match_event_id: null });
    const skipped = proposalChoices([cancel]);
    expect(skipped["txt:1"]).toEqual({ action: "skip", event_id: null });
    const matched = { ...cancel, match_event_id: "evt_9" };
    const chosen = { "txt:1": { ...skipped["txt:1"], action: "cancel" as const } };
    expect(proposalChoices([matched], chosen)["txt:1"]).toEqual({ action: "cancel", event_id: "evt_9" });
    // The appointment is gone again: "Cancel this event" is no longer offered.
    expect(proposalChoices([cancel], chosen)["txt:1"]).toEqual({ action: "skip", event_id: null });
  });

  it("builds the InboxFileRequest, carrying an edited draft only for add/update", () => {
    const proposals = proposalChoices([
      proposal({ proposal_id: "txt:0" }),
      proposal({ proposal_id: "ics:3:0", kind: "reschedule", match_event_id: "evt_9" }),
      proposal({ proposal_id: "txt:1", kind: "cancel", match_event_id: null }),
    ]);
    proposals["txt:0"] = {
      ...proposals["txt:0"],
      draft: {
        member_id: "mem_1",
        scheduled_for: "2026-10-15",
        scheduled_time: "11:00",
        title: "Diabetes review",
        location: "Room 4",
      },
    };
    const body = buildFileRequest({
      memberId: "mem_2",
      keepEmail: true,
      private: false,
      parts: { "2": { include: false, document_type: "letter" } },
      proposals,
    });
    expect(body).toEqual({
      member_id: "mem_2",
      keep_email: true,
      private: false,
      parts: [{ part_id: "2", include: false, document_type: "letter" }],
      appointments: [
        {
          proposal_id: "txt:0",
          action: "add",
          event_id: null,
          date: "2026-10-15",
          time: "11:00",
          title: "Diabetes review",
          location: "Room 4",
        },
        { proposal_id: "ics:3:0", action: "update", event_id: "evt_9" },
        { proposal_id: "txt:1", action: "skip", event_id: null },
      ],
      new_appointments: [],
      claims: [],
      expenses: [],
      medications: [],
    });
  });

  it("knows when there is nothing to file", () => {
    const base = { memberId: "m", private: false, proposals: {} };
    expect(
      nothingToFile(
        buildFileRequest({ ...base, keepEmail: false, parts: { "2": { include: false, document_type: "letter" } } }),
      ),
    ).toBe(true);
    expect(nothingToFile(buildFileRequest({ ...base, keepEmail: true, parts: {} }))).toBe(false);
    expect(
      nothingToFile(
        buildFileRequest({ ...base, keepEmail: false, parts: { "2": { include: true, document_type: "letter" } } }),
      ),
    ).toBe(false);
    expect(
      nothingToFile(
        buildFileRequest({
          ...base,
          keepEmail: false,
          parts: {},
          proposals: { "txt:0": { action: "add", event_id: null } },
        }),
      ),
    ).toBe(false);
  });
});


describe("proposal title fallback (TWIN)", () => {
  it.each([
    [null, "Fixture clinician", "Fixture clinician"],
    ["", "Fixture clinician", ""],
    ["Fixture title", "Fixture clinician", "Fixture title"],
    [null, null, null],
  ])("preserves nullable and empty titles (%#)", (title, clinician, expected) => {
    expect(proposalDraft(proposal({ title, clinician }), "m1").title).toBe(expected);
  });
});


describe("private filing request", () => {
  it("skips all choices and keeps the original choices for a non-private request", () => {
    const proposals = { p1: { action: "update" as const, event_id: "e1", draft: proposalDraft(proposal({}), "m1") },
      p2: { action: "cancel" as const, event_id: "e2" } };
    const input = { memberId: "m1", keepEmail: false, parts: {}, proposals };
    const body = buildFileRequest({ ...input, private: true });
    expect(body.appointments).toEqual([
      { proposal_id: "p1", action: "skip", event_id: null },
      { proposal_id: "p2", action: "skip", event_id: null },
    ]);
    expect(nothingToFile(body)).toBe(true);
    expect(buildFileRequest({ ...input, private: false }).appointments?.map((p) => p.action)).toEqual(["update", "cancel"]);
  });
});

describe("processor consent twins", () => {
  it("pins EMAIL_IN_CONSENT_LABEL", () => expect(consent.EMAIL_IN_CONSENT_LABEL).toBe("I agree to this US processing of emails I choose to forward, including health information."));
  it("pins EMAIL_IN_SELF_HOSTED_CONSENT_LABEL", () => expect(consent.EMAIL_IN_SELF_HOSTED_CONSENT_LABEL).toBe("I agree to the email processing described above, including health information."));
  it("pins EMAIL_IN_ENABLE_LABEL", () => expect(consent.EMAIL_IN_ENABLE_LABEL).toBe("Agree and turn on Email-in"));
  it("pins EMAIL_IN_NOT_NOW", () => expect(consent.EMAIL_IN_NOT_NOW).toBe("Not now"));
  it("pins EMAIL_IN_PAUSED_NOTE", () => expect(consent.EMAIL_IN_PAUSED_NOTE).toBe("Email-in is paused until you review the current email-processing policy. Your existing Inbox items are still available."));
  it("pins EMAIL_IN_PROCESSING_PAUSED_NOTE", () => expect(consent.EMAIL_IN_PROCESSING_PAUSED_NOTE).toBe("Email-in processing is paused. Your existing Inbox items are still available."));
  it("pins EMAIL_IN_FORWARDING_CHANGED_NOTE", () => expect(consent.EMAIL_IN_FORWARDING_CHANGED_NOTE).toBe("Your forwarding address has changed. Update any forwarding rules to use your new address."));
  it("pins EMAIL_IN_UNAVAILABLE_NOTE", () => expect(consent.EMAIL_IN_UNAVAILABLE_NOTE).toBe("Email-in receiving is unavailable on this deployment. Your existing Inbox items are still available."));
  it("pins EMAIL_IN_SETUP_OFF_NOTE", () => expect(consent.EMAIL_IN_SETUP_OFF_NOTE).toBe("Turn on Email-in to get your forwarding address, then add the address you will forward from."));
  it("uses paused as a terminal attention section, including old count payloads", () => {
    expect(consent.inboxSection("policy_paused")).toBe("paused");
    expect(consent.sectionLabel("paused")).toBe("Processing paused");
    expect(consent.inboxAttentionCount({ ready: 1, held: 2, failed: 3, processing: 9, paused: 4 })).toBe(10);
    expect(consent.inboxAttentionCount({ ready: 1, held: 2, failed: 3, processing: 9 } as never)).toBe(6);
  });
  it.each([null, "", " "])("rejects missing or blank version %s", version => {
    expect(consent.processorConsentAction("enable", version, "a".repeat(64), null, true, true, false)).toBeNull();
  });
  it.each([null, "", "a".repeat(63), "A".repeat(64), "g".repeat(64)])("rejects invalid fingerprint %s", fingerprint => {
    expect(consent.canSubmitProcessorConsent("v1", fingerprint, true, true, false)).toBe(false);
  });
  it.each([[false, true, false], [true, false, false], [true, true, true]])("requires available, agreed and idle", (available, agreed, busy) => {
    expect(consent.processorConsentAction("enable", "v1", "a".repeat(64), null, available, agreed, busy)).toBeNull();
  });
  it("constructs only the exact accepted pair and requires the previous binding to rotate", () => {
    const receipt = { accepted: true, version: "v1", fingerprint: "a".repeat(64) };
    expect(consent.processorConsentAction("enable", "v1", receipt.fingerprint, null, true, true, false)).toEqual({ action: "enable", processor_consent: receipt });
    expect(consent.processorConsentAction("rotate", "v1", receipt.fingerprint, null, true, true, false)).toBeNull();
    expect(consent.processorConsentAction("rotate", "v1", receipt.fingerprint, "old-id", true, true, false)).toEqual({ action: "rotate", processor_consent: receipt, previous_address_id: "old-id" });
  });
  it("explains all sender states without promising to bypass checks", () => {
    expect(consent.trustedSenderExplanation("own", false, "maya+lab@example.test")).toBe("Check maya+lab@example.test for a confirmation email and open its link. Until confirmed, emails from this sender wait for your approval.");
    expect(consent.trustedSenderExplanation("own", true, "unused")).toBe("Emails from this confirmed address can be processed automatically when sender checks pass.");
    for (const confirmed of [false, true]) expect(consent.trustedSenderExplanation("accepted", confirmed, "unused")).toBe("You chose to accept this sender. Emails can be processed automatically when sender checks pass.");
  });
});

it("sender introduction does not promise pending senders automatic processing", () => {
  expect(consent.EMAIL_IN_SENDERS_NOTE).toBe("Confirmed and accepted senders can be processed automatically when sender checks pass. Other emails wait for your approval.");
});

describe("records in the filing request (web-only)", () => {
  const letter = (include: boolean): PartChoice => ({ include, document_type: "letter" });
  const base = {
    memberId: "mem_now",
    keepEmail: true,
    private: false,
    parts: { "2": letter(true), "3": letter(true) },
    proposals: {},
    partOrder: ["2", "3"],
  };
  // A body as the add-medication dialog collects it, made while another person was picked.
  const newMedication = {
    member_id: "mem_before",
    kind: "medication",
    name: "Amoxicillin",
    dose: 500,
    dose_unit: "mg",
    is_course: true,
    exclude_from_processing: false,
  };
  const records: RecordDraft[] = [
    { key: "a", kind: "appointment", op: "create", body: { date: "2026-10-20", time: "09:30", title: "Dentist", location: null } },
    { key: "b", kind: "claim", op: "create", body: { status: "submitted", provider: "City Hospital" } },
    { key: "c", kind: "claim", op: "update", target: { id: "claim-9" } as Claim, file: "email", changes: { status: "paid" } },
    {
      key: "d",
      kind: "expense",
      op: "create",
      file: NO_FILE,
      body: { amount: 40, category: "copay", expense_date: "2026-09-30", reimbursable: false },
    },
    { key: "e", kind: "expense", op: "update", target: { id: "exp-9" } as Expense, file: "3", changes: { amount: 45 } },
    { key: "f", kind: "medication", op: "create", body: newMedication },
    { key: "g", kind: "medication", op: "update", target: { id: "med-9" } as Supplement, changes: { dose: 1000 } },
  ];

  it("files every kind of record, a claim or expense linked to the file it names", () => {
    const req = buildFileRequest({ ...base, records });
    expect({
      new_appointments: req.new_appointments,
      claims: req.claims,
      expenses: req.expenses,
      medications: req.medications,
    }).toEqual({
      new_appointments: [{ date: "2026-10-20", time: "09:30", title: "Dentist", location: null }],
      claims: [
        // No choice yet: the first included attachment.
        { claim_id: null, file: "2", create: { status: "submitted", provider: "City Hospital" } },
        { claim_id: "claim-9", file: "email", update: { status: "paid" } },
      ],
      expenses: [
        { expense_id: null, file: null, create: { amount: 40, category: "copay", expense_date: "2026-09-30", reimbursable: false } },
        { expense_id: "exp-9", file: "3", update: { amount: 45 } },
      ],
      medications: [
        { supplement_id: null, create: { ...newMedication, member_id: "mem_now" } },
        { supplement_id: "med-9", update: { dose: 1000 } },
      ],
    });
  });

  it("sends an update's change set as it stands, its explicit nulls included", () => {
    const cleared: RecordDraft = {
      key: "c",
      kind: "claim",
      op: "update",
      target: { id: "claim-9" } as Claim,
      changes: { billed_amount: null, notes: "" },
    };
    const req = buildFileRequest({ ...base, records: [cleared] });
    expect(JSON.parse(JSON.stringify(req)).claims).toEqual([
      { claim_id: "claim-9", file: "2", update: { billed_amount: null, notes: "" } },
    ]);
  });

  it("sends no record from a private filing, keeping the drafts for later", () => {
    const req = buildFileRequest({ ...base, private: true, records });
    expect([req.new_appointments, req.claims, req.expenses, req.medications]).toEqual([[], [], [], []]);
    expect(buildFileRequest({ ...base, records }).claims).toHaveLength(2);
  });

  it("falls back to the email when a claim's chosen attachment is no longer filed", () => {
    const claim: RecordDraft = { key: "c", kind: "claim", op: "create", file: "2", body: { status: "submitted" } };
    const req = buildFileRequest({ ...base, parts: { "2": letter(false) }, partOrder: ["2"], records: [claim] });
    expect(req.claims).toEqual([{ claim_id: null, file: "email", create: { status: "submitted" } }]);
    // … and to no file once the email isn't kept either.
    expect(
      buildFileRequest({ ...base, keepEmail: false, parts: { "2": letter(false) }, partOrder: ["2"], records: [claim] })
        .claims?.[0].file,
    ).toBeNull();
  });

  it("stamps a new medication with the person picked NOW, as a medication", () => {
    const later = buildFileRequest({
      ...base,
      memberId: "mem_after",
      records: [{ key: "f", kind: "medication", op: "create", body: { ...newMedication, kind: "supplement" } }],
    });
    expect(later.medications?.[0].create).toMatchObject({ member_id: "mem_after", kind: "medication" });
  });

  it("links the first included attachment in the item's own order", () => {
    const parts = { "1.2": letter(true), "2": letter(true) };
    // A Record lists an integer-like id ("2") before "1.2"; the item lists 1.2 first.
    expect(Object.keys(parts)).toEqual(["2", "1.2"]);
    expect(includedPartIds(parts, ["1.2", "2", "9"])).toEqual(["1.2", "2"]);
    expect(includedPartIds({ ...parts, "1.2": letter(false) }, ["1.2", "2"])).toEqual(["2"]);
    const claim: RecordDraft = { key: "c", kind: "claim", op: "create", body: { status: "submitted" } };
    expect(buildFileRequest({ ...base, parts, partOrder: ["1.2", "2"], records: [claim] }).claims?.[0].file).toBe("1.2");
  });

  it.each(records.map((r) => [r.kind, r.op, r] as const))(
    "files a %s %s on its own, with no email and no attachment",
    (_kind, _op, record) => {
      const onlyRecord = { memberId: "m", keepEmail: false, parts: { "2": letter(false) }, proposals: {}, partOrder: ["2"] };
      expect(nothingToFile(buildFileRequest({ ...onlyRecord, private: false, records: [record] }))).toBe(false);
      expect(nothingToFile(buildFileRequest({ ...onlyRecord, private: false, records: [] }))).toBe(true);
      expect(nothingToFile(buildFileRequest({ ...onlyRecord, private: true, records: [record] }))).toBe(true);
    },
  );
});

const claimUpdate = (member_id: string | null, changes: Schemas["InsuranceClaimUpdate"] = { status: "paid" }): RecordDraft => ({
  key: "c",
  kind: "claim",
  op: "update",
  target: { id: "claim-9", member_id } as Claim,
  changes,
});
const medicationChange = (member_id: string | null, changes: SupplementUpdateBody = { dose: 1000 }): RecordDraft => ({
  key: "g",
  kind: "medication",
  op: "update",
  // A medication always has its person; null stands for a target with none.
  target: { id: "med-9", member_id } as unknown as Supplement,
  changes,
});
const newDrafts: RecordDraft[] = [
  { key: "a", kind: "appointment", op: "create", body: { date: "2026-10-20", time: null, title: "Dentist", location: null } },
  { key: "b", kind: "claim", op: "create", body: { status: "submitted" } },
  { key: "d", kind: "expense", op: "create", body: { amount: 40, category: "copay", expense_date: "2026-09-30", reimbursable: false } },
  {
    key: "f",
    kind: "medication",
    op: "create",
    body: { member_id: "m2", kind: "medication", name: "Amoxicillin", is_course: false, exclude_from_processing: false },
  },
];

describe("draftFits (TWIN)", () => {
  // Pinned identically in TwinLogicTest.kt / TwinLogicTests.swift.
  const FITS: [string, RecordDraft, string, boolean][] = [
    ["a claim update of the person's own claim", claimUpdate("m1"), "m1", true],
    ["a claim update of a family-wide claim", claimUpdate(null), "m1", true],
    ["a claim update of another person's claim", claimUpdate("m2"), "m1", false],
    ["a medication change with no person", medicationChange(null), "m1", false],
    ["a medication change of the person's own", medicationChange("m1"), "m1", true],
  ];
  it.each(FITS)("%s → %s", (_name, draft, memberId, fits) => {
    expect(draftFits(draft, memberId)).toBe(fits);
  });

  it("holds an expense update like a claim's: the person's own, or family-wide", () => {
    const expenseUpdate = (member_id: string | null): RecordDraft =>
      ({ key: "e", kind: "expense", op: "update", target: { id: "exp-9", member_id } as Expense, changes: {} });
    expect(draftFits(expenseUpdate(null), "m1")).toBe(true);
    expect(draftFits(expenseUpdate("m1"), "m1")).toBe(true);
    expect(draftFits(expenseUpdate("m2"), "m1")).toBe(false);
    expect(draftFits(medicationChange("m2"), "m1")).toBe(false);
  });

  it.each(newDrafts.map((d) => [`${d.kind} ${d.op}`, d] as const))(
    "never holds a new record (%s): it is made for whoever is picked when it is filed",
    (_name, draft) => {
      expect(draftFits(draft, "m1")).toBe(true);
    },
  );
});

describe("draftChangesNothing (web-only)", () => {
  // The request's own `file` for the draft decides it: effectiveLinkedFile over what is filed.
  it("holds an update that changes nothing and links no file", () => {
    expect(draftChangesNothing(claimUpdate("m1", {}), true, ["2"])).toBe(false); // links "2"
    expect(draftChangesNothing({ ...claimUpdate("m1", {}), file: NO_FILE } as RecordDraft, true, ["2"])).toBe(true);
    expect(draftChangesNothing(claimUpdate("m1", {}), false, [])).toBe(true); // nothing to link
    expect(draftChangesNothing(claimUpdate("m1", {}), true, [])).toBe(false); // the email
    expect(draftChangesNothing(claimUpdate("m1", { notes: null }), false, [])).toBe(false);
  });

  it("holds a medication change only for its change set: a medication links no file", () => {
    expect(draftChangesNothing(medicationChange("m1", {}), true, ["2"])).toBe(true);
    expect(draftChangesNothing(medicationChange("m1", { dose: 2 }), true, ["2"])).toBe(false);
  });

  it.each(newDrafts.map((d) => [`${d.kind} ${d.op}`, d] as const))("never holds a new record (%s)", (_name, draft) => {
    expect(draftChangesNothing(draft, false, [])).toBe(false);
  });
});

// TWIN: Android InboxFilingTest.kt ↔ iOS RegimenDuplicateReviewTests.swift, the same filing.
describe("a filing's duplicate reviews", () => {
  const req = { member_id: "m1", medications: [
    { supplement_id: null, create: { name: "Ibuprofen" } },
    { supplement_id: null, create: { name: "Amoxicillin" } },
    { supplement_id: "s3", update: { ended_on: "2027-01-03" } },
  ] } as unknown as Schemas["InboxFileRequest"];
  const refusal = (medication: unknown, review_version: string, candidates: object[], code = "regimen_duplicate_review_required") => ({
    status: 409, isApiResponse: true, detail: { code, member_id: "m1", kind: "medication", medication, candidates, review_version } });

  it("names the medication to review, and nothing for another refusal", () => {
    expect(reviewedMedication(refusal(1, "v1", [{}]), "m1")).toMatchObject({ position: 1, review: { review_version: "v1" } });
    expect(reviewedMedication(refusal(undefined, "v1", [{}]), "m1")).toBeNull();
    expect(reviewedMedication(refusal(1, "v1", [{}]), "m2")).toBeNull();
    expect(reviewedMedication({ status: 409, isApiResponse: true, detail: "That medication no longer exists" }, "m1")).toBeNull();
  });

  it("confirms each reviewed medication only, and drops a confirmation with no entry left", async () => {
    const first = reviewedMedication(refusal(1, "v1", [{}]), "m1")!.review;
    const third = reviewedMedication(refusal(2, "v3", [{}]), "m1")!.review;
    const sent: unknown[] = [];
    const answer = await sendFiling(req, { 1: first, 2: third }, async (body) => {
      sent.push((body.medications ?? []).map((m) => m.create ?? m.update));
      if (sent.length === 1) throw refusal(1, "v2", [], "regimen_duplicate_review_changed");
      return "filed";
    });
    expect(answer).toBe("filed");
    const last = { ended_on: "2027-01-03", confirm_duplicate: true, review_version: "v3" };
    expect(sent).toEqual([
      [{ name: "Ibuprofen" }, { name: "Amoxicillin", confirm_duplicate: true, review_version: "v1" }, last],
      [{ name: "Ibuprofen" }, { name: "Amoxicillin" }, last],
    ]);
  });

  it("hands a list that changed back for its own review", async () => {
    const changed = refusal(1, "v2", [{}], "regimen_duplicate_review_changed");
    const review = reviewedMedication(refusal(1, "v1", [{}]), "m1")!.review;
    await expect(sendFiling(req, { 1: review }, async () => { throw changed; })).rejects.toBe(changed);
  });
});
