/**
 * Search across an archive, with no search engine.
 *
 * The live app searches server-side (`app/api/search.py`), decrypting names through one
 * bounded crypto boundary. Offline there is nothing to ask: the rows are already here, in
 * memory, in the tens of thousands at most — so this is a flat index of one entry per
 * findable thing and a tokenised substring match over it. No library, no fuzzy matching,
 * no ranking model; a person looking for "metformin" wants the word they typed.
 *
 * Kinds mirror the app's own result kinds so the shell can reuse the same icon/route
 * vocabulary, and the routes are the app's real paths (see `web/src/lib/nav.ts`).
 */
import { describeSchedule, scheduleOf } from "@/lib/doseSchedule";
import { episodeKindLabel } from "@/lib/episodes";
import { vaccineName } from "@/lib/immunizations";
import { customMetricLabel, measurementSeriesKey, metricLabel } from "@/lib/schedule";
import { formatClock, formatDate } from "@/lib/utils";
import { activityLabel } from "@/lib/workouts";
import type { DatasetKey } from "./contract";
import type { LoadedRows } from "./datasets";

export type SearchKind =
  | "record"
  | "document"
  | "journal"
  | "lab_panel"
  | "supplement"
  | "provider"
  | "event"
  | "immunization"
  | "genetic_variant"
  | "workout"
  | "episode"
  | "assessment"
  | "metric";

export interface SearchEntry {
  /** Where selecting this result goes — an app route, with the row's id as a query param
   *  so the destination section can open it. */
  route: string;
  /** Whose it is, so results can be scoped to the selected person. Null = family-wide. */
  memberId: string | null;
  kind: SearchKind;
  title: string;
  /** One line of context under the title (date, type, dose …). */
  sub: string;
  /** Everything matchable about this entry, lower-cased — title included. */
  haystack: string;
  /** The entry's own date, if it has one; the tiebreak between equally-good matches. */
  at?: string;
}

/** The datasets {@link buildSearchIndex} reads — what the shell loads before it can search.
 *  Keep in step with the loops below: a dataset indexed but not listed here would silently
 *  contribute nothing. */
export const SEARCH_DATASETS = [
  "members",
  "records",
  "documents",
  "journal_entries",
  "lab_panels",
  "supplements",
  "care_providers",
  "events",
  "immunizations",
  "genetic_variants",
  "workouts",
  "episodes",
  "assessments",
  "measurements",
] as const satisfies readonly DatasetKey[];

/** `exportedOn` is the archive's export date (`manifest.created_at`): a regimen row from an
 *  archive that predates `schedule` anchors its legacy schedule there when it has no start
 *  date, exactly as the regimen page does — so a hit and its card read the same. */
export function buildSearchIndex(rows: LoadedRows, exportedOn: string): SearchEntry[] {
  const out: SearchEntry[] = [];
  const memberNames = new Map((rows.members ?? []).map(member => [member.id, member.display_name]));
  const push = (entry: Omit<SearchEntry, "haystack">, ...extra: (string | null | undefined)[]) => {
    out.push({
      ...entry,
      haystack: [entry.title, entry.sub, ...extra].filter(Boolean).join(" ").toLowerCase(),
    });
  };

  for (const r of rows.records ?? []) {
    push(
      {
        route: `/history?record=${r.id}`,
        memberId: r.member_id,
        kind: "record",
        title: r.title,
        sub: [label(r.record_type), formatDate(r.occurred_on)].filter(Boolean).join(" · "),
        at: r.occurred_on ?? undefined,
      },
      r.body,
      r.code_display,
      r.code,
    );
  }

  for (const d of rows.documents ?? []) {
    // No `tags` here: folder tags are Tier-0 metadata the archive doesn't export, so
    // there is nothing to search (see the delta list in ./datasets.ts).
    push({
      route: `/documents?doc=${d.id}`,
      memberId: d.member_id,
      kind: "document",
      title: d.display_name ?? d.filename,
      sub: [label(d.document_type), formatDate(d.document_date)].filter(Boolean).join(" · "),
      at: d.document_date ?? undefined,
    }, d.filename);
  }

  for (const j of rows.journal_entries ?? []) {
    const firstLine = (j.text ?? "").split("\n").find((line) => line.trim()) ?? "";
    push(
      {
        route: `/journal?date=${j.entry_date}`,
        memberId: j.member_id,
        kind: "journal",
        title: firstLine.slice(0, 80) || "Journal entry",
        sub: [formatDate(j.entry_date), (j.tags ?? []).join(", ")].filter(Boolean).join(" · "),
        at: j.entry_date,
      },
      // The whole entry is searchable; only its first line is shown.
      j.text,
    );
  }

  for (const p of rows.lab_panels ?? []) {
    const analytes = (p.results ?? []).map((r) => r.analyte);
    push(
      {
        route: `/labs?panel=${p.id}`,
        memberId: p.member_id,
        kind: "lab_panel",
        title: p.panel_name || p.panel_type,
        sub: [formatDate(p.collected_on), p.lab_name].filter(Boolean).join(" · "),
        at: p.collected_on,
      },
      analytes.join(" "),
      p.notes,
    );
  }

  for (const s of rows.supplements ?? []) {
    const medication = s.kind === "medication";
    push(
      {
        route: `${medication ? "/medications" : "/supplements"}?item=${encodeURIComponent(s.id)}`,
        memberId: s.member_id,
        kind: "supplement",
        title: s.name,
        sub: [
          medication ? "Medication" : "Supplement",
          memberNames.get(s.member_id),
          s.brand,
          doseLine(s.dose, s.dose_unit),
          describeSchedule(scheduleOf(s, exportedOn), formatClock),
        ]
          .filter(Boolean)
          .join(" · "),
        at: s.started_on ?? undefined,
      },
      s.notes,
      s.unii_display,
      s.supplement_class,
    );
  }

  for (const c of rows.care_providers ?? []) {
    push(
      {
        route: `/care-team?provider=${c.id}`,
        memberId: c.member_id ?? null,
        kind: "provider",
        title: c.name,
        sub: [c.specialty, c.phone].filter(Boolean).join(" · "),
      },
      c.email,
      c.address,
      c.notes,
    );
  }

  for (const e of rows.events ?? []) {
    push(
      {
        route: `/calendar?event=${e.id}`,
        memberId: e.member_id,
        kind: "event",
        title: e.title,
        sub: [label(e.event_type), formatDate(e.scheduled_for)].filter(Boolean).join(" · "),
        at: e.scheduled_for,
      },
      e.notes,
      e.location,
    );
  }

  for (const i of rows.immunizations ?? []) {
    push(
      {
        route: `/immunizations?dose=${i.id}`,
        memberId: i.member_id,
        kind: "immunization",
        title: vaccineName(i.vaccine_code),
        sub: [formatDate(i.given_on), i.provider].filter(Boolean).join(" · "),
        at: i.given_on ?? undefined,
      },
      i.vaccine_code,
      i.notes,
    );
  }

  for (const g of rows.genetic_variants ?? []) {
    push(
      {
        route: `/genetics?variant=${g.id}`,
        memberId: g.member_id,
        kind: "genetic_variant",
        title: [g.gene, g.variant].filter(Boolean).join(" "),
        sub: [g.classification, g.condition, formatDate(g.tested_on)].filter(Boolean).join(" · "),
        at: g.tested_on ?? undefined,
      },
      g.lab,
      g.zygosity,
      g.notes,
    );
  }

  for (const w of rows.workouts ?? []) {
    const exercises = (w.exercises ?? []).map((ex) => ex.name);
    push(
      {
        route: `/exercise?session=${w.id}`,
        memberId: w.member_id,
        kind: "workout",
        title: w.title || activityLabel(w.activity_type),
        sub: [formatDate(w.performed_on), exercises.slice(0, 3).join(", ")].filter(Boolean).join(" · "),
        at: w.performed_on,
      },
      exercises.join(" "),
      w.class_name,
      w.studio,
      w.instructor,
      w.notes,
    );
  }

  for (const e of rows.episodes ?? []) {
    push(
      {
        route: `/episodes?episode=${e.id}`,
        memberId: e.member_id,
        kind: "episode",
        title: episodeKindLabel(e.kind),
        sub: [formatDate(e.started_at), e.severity ? `severity ${e.severity}` : null]
          .filter(Boolean)
          .join(" · "),
        at: e.started_at,
      },
      e.notes,
      Object.values(e.fields ?? {}).join(" "),
    );
  }

  for (const a of rows.assessments ?? []) {
    push({
      route: `/assessments?key=${a.questionnaire_key}`,
      memberId: a.member_id,
      kind: "assessment",
      title: a.questionnaire_key.toUpperCase(),
      sub: [formatDate(a.taken_on), `${a.score}/${a.max_score}`, a.severity].filter(Boolean).join(" · "),
      at: a.taken_on,
    });
  }

  // Measurements are searched by SERIES, not reading: "glucose" should find the chart, not
  // 40 000 numbers. One entry per (person, series), using the app's own labels.
  const series = new Map<string, { count: number; latest: string; entry: SearchEntry }>();
  for (const m of rows.measurements ?? []) {
    const key = measurementSeriesKey(m);
    const id = `${m.member_id}:${key}`;
    const seen = series.get(id);
    if (seen) {
      seen.count += 1;
      if (m.measured_at > seen.latest) seen.latest = m.measured_at;
      continue;
    }
    const title =
      m.metric_type === "other" && m.custom_metric
        ? customMetricLabel(m.custom_metric)
        : metricLabel(m.metric_type);
    series.set(id, {
      count: 1,
      latest: m.measured_at,
      entry: {
        route: `/measurements?member=${m.member_id}&metric=${encodeURIComponent(key)}`,
        memberId: m.member_id,
        kind: "metric",
        title,
        sub: "",
        haystack: [title, m.custom_metric, m.unit].filter(Boolean).join(" ").toLowerCase(),
      },
    });
  }
  for (const { count, latest, entry } of series.values()) {
    out.push({
      ...entry,
      sub: `${count} reading${count === 1 ? "" : "s"} · latest ${formatDate(latest)}`,
      at: latest,
    });
  }

  return out;
}

/** Score entries against a query. Every token must appear somewhere; a token in the TITLE
 *  outweighs one buried in the body, and the newest entry wins a tie. */
export function searchIndex(entries: SearchEntry[], query: string, limit = 40): SearchEntry[] {
  const tokens = query.toLowerCase().split(/\s+/).filter(Boolean);
  if (tokens.length === 0) return [];

  const scored: { entry: SearchEntry; score: number }[] = [];
  for (const entry of entries) {
    const title = entry.title.toLowerCase();
    let score = 0;
    let matchedAll = true;
    for (const token of tokens) {
      const inTitle = title.includes(token);
      const inHaystack = entry.haystack.includes(token);
      if (!inTitle && !inHaystack) {
        matchedAll = false;
        break;
      }
      if (inTitle) score += title.startsWith(token) ? 12 : 8;
      else score += 2;
    }
    if (matchedAll) scored.push({ entry, score });
  }

  scored.sort((a, b) => b.score - a.score || (b.entry.at ?? "").localeCompare(a.entry.at ?? ""));
  return scored.slice(0, limit).map((s) => s.entry);
}

/** "sleep_study" → "Sleep study" — the same shape the app's badges use. */
function label(value: string): string {
  return value.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase());
}

function doseLine(dose: number | null | undefined, unit: string | null | undefined): string {
  if (dose == null) return "";
  return `${dose}${unit ? ` ${unit}` : ""}`;
}
