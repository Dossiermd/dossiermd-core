import type { HereditaryItem } from "@/components/HereditaryConditions";
import type { FamilyHistoryEntry, HereditaryRiskItem } from "@/lib/types";
import { familyHistoryPersonPath } from "@/lib/familyHistoryNavigation";
import { conditionGroups, conditionKey, normaliseConditionName, type ConditionKey } from "@/lib/conditionIdentity";
import { recordDateGroup } from "@/lib/records";
import { degreeLabel, formatDate } from "@/lib/utils";

/**
 * Family-history row logic, shared by the Family history page, the person page and the offline
 * viewer's Family history.
 *
 * Pure (a viewer build input: only `import type`, `@/lib/utils`, `@/lib/records`,
 * `@/lib/conditionIdentity` and `@/lib/familyHistoryNavigation`). String dates
 * only; a year-precision entry is dated by its year and never given a day.
 *
 * - `mergeHereditaryExposures(local, shared)` — one subject's hereditary exposures: the
 *   server's subject-rooted `hereditary-risk` items (`local`) plus conditions connected
 *   families shared (`shared`, from `family-history?root_member_id=`), merged on PERSON and
 *   condition (`lib/conditionIdentity.ts`: the catalogue code, else the name). Two relatives who share a name stay two rows; a linked share of a condition
 *   already recorded here collapses into the local row.
 * - `sortSharedTimeline(entries)` — the shared-history timeline order.
 * - `sharedEntryDateLabel(entry)` / `sharedRelationLabel(entry)` — timeline provenance.
 * - `sharedConditionItems(entries, memberId)` — conditions shared ABOUT one person, as rows
 *   for that person's page.
 *
 * A share date (`shared_at`) is when another family sent the record, never when the
 * condition began: it is never used as a row's date or as clinical chronology.
 *
 * TWIN: Android `ui/FamilyHistory.kt` <-> iOS `UI/FamilyHistory.swift`, which have no
 * `sharedConditionItems` (their person pages don't show shared conditions yet). Pinned on
 * `tests/fixtures/family_history_v1.json`. Shared entries carry no code: a share never does.
 */

// One person in the subject's family, whichever family recorded them. A shared entry
// identity-linked to someone here IS that person; an unlinked one is keyed by its family.
function localIdentity(item: HereditaryRiskItem): string {
  return `m:${item.relative_id}`;
}

function sharedIdentity(entry: FamilyHistoryEntry): string {
  return entry.linked_member_id
    ? `m:${entry.linked_member_id}`
    : `s:${entry.owner_family_id}:${entry.source_member_id}`;
}

/** Whether a shared entry belongs in the subject's hereditary exposures. */
function includeShared(entry: FamilyHistoryEntry): boolean {
  if (entry.degree != null) return entry.degree >= 1; // 0 = the subject's own condition
  // No degree: known relatedness means not a close blood relative (in-law, step, beyond
  // the cap) — out. Unknown relatedness stays in, labelled as such, never read as "unrelated".
  return entry.relatedness_known !== true;
}

const dated = (item: Pick<HereditaryItem, "date" | "datePrecision" | "dateYear">) =>
  recordDateGroup({ date_precision: item.datePrecision, occurred_on: item.date, occurred_year: item.dateYear }).kind !== "unknown";

/** One record as a row, before records of the same person and condition are merged. */
export type ExposureInput = Omit<HereditaryItem, "key" | "source" | "alsoRecordedAs"> & {
  /** The person: two inputs merge only when this is equal. */
  person: string;
  condition: ConditionKey;
  /** The family that recorded it. Names repeat, so `source` cannot stand in for it. */
  family: string;
  source: string;
};

export interface Exposure {
  item: HereditaryItem;
  sources: string[];
}

/** One row per person and condition, in input order. The first input's wording and link win. */
export function groupExposures(inputs: readonly ExposureInput[]): Exposure[] {
  const people = new Map<string, ExposureInput[]>();
  for (const input of inputs) people.set(input.person, [...(people.get(input.person) ?? []), input]);
  return [...people.values()].flatMap((own) => {
    const first = conditionGroups(own.map((e) => e.condition));
    return own.flatMap((lead, i) => (first[i] === i ? [mergeExposure(lead, own.filter((_, j) => j !== i && first[j] === i))] : []));
  });
}

function mergeExposure({ person, condition, family, source, ...lead }: ExposureInput, others: readonly ExposureInput[]): Exposure {
  const it: HereditaryItem = { key: `hx:${person}|${condition.codeSystem}|${condition.code}|${condition.name}`, ...lead };
  // The earliest onset the first row's own family recorded, with that record's date: the earliest
  // age is the one that matters for heredity. Another family's age is never spliced into a local
  // unknown, and a date never comes from a record that gives another age.
  let onset: Omit<HereditaryItem, "key"> = lead;
  for (const next of others) {
    if (next.family === family && next.onsetAgeYears != null && next.onsetAgeYears < (onset.onsetAgeYears ?? Infinity)) onset = next;
  }
  it.onsetAgeYears = onset.onsetAgeYears;
  it.onsetAgePrecision = onset.onsetAgePrecision;
  const agrees = (r: Omit<HereditaryItem, "key">) =>
    onset.onsetAgeYears == null || r.onsetAgeYears == null || r.onsetAgeYears === onset.onsetAgeYears;
  const from = [onset, lead, ...others].find((r) => dated(r) && agrees(r)) ?? onset;
  it.date = from.date;
  it.dateApproximate = from.dateApproximate;
  it.datePrecision = from.datePrecision;
  it.dateYear = from.dateYear;
  const sources = [source];
  const titles = [lead.title];
  const bodies = lead.body?.trim() ? [lead.body] : [];
  const has = (list: string[], title: string) => list.some((t) => normaliseConditionName(t) === normaliseConditionName(title));
  for (const next of others) {
    if (next.degree != null && (it.degree == null || next.degree < it.degree)) it.degree = next.degree;
    if (!sources.includes(next.source)) sources.push(next.source);
    if (!has(titles, next.title)) titles.push(next.title);
    if (next.body?.trim() && !bodies.includes(next.body)) bodies.push(next.body);
    it.href ??= next.href;
    it.pattern ??= next.pattern;
  }
  if (bodies.length > 0) it.body = bodies.join("\n\n");
  if (titles.length > 1) it.alsoRecordedAs = titles.slice(1);
  return { item: it, sources };
}

/** The other titles a merged row was recorded under, so the merge is explicable; null when none. */
export const alsoRecordedAsLabel = (titles: readonly string[] | undefined): string | null =>
  titles?.length ? `Also recorded as ${titles.join(", ")}` : null;

export function mergeHereditaryExposures(
  local: readonly HereditaryRiskItem[],
  shared: readonly FamilyHistoryEntry[],
  /** The family-history subject: relative links then keep it (`?historySubject=`), so
   *  inspecting a relative never changes whose history this is. */
  subjectId?: string,
): HereditaryItem[] {
  const hrefFor = (relativeId: string) =>
    subjectId ? familyHistoryPersonPath(relativeId, subjectId) : `/people/${relativeId}`;

  // Local rows first, so their wording (relation + the name recorded here), profile and date win.
  const inputs = local.map((r): ExposureInput => {
    const name = r.relative_name ?? "A relative";
    return {
      person: localIdentity(r),
      condition: conditionKey(r.title, r.code_system, r.code),
      title: r.title,
      relativeName: r.relation ? `${r.relation} · ${name}` : name,
      degree: r.degree,
      pattern: r.inheritance_pattern,
      body: null,
      date: r.occurred_on,
      dateApproximate: r.occurred_on_approximate === true,
      datePrecision: r.date_precision,
      dateYear: r.occurred_year,
      onsetAgeYears: r.onset_age_years ?? null,
      onsetAgePrecision: r.onset_age_precision ?? "unknown",
      family: "here",
      source: "Recorded here",
      href: hrefFor(r.relative_id),
    };
  });
  for (const e of shared) {
    if (!includeShared(e)) continue;
    inputs.push({
      person: sharedIdentity(e),
      condition: conditionKey(e.title),
      title: e.title,
      relativeName: e.source_member_name ?? "A relative",
      degree: e.degree,
      pattern: e.inheritance_pattern,
      body: e.body,
      date: e.occurred_on, // never shared_at
      dateApproximate: e.occurred_on_approximate === true,
      datePrecision: e.date_precision,
      dateYear: e.occurred_year,
      onsetAgeYears: e.onset_age_years ?? null,
      onsetAgePrecision: e.onset_age_precision ?? "unknown",
      family: e.owner_family_id,
      source: `Shared by ${e.owner_family_name ?? "a connected family"}`,
      href: e.linked_member_id ? hrefFor(e.linked_member_id) : null,
    });
  }

  return groupExposures(inputs)
    .map(({ item, sources }) => ({
      ...item,
      // Only a shared row with unknown relatedness ends up without a degree.
      source: [...sources, ...(item.degree == null ? ["relationship unknown"] : [])].join(" · "),
    }))
    .sort(
      (a, b) =>
        (a.degree ?? 99) - (b.degree ?? 99) ||
        a.title.localeCompare(b.title) ||
        (a.relativeName ?? "").localeCompare(b.relativeName ?? ""),
    );
}

/** Dated entries first (newest onset first), then undated ones by when they were shared
 *  (newest first; an entry with no share date last). A year-only entry sorts by its year, after
 *  that year's exact days (no day is invented for it). Stable otherwise. */
export function sortSharedTimeline(entries: readonly FamilyHistoryEntry[]): FamilyHistoryEntry[] {
  const desc = (a: string, b: string) => (a < b ? 1 : a > b ? -1 : 0);
  return [...entries].sort((a, b) => {
    const ga = recordDateGroup(a), gb = recordDateGroup(b);
    if (ga.kind !== "unknown" && gb.kind !== "unknown") {
      const year = (g: typeof ga) => (g.kind === "day" ? g.date.slice(0, 4) : String(g.year).padStart(4, "0"));
      return desc(year(ga), year(gb))
        || (ga.kind === "day" && gb.kind === "day" ? desc(ga.date, gb.date) : ga.kind === gb.kind ? 0 : ga.kind === "day" ? -1 : 1);
    }
    if (ga.kind !== "unknown") return -1;
    if (gb.kind !== "unknown") return 1;
    if (a.shared_at && b.shared_at) return desc(a.shared_at, b.shared_at);
    return a.shared_at ? -1 : b.shared_at ? 1 : 0;
  });
}

/** For an entry with no onset date: says so, and names the share date AS a share date. */
export function sharedEntryDateLabel(
  entry: Pick<FamilyHistoryEntry, "occurred_on" | "shared_at" | "date_precision" | "occurred_year">,
): string | null {
  if (recordDateGroup(entry).kind !== "unknown") return null;
  if (!entry.shared_at || Number.isNaN(Date.parse(entry.shared_at))) return "Date unknown";
  return `Date unknown · shared ${formatDate(entry.shared_at)}`;
}

export function sharedRelationLabel(
  entry: Pick<FamilyHistoryEntry, "degree" | "relatedness_known">,
): string {
  if (entry.degree != null) return degreeLabel(entry.degree);
  return entry.relatedness_known ? "Not a close blood relative" : "Relationship unknown";
}

export function sharedConditionItems(
  entries: readonly FamilyHistoryEntry[],
  memberId: string,
): HereditaryItem[] {
  return entries
    .filter((e) => e.linked_member_id === memberId)
    .map((e) => ({
      key: `share:${e.shared_id}`,
      title: e.title,
      pattern: e.inheritance_pattern,
      body: e.body,
      date: e.occurred_on, // never shared_at
      dateApproximate: e.occurred_on_approximate === true,
      datePrecision: e.date_precision,
      dateYear: e.occurred_year,
      onsetAgeYears: e.onset_age_years ?? null,
      onsetAgePrecision: e.onset_age_precision ?? "unknown",
      source: [`Shared by ${e.owner_family_name ?? "another family"}`, sharedEntryDateLabel(e)]
        .filter(Boolean)
        .join(" · "),
    }));
}
