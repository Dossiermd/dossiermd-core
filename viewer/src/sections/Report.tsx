import { useFormatPreferences } from "@/lib/formatPreferences";
/**
 * The physician report — assembled offline, printed offline.
 *
 * This is the archive's most practical page: a reader can walk into an appointment with a
 * printout years after the export, with no account and no network. `~/data/report` rebuilds
 * the same `Report` shape the server assembles (privacy rules included — Tier-2 records,
 * "keep private" medications and free-text lifestyle notes never ride it), and web's
 * `ReportView` — the ONE renderer behind the share link, the in-app builder and the print
 * route — draws it unchanged. A report is about one person, so choosing several people builds
 * one after another: each starts its own printed page under its own name.
 *
 * **Building is an explicit act, and it loads only what was asked for.** A report can touch
 * nearly every dataset in the archive, including every reading, so the page opens as pickers
 * alone and reads nothing until "Build report". Even then it loads only the datasets the
 * TICKED sections need ({@link REPORT_SECTION_DATASETS}) — a conditions-only report never
 * opens the food diary — and says how far along it is while it does.
 *
 * `forPrint` pins every collapsible open: nothing on paper should be hidden behind a toggle.
 * The shell's nav, header and banner drop out under `@media print` so the page prints as the
 * handout, not as a screenshot of an app.
 *
 * **Printing is held until what prints is what was shown.** `ReportView`'s own Print
 * button is suppressed; this page owns the ONE "Print / Save PDF" action, enabled only once
 * every selected dataset has loaded without a shard error. Any edit to the people or sections
 * discards the built report: Print waits for another "Build report". A report that lists
 * relatives' conditions also waits for the acknowledgement the app asks for.
 * Nothing prints on mount or navigation.
 */
import { ReportView } from "@/components/ReportView";
import { EmptyState, Spinner } from "@/components/ui/feedback";
import { reportNeedsHereditaryAcknowledgment, reportSectionLabel } from "@/lib/report";
import { REPORT_REVIEW_COPY } from "@/lib/reportReview";
import type { Relationship, ReportSection } from "@/lib/types";
import { formatDate } from "@/lib/utils";
import { Card } from "@dossiermd/shared/ui/card";
import { FileText, FileWarning, Printer } from "lucide-react";
import { useMemo, useState } from "react";
import { PageHeader } from "~/components/PageHeader";
import type { DatasetKey } from "~/data/contract";
import { useBoot, useLoadedRows } from "~/data/hooks";
import { datasetState, rangeDelivered } from "~/data/loader";
import { useMemberScope } from "~/data/scope";
import { buildReport, VIEWER_DEFAULT_SECTIONS, VIEWER_REPORT_SECTIONS } from "~/data/report";
import { archivePolicies } from "~/data/measurementSummary";
import { hasBloodRelatives } from "~/data/tree";

/**
 * What each report section reads. Hand-kept against `buildReport` — and pinned by
 * `Report.test.tsx`, which runs the builder over a recording proxy and fails if a section
 * touches a dataset this map doesn't declare (or declares one it never touches).
 */
export const REPORT_SECTION_DATASETS: Record<ReportSection, DatasetKey[]> = {
  profile: [],
  // Immunisations ride the records section — the backend's report puts them together.
  records: ["records", "immunizations"],
  measurements: ["measurements"],
  // The source document decides whether a panel read from it may leave.
  labs: ["lab_panels", "documents", "collections", "records"],
  hereditary: ["members", "relationships", "records"],
  // Computed server-side (the case-crossover engine): an archive cannot fill it.
  triggers: [],
  supplements: ["supplements"],
  treatments: ["treatment_cycles"],
  lifestyle: ["social_histories"],
  nutrition: ["food_entries"],
  exercise: ["workouts"],
  sleep: ["sleep_entries"],
  assessments: ["assessments"],
  cycle: ["cycle_logs"],
  // Records too: a file linked to a private record is private.
  documents: ["documents", "collections", "records"],
};

/** Read for every report, whatever the sections: the report is ABOUT a person. */
const ALWAYS: DatasetKey[] = ["members"];

/** Every dataset a report can read — the registry/coverage answer for this section. */
export const REPORT_DATASETS: DatasetKey[] = [
  ...new Set([...ALWAYS, ...Object.values(REPORT_SECTION_DATASETS).flat()]),
];

/** The datasets a particular choice of sections needs. */
export function datasetsForSections(sections: readonly string[]): DatasetKey[] {
  const keys = new Set<DatasetKey>(ALWAYS);
  for (const section of sections) {
    for (const key of REPORT_SECTION_DATASETS[section as ReportSection] ?? []) keys.add(key);
  }
  return [...keys];
}

export function Report() {
  const boot = useBoot();
  const { members, memberId } = useMemberScope();
  // Default to whoever the shell is showing: an appointment is about one person.
  const [chosen, setChosen] = useState<string[] | null>(null);
  // A fresh report opens with the safe defaults; sensitive sections are opt-in.
  const [sections, setSections] = useState<ReportSection[]>(VIEWER_DEFAULT_SECTIONS);
  const [built, setBuilt] = useState(false);

  const selected = members.map((m) => m.id)
    .filter((id) => (chosen ? chosen.includes(id) : !memberId || id === memberId));
  const empty = selected.length === 0 || sections.length === 0;

  // An edit changes what the report would say, so the built one (and its Print) is discarded
  // until the reader asks again.
  const toggleMember = (id: string) => {
    setBuilt(false);
    setChosen((current) => {
      const base = current ?? selected;
      return base.includes(id) ? base.filter((x) => x !== id) : [...base, id];
    });
  };
  const toggleSection = (key: ReportSection) => {
    setBuilt(false);
    setSections((current) =>
      current.includes(key) ? current.filter((x) => x !== key) : [...current, key],
    );
  };

  return (
    <div className="mx-auto max-w-4xl">
      <div className="print:hidden">
        <PageHeader
          title="Report"
          subtitle="Choose who it covers and what it shows, then print it. Everything is assembled here on your device."
        />
        <Card className="mb-6 space-y-4 p-4">
          <fieldset>
            <legend className="text-xs font-semibold uppercase tracking-[0.12em] text-ink-3">
              People
            </legend>
            <div className="mt-2 flex flex-wrap gap-x-5 gap-y-2">
              {members.map((member) => (
                <Check
                  key={member.id}
                  label={member.display_name}
                  checked={selected.includes(member.id)}
                  onChange={() => toggleMember(member.id)}
                />
              ))}
            </div>
          </fieldset>
          <fieldset>
            <legend className="text-xs font-semibold uppercase tracking-[0.12em] text-ink-3">
              Sections
            </legend>
            <div className="mt-2 flex flex-wrap gap-x-5 gap-y-2">
              {VIEWER_REPORT_SECTIONS.map((key) => (
                <Check
                  key={key}
                  label={reportSectionLabel(key)}
                  checked={sections.includes(key)}
                  onChange={() => toggleSection(key)}
                />
              ))}
            </div>
          </fieldset>
          <p className="text-xs text-ink-3">
            Trigger patterns are computed by the server, so an archive can&rsquo;t rebuild
            them. They are left out rather than guessed at.
          </p>
          {!built && (
            <button
              type="button"
              disabled={empty}
              onClick={() => setBuilt(true)}
              className="min-h-[44px] rounded-xl bg-primary px-4 py-2 text-sm font-semibold text-primary-foreground transition-opacity hover:opacity-90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 disabled:opacity-50"
            >
              Build report
            </button>
          )}
        </Card>
      </div>

      {empty ? (
        <EmptyState
          icon={<FileWarning />}
          title={selected.length === 0 ? "Pick at least one person" : "Pick at least one section"}
          description={
            selected.length === 0
              ? "A report is about somebody; choose who this one covers."
              : "An empty report would say nothing; tick the parts a clinician should see."
          }
        />
      ) : !built ? (
        <EmptyState
          icon={<FileText />}
          title="Nothing has been read yet"
          description="A report can touch every part of an archive, so it is assembled only when you ask for it."
        />
      ) : (
        <ReportBody
          key={[...selected, ...sections].join("|")}
          sections={sections}
          memberIds={selected}
          generatedAt={boot?.manifest.created_at}
          familyName={boot?.manifest.family.name}
        />
      )}
    </div>
  );
}

/** The reports themselves, one per person — mounted only once the reader asks, so nothing loads before then. */
function ReportBody({
  sections,
  memberIds,
  generatedAt,
  familyName,
}: {
  sections: ReportSection[];
  memberIds: string[];
  generatedAt: string | undefined;
  familyName: string | undefined;
}) {
  useFormatPreferences();
  const boot = useBoot();
  const keys = useMemo(() => datasetsForSections(sections), [sections]);
  const { rows, ready, loaded, total, errors } = useLoadedRows(keys);
  const reports = useMemo(
    () =>
      ready
        ? memberIds.map((memberId) => ({
            memberId,
            report: buildReport(rows, {
              memberId,
              sections,
              // An archive is a snapshot: the report is "as of" the export, never as of today.
              generatedAt,
              archive: boot,
              measurementsComplete: rangeDelivered("measurements"),
            }),
          }))
        : null,
    [ready, rows, memberIds, sections, generatedAt, boot],
  );

  // Any change of people or sections remounts this body, so the next report asks again.
  const [acknowledged, setAcknowledged] = useState(false);
  const needsAck = reports?.some(({ report }) => reportNeedsHereditaryAcknowledgment(report)) ?? false;
  // What the hereditary section covers. An archive can hold only some of a family, so neither a
  // short list nor an empty one may read as the whole family's history.
  // Unread relationships are reported by the alert below, never as "no relatives".
  const relationshipsStatus = datasetState("relationships").status;
  const hereditaryNote = (memberId: string, name: string) =>
    !sections.includes("hereditary") || relationshipsStatus === "error" ? null
      : relationshipsStatus === "missing" ? "Hereditary risk is empty: this archive has no record of how people are related."
        : hasBloodRelatives(rows.members ?? [], (rows.relationships ?? []) as Relationship[], memberId)
          ? "Hereditary risk covers only the people and relationships in this archive."
          : `Hereditary risk is empty: this archive has no record of blood relatives of ${name}.`;

  // Print only a complete, fully loaded report.
  const printable = reports != null && errors.length === 0 && (!needsAck || acknowledged);
  const actions = (
    <div className="mb-4 flex flex-col items-end gap-3 print:hidden">
      {needsAck && (
        <label className="flex w-full items-start gap-2 rounded-md border border-ochre/40 bg-ochre-tint p-3 text-sm text-foreground">
          <input
            type="checkbox"
            className="mt-0.5"
            checked={acknowledged}
            onChange={(e) => setAcknowledged(e.target.checked)}
          />
          <span>{REPORT_REVIEW_COPY.HEREDITARY_ACK}</span>
        </label>
      )}
      <button
        type="button"
        disabled={!printable}
        onClick={() => {
          if (printable) window.print();
        }}
        className="inline-flex min-h-[44px] shrink-0 items-center rounded-xl border border-border bg-card px-4 py-2 text-sm font-semibold transition-colors hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 disabled:opacity-50"
      >
        <Printer className="mr-2 size-4" aria-hidden="true" /> Print / Save PDF
      </button>
    </div>
  );

  if (!reports) {
    return (
      <>
        {actions}
        <Card role="status" className="p-6 text-center">
          <Spinner decorative className="mx-auto mb-2 size-5" />
          <p className="text-sm font-medium">Assembling the report…</p>
          <p className="mt-1 text-sm text-muted-foreground">
            {loaded} of {total} part{total === 1 ? "" : "s"} read from this archive.
          </p>
        </Card>
      </>
    );
  }

  return (
    <>
      {actions}
      {errors.length > 0 && (
        <p role="alert" className="mb-3 rounded-lg border border-ochre/40 bg-ochre-tint px-3 py-2 text-sm text-foreground print:hidden">
          {errors.length} part{errors.length === 1 ? "" : "s"} of this archive couldn&rsquo;t be
          read ({errors.join(", ")}), so the report below leaves them out.
        </p>
      )}
      {reports.map(({ memberId, report }, i) => (
        <div key={memberId} className={i > 0 ? "mt-12 break-before-page border-t pt-8 print:mt-0 print:border-0 print:pt-0" : undefined}>
          {sections.includes("measurements") && report.measurement_counts && <p className="mb-3 text-sm text-muted-foreground">
            {report.measurement_counts.included} eligible readings · {report.measurement_counts.excluded} excluded from calculations.
            {/* Summaries come from the archive's report-scope policy; an older archive has none. */}
            {archivePolicies(boot).status !== "ready" && " Summary unavailable — offline measurement policy is not available for this window."}
          </p>}
          {sections.includes("measurements") && report.measurement_unavailable_reason && (
            <p className="mb-3 rounded-md border border-border bg-muted/40 px-3 py-2 text-sm text-muted-foreground">
              {report.measurement_unavailable_reason}
            </p>
          )}
          {hereditaryNote(memberId, report.member_name) && (
            <p className="mb-3 rounded-md border border-border bg-muted/40 px-3 py-2 text-sm text-muted-foreground">
              {hereditaryNote(memberId, report.member_name)}
            </p>
          )}
          <ReportView
            report={report}
            forPrint
            showPrint={false}
            metaLine={`From an archive exported ${formatDate(
              generatedAt ?? new Date().toISOString(),
            )} · ${familyName ?? "this family"}`}
          />
        </div>
      ))}
    </>
  );
}

function Check({
  label,
  checked,
  onChange,
}: {
  label: string;
  checked: boolean;
  onChange: () => void;
}) {
  return (
    <label className="flex min-h-[36px] cursor-pointer items-center gap-2 py-1 text-sm">
      <input
        type="checkbox"
        checked={checked}
        onChange={onChange}
        className="size-4 rounded border-border text-primary focus-visible:ring-2 focus-visible:ring-ring"
      />
      {label}
    </label>
  );
}
