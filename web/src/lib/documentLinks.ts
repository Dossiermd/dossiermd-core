// Person-scoped condition filters and record ↔ document link presentation.
// Pure and viewer-safe. Twins: Android ui/DocumentLinks.kt ↔ iOS
// UI/DocumentLinks.swift — same names, same vectors (documentLinks.test.ts). Change together.
import { recordDateLabel, type RecordDateFields } from "@/lib/records";

/** The narrow record shape the filters need (a full MedicalRecord satisfies it). */
export interface ConditionLinkRecord {
  id: string;
  member_id: string;
  record_type: string;
  title: string;
  occurred_on?: string | null;
  occurred_on_approximate?: boolean | null;
  date_precision?: RecordDateFields["date_precision"];
  occurred_year?: number | null;
}

/** One condition chip. Identity is ALWAYS the record ID; the label only disambiguates. */
export interface ConditionOption {
  id: string;
  label: string;
}

export const UNKNOWN_PERSON = "Unknown person";
export const DATE_UNKNOWN = "Date unknown";

/**
 * The date part of a disambiguated label — the canonical `recordDateLabel`: the
 * account-formatted day ("~" when approximate), the year ("Around 2015"), or "Date unknown".
 */
export function conditionDateLabel(
  record: Pick<ConditionLinkRecord, "occurred_on" | "occurred_on_approximate" | "date_precision" | "occurred_year">,
): string {
  return recordDateLabel(record);
}

const normalise = (title: string) => title.trim().toLowerCase();

/** Within each group of equal labels, append the shortest ID prefix (8, 12, 16 … characters)
 *  that tells the group apart. Depends only on the IDs, never on response order. */
function withIdSuffixes(labels: Map<string, string>): Map<string, string> {
  const groups = new Map<string, string[]>();
  for (const [id, label] of labels) groups.set(label, [...(groups.get(label) ?? []), id]);
  const out = new Map(labels);
  for (const [label, ids] of groups) {
    if (ids.length < 2) continue;
    let length = 8;
    const longest = Math.max(...ids.map((id) => id.length));
    while (length < longest && new Set(ids.map((id) => id.slice(0, length))).size < ids.length) {
      length += 4;
    }
    for (const id of ids) out.set(id, `${label} · ${id.slice(0, length)}`);
  }
  return out;
}

/**
 * The condition chips for the documents library and the person card, in input order.
 * Only `condition` records of the addressed person (`memberId`; null = everyone) — even when a
 * server or fixture returns more. Everyone labels read "title · person"; a person's own labels
 * read "title". Same-person repeats (trimmed, case-insensitive) gain their date label, and any
 * label still shared gains a stable record-ID suffix.
 */
export function documentConditionOptions(
  records: readonly ConditionLinkRecord[],
  members: readonly { id: string; display_name: string }[],
  memberId: string | null,
): ConditionOption[] {
  const conditions = records.filter(
    (r) => r.record_type === "condition" && (memberId === null || r.member_id === memberId),
  );
  const repeats = new Map<string, number>();
  for (const r of conditions) {
    const key = `${r.member_id}\u0000${normalise(r.title)}`;
    repeats.set(key, (repeats.get(key) ?? 0) + 1);
  }
  const names = new Map(members.map((m) => [m.id, m.display_name]));
  const labels = new Map<string, string>();
  for (const r of conditions) {
    const repeated = (repeats.get(`${r.member_id}\u0000${normalise(r.title)}`) ?? 0) > 1;
    const core = repeated ? `${r.title.trim()} · ${conditionDateLabel(r)}` : r.title.trim();
    labels.set(
      r.id,
      memberId === null ? `${core} · ${names.get(r.member_id) ?? UNKNOWN_PERSON}` : core,
    );
  }
  const unique = withIdSuffixes(labels);
  return conditions.map((r) => ({ id: r.id, label: unique.get(r.id)! }));
}

/**
 * A document's or study's linked records as chips: only the target person's records (a server
 * that returns more is ignored), labelled "title · person" with the same repeat dating and
 * ID-suffix disambiguation as the condition chips. Any record type, in input order.
 */
export function linkedRecordOptions<R extends ConditionLinkRecord>(
  records: readonly R[],
  linkedIds: readonly string[],
  member: { id: string; display_name: string } | undefined,
  memberId: string,
): { record: R; label: string }[] {
  const linked = records.filter((r) => r.member_id === memberId && linkedIds.includes(r.id));
  // Reuse the condition labelling by presenting every linked record as one kind.
  const options = documentConditionOptions(
    linked.map((r) => ({ ...r, record_type: "condition" })),
    member ? [member] : [],
    null,
  );
  const labels = new Map(options.map((o) => [o.id, o.label]));
  return linked.map((record) => ({ record, label: labels.get(record.id)! }));
}

/** The selection that may filter: only IDs still offered for the current scope. */
export function validConditionSelection(
  selected: ReadonlySet<string>,
  options: readonly ConditionOption[],
): Set<string> {
  const offered = new Set(options.map((o) => o.id));
  return new Set([...selected].filter((id) => offered.has(id)));
}

/** A record's direct documents minus the slices of a collection already listed as linked —
 *  one study entry, not the study plus its slices. A slice of an UNLINKED study stays. */
export function visibleRecordDocuments<T extends { collection_id?: string | null }>(
  documents: readonly T[],
  collections: readonly { id: string }[],
): T[] {
  const linked = new Set(collections.map((c) => c.id));
  return documents.filter((d) => !d.collection_id || !linked.has(d.collection_id));
}
