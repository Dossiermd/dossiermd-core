import type { HereditaryItem } from "@/components/HereditaryConditions";
import type { FamilyHistoryEntry, HereditaryRiskItem } from "@/lib/types";
import { familyHistoryPersonPath } from "@/lib/familyHistoryNavigation";
import { recordDateGroup } from "@/lib/records";
import { degreeLabel, formatDate } from "@/lib/utils";

/**
 * Family-history row logic, shared by the Family history page and the person page.
 *
 * Pure (a viewer build input: only `import type`, `@/lib/utils`, `@/lib/records` and
 * `@/lib/familyHistoryNavigation`). String dates
 * only; a year-precision entry is dated by its year and never given a day.
 *
 * - `mergeHereditaryExposures(local, shared)` — one subject's hereditary exposures: the
 *   server's subject-rooted `hereditary-risk` items (`local`) plus conditions connected
 *   families shared (`shared`, from `family-history?root_member_id=`), merged on PERSON and
 *   condition. Two relatives who share a name stay two rows; a linked share of a condition
 *   already recorded here collapses into the local row.
 * - `sortSharedTimeline(entries)` — the shared-history timeline order.
 * - `sharedEntryDateLabel(entry)` / `sharedRelationLabel(entry)` — timeline provenance.
 * - `sharedConditionItems(entries, memberId)` — conditions shared ABOUT one person, as rows
 *   for that person's page.
 *
 * A share date (`shared_at`) is when another family sent the record, never when the
 * condition began: it is never used as a row's date or as clinical chronology.
 *
 * Future twin of the Android/iOS family-history screens, which don't use it yet
 * (tracked as an issue).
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

function conditionKey(title: string): string {
  return title.trim().toLocaleLowerCase();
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

interface Exposure {
  item: HereditaryItem;
  sources: string[];
}

type ExposureInput = Omit<HereditaryItem, "key" | "source"> & { source: string };

export function mergeHereditaryExposures(
  local: readonly HereditaryRiskItem[],
  shared: readonly FamilyHistoryEntry[],
  /** The family-history subject: relative links then keep it (`?historySubject=`), so
   *  inspecting a relative never changes whose history this is. */
  subjectId?: string,
): HereditaryItem[] {
  const hrefFor = (relativeId: string) =>
    subjectId ? familyHistoryPersonPath(relativeId, subjectId) : `/people/${relativeId}`;
  const rows = new Map<string, Exposure>();
  const upsert = (mergeKey: string, { source, ...next }: ExposureInput) => {
    const found = rows.get(mergeKey);
    if (!found) {
      rows.set(mergeKey, { item: { key: `hx:${mergeKey}`, ...next }, sources: [source] });
      return;
    }
    const it = found.item;
    if (next.degree != null && (it.degree == null || next.degree < it.degree)) it.degree = next.degree;
    if (!found.sources.includes(source)) found.sources.push(source);
    it.href ??= next.href;
    it.pattern ??= next.pattern;
    it.body ??= next.body;
    // The onset is never merged: the first row's (local first) stands, an explicit unknown
    // included — a connected family's age is never spliced into a local unknown.
    // Local rows come first, so the first date seen is a local one when any local row has one.
    if (!dated(it) && dated(next)) {
      it.date = next.date;
      it.dateApproximate = next.dateApproximate;
      it.datePrecision = next.datePrecision;
      it.dateYear = next.dateYear;
    }
  };

  // Local rows first, so their wording (relation + the name recorded here), profile and date win.
  for (const r of local) {
    const name = r.relative_name ?? "A relative";
    upsert(`${localIdentity(r)}|${conditionKey(r.title)}`, {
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
      source: "Recorded here",
      href: hrefFor(r.relative_id),
    });
  }
  for (const e of shared) {
    if (!includeShared(e)) continue;
    upsert(`${sharedIdentity(e)}|${conditionKey(e.title)}`, {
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
      source: `Shared by ${e.owner_family_name ?? "a connected family"}`,
      href: e.linked_member_id ? hrefFor(e.linked_member_id) : null,
    });
  }

  return [...rows.values()]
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
