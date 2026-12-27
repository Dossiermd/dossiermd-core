/**
 * The emergency (ICE) card's facts: the ONE model behind the person page's card, the printed
 * sheet, the wallet page, its QR code and the phones' shared text. Pure: no React, no API.
 *
 * TWINS: Android `ui/EmergencyCard.kt` ↔ iOS `UI/EmergencyCard.swift`, pinned with this file by
 * `tests/fixtures/emergency_card_vectors.json` (`cases`, `one_line`, `dial_links`, `birth_lines`,
 * `contact_changes`).
 *
 * Rules:
 * - Only `known` may state an absence. Each section carries its own read, so one failed section
 *   never hides another.
 * - Never a derived age: the recorded date or year of birth, or that there is none.
 * - Rows are matched on the exact person id, even when the read was already narrowed to them.
 * - "Keep private" entries stay on the card. It is the one place they must not go missing, and it
 *   leaves the app only when the person prints or shares it.
 * - A resolved allergy is kept under its own heading, never among the current ones.
 */
import { ALLERGY_SEVERITY, allergySeverityRank, isAllergyRecord } from "./allergies";
import { describeSchedule, scheduleOf } from "./doseSchedule";
import { PRIVATE_NONE_SHOWN, PRIVATE_OMITTED_MESSAGE } from "./privateOmitted";
import { mapReadState, type ReadState } from "./readState";
import type { Schemas } from "./schema";
import { doseLabel } from "./supplements";
import type { MedicalRecord, Supplement } from "./types";

type CareProvider = Schemas["CareProviderOut"];

export const EMERGENCY_CAVEAT = "Composed from this family's own records — verify anything critical.";
/** A payload is read outside the app, by someone who may not have it, so it names the app. */
export const EMERGENCY_UNREADABLE = "could not be read — check the DossierMD app or ask the patient/carer";
export const EMERGENCY_RESOLVED = "Recorded as resolved — verify status";
export const EMERGENCY_MORE_CONTACTS = "More contacts may exist — check the DossierMD app";
export const EMERGENCY_PRIVATE_NOTE = "Includes entries marked Keep private.";
/** Phones only: a saved copy at the server's row cap cannot prove it holds every record. */
export const EMERGENCY_INCOMPLETE = "Saved records may be incomplete — reconnect and try again";
const NONE_RECORDED = "None recorded in DossierMD";

/** How the account writes a date and a clock time. Injected, so the model stays pure. */
export interface EmergencyFormat {
  date: (iso: string) => string;
  time: (hhmm: string) => string;
  today: string;
}

export interface EmergencyPerson {
  id: string;
  display_name: string;
  birth_date?: string | null;
  birth_year?: number | null;
  sex?: string | null;
  blood_type?: string | null;
}

export interface EmergencyItem {
  /** The row's own id, so two identical lines do not collide. */
  id: string;
  line: string;
  /** A contact's parts, for a phone link beside the name. */
  contact?: { label: string; phone: string; name: string; href: string | null };
}

export interface EmergencyFacts {
  items: EmergencyItem[];
  resolved: EmergencyItem[];
  note: string | null;
}

export interface EmergencySection {
  key: "allergies" | "contacts" | "conditions" | "medications";
  title: string;
  /** Names the list in "Checking …" and in the on-screen failure sentence. */
  subject: string;
  empty: string;
  read: ReadState<EmergencyFacts>;
}

export interface EmergencyCardModel {
  name: string;
  identity: string;
  provenance: string[];
  sections: EmergencySection[];
  includesPrivate: boolean;
}

export interface EmergencySources {
  records: ReadState<MedicalRecord[]>;
  medications: ReadState<Supplement[]>;
  /** Null when the care team is turned off: the card then says nothing about contacts. */
  contacts: ReadState<{ items: CareProvider[]; complete: boolean }> | null;
  /** Set when any part comes from an earlier read: its formatted time, or null when unknown. */
  savedCopy?: { at: string | null } | null;
  recordsIncomplete?: boolean;
  /** This device has no key for some private entries, so the lists lack them. */
  privateLeftOut?: boolean;
}

/** One line of free text: control characters, line breaks and runs of spaces become one space, and
 *  the marks that reorder text on screen are dropped, so a title can't forge a line of the card. */
export function oneLine(value: string | null | undefined): string {
  let out = "";
  for (const ch of value ?? "") {
    const cp = ch.codePointAt(0) ?? 0;
    const reorders = cp === 0x61c || cp === 0x200e || cp === 0x200f ||
      (cp >= 0x202a && cp <= 0x202e) || (cp >= 0x2066 && cp <= 0x2069);
    if (reorders) continue;
    const space = cp <= 0x20 || (cp >= 0x7f && cp <= 0xa0) || cp === 0x2028 || cp === 0x2029;
    if (!space) out += ch;
    else if (out !== "" && !out.endsWith(" ")) out += " ";
  }
  return out.endsWith(" ") ? out.slice(0, -1) : out;
}

/** The link that dials `phone`, or null when it isn't a plain number (then it is only shown). */
export function dialLink(phone: string): string | null {
  const trimmed = phone.trim();
  const local = trimmed.startsWith("+") ? trimmed.replace("(0)", "") : trimmed;
  const digits = [...local].filter((ch) => !" -.()".includes(ch)).join("");
  return /^\+?[0-9]{3,}$/.test(digits) ? `tel:${digits}` : null;
}

/** Also the offline viewer's birth line. Never an age. */
export function birthIdentityLine(
  person: Pick<EmergencyPerson, "birth_date" | "birth_year">,
  formatDate: (iso: string) => string,
): string {
  if (person.birth_date) return `Date of birth: ${formatDate(person.birth_date)}`;
  return person.birth_year ? `Born in ${person.birth_year}` : "Date of birth not recorded";
}

const joined = (parts: (string | null | undefined)[]) =>
  parts.map(oneLine).filter(Boolean).join(" · ");

const capitalised = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);

export function buildEmergencyCard(
  person: EmergencyPerson,
  sources: EmergencySources,
  format: EmergencyFormat,
): EmergencyCardModel {
  const mine = <T extends { member_id?: string | null }>(rows: T[]) =>
    rows.filter((row) => row.member_id === person.id);
  let includesPrivate = false;
  const shown = <T extends { exclude_from_processing?: boolean }>(rows: T[]) => {
    if (rows.some((row) => row.exclude_from_processing)) includesPrivate = true;
    return rows;
  };
  const facts = (items: EmergencyItem[], resolved: EmergencyItem[] = [], note: string | null = null) =>
    ({ items, resolved, note });

  const allergyItem = (r: MedicalRecord): EmergencyItem => {
    const severity = r.details?.severity;
    return {
      id: r.id,
      line: joined([
        r.title, severity ? (ALLERGY_SEVERITY[severity]?.label ?? severity) : null, r.details?.reaction, r.body,
      ]),
    };
  };
  const allergies = mapReadState(sources.records, (rows) => {
    // Array sort is stable, so rows of one severity keep the order they were read in.
    const all = shown(mine(rows).filter(isAllergyRecord))
      .sort((a, b) => allergySeverityRank(b) - allergySeverityRank(a));
    return facts(
      all.filter((r) => !r.ended_on).map(allergyItem),
      all.filter((r) => r.ended_on).map(allergyItem),
    );
  });
  const conditions = mapReadState(sources.records, (rows) =>
    facts(shown(mine(rows).filter((r) => r.record_type === "condition" && !r.ended_on))
      .map((r) => ({ id: r.id, line: oneLine(r.title) }))));
  // "Current" = the product-wide stack definition: active AND not a finished course.
  const medications = mapReadState(sources.medications, (rows) =>
    facts(shown(mine(rows).filter((s) => s.kind === "medication" && s.active && !s.course_complete))
      .map((s) => ({
        id: s.id,
        line: joined([s.name, doseLabel(s.dose, s.dose_unit), describeSchedule(scheduleOf(s, format.today), format.time)]),
      }))));

  const contactFacts = (read: NonNullable<EmergencySources["contacts"]>): ReadState<EmergencyFacts> => {
    if (read.state !== "known") return read;
    const items = mine(read.value.items)
      .filter((p) => p.roles?.includes("emergency_contact"))
      .map((p) => {
        const name = oneLine(p.name);
        const relationship = oneLine(p.contact_relationship);
        const phone = oneLine(p.phone);
        const label = relationship ? `${name} (${relationship})` : name;
        return { id: p.id, line: joined([label, phone]), contact: { label, phone, name, href: dialLink(phone) } };
      });
    // An unfinished list with no contact in it does not prove there is none.
    if (!read.value.complete && !items.length) return { state: "unavailable" };
    return { state: "known", value: facts(items, [], read.value.complete ? null : EMERGENCY_MORE_CONTACTS) };
  };

  const provenance: string[] = [];
  if (sources.savedCopy) {
    provenance.push(sources.savedCopy.at
      ? `Saved copy — ${sources.savedCopy.at}` : "Saved copy — check for updates in DossierMD");
  }
  if (sources.recordsIncomplete) provenance.push(EMERGENCY_INCOMPLETE);
  if (sources.privateLeftOut) provenance.push(PRIVATE_OMITTED_MESSAGE);

  // With private entries missing, an empty list proves nothing.
  const none = sources.privateLeftOut ? PRIVATE_NONE_SHOWN : NONE_RECORDED;
  const sections: EmergencySection[] = [
    {
      key: "allergies", title: "Allergies", subject: "this person's allergies", read: allergies,
      empty: !sources.privateLeftOut && allergies.state === "known" && allergies.value.resolved.length
        ? "No current allergies recorded" : none,
    },
    ...(sources.contacts ? [{
      key: "contacts" as const, title: "Emergency contacts", subject: "this person's emergency contacts",
      empty: "No emergency contact recorded", read: contactFacts(sources.contacts),
    }] : []),
    { key: "conditions", title: "Conditions", subject: "this person's conditions", empty: none, read: conditions },
    { key: "medications", title: "Current medications", subject: "this person's medications", empty: none, read: medications },
  ];

  return {
    name: oneLine(person.display_name),
    identity: joined([
      birthIdentityLine(person, format.date),
      person.sex ? capitalised(person.sex) : null,
      `Blood type: ${oneLine(person.blood_type) || "not recorded"}`,
    ]),
    provenance,
    sections,
    includesPrivate,
  };
}

/** May the card be printed or shared? As soon as ANY section landed: the output names the rest. */
export const emergencyShareable = (card: EmergencyCardModel) =>
  card.sections.some((section) => section.read.state === "known");

/** What an output outside the app says for a section that has not landed, pending or failed. */
export const emergencyUnreadLine = (section: EmergencySection) => `${section.title} ${EMERGENCY_UNREADABLE}`;

/** The whole card as text: the QR code here, "Share as text" on the phones. */
export function emergencyText(card: EmergencyCardModel): string {
  const out = [`IN CASE OF EMERGENCY — ${card.name}`, card.identity, ...card.provenance, ""];
  for (const section of card.sections) {
    if (section.read.state !== "known") {
      out.push(emergencyUnreadLine(section));
      continue;
    }
    const { items, resolved, note } = section.read.value;
    out.push(`${section.title}:`);
    if (items.length) out.push(...items.map((item) => `- ${item.line}`));
    else out.push(section.empty);
    if (note) out.push(note);
    if (resolved.length) out.push(`${EMERGENCY_RESOLVED}:`, ...resolved.map((item) => `- ${item.line}`));
  }
  out.push("", EMERGENCY_CAVEAT);
  return out.join("\n");
}

export const EMERGENCY_CONTACT_NEEDS = "An emergency contact needs a person, a name and a phone number.";

type CareRoles = NonNullable<CareProvider["roles"]>;

export const isEmergencyContact = (provider: { roles?: CareRoles } | undefined) =>
  !!provider?.roles?.includes("emergency_contact");

/** What the care-team dialog sends for its "Emergency contact" switch and "Relationship" field.
 *  Roles go only when the switch moved, with every other role kept; the relationship is left alone
 *  on an entry that never was an emergency contact. */
export function emergencyContactChange(
  existing: { roles?: CareRoles } | undefined,
  marked: boolean,
  relationship: string,
): { roles?: CareRoles; contact_relationship?: string | null } {
  const was = isEmergencyContact(existing);
  const change: { roles?: CareRoles; contact_relationship?: string | null } = {};
  if (marked !== was) {
    const others = (existing?.roles ?? ["care_provider"]).filter((role) => role !== "emergency_contact");
    change.roles = marked ? [...others, "emergency_contact"] : others.length ? others : ["care_provider"];
  }
  if (marked) change.contact_relationship = relationship.trim() || (existing ? "" : null);
  else if (was) change.contact_relationship = "";
  return change;
}
