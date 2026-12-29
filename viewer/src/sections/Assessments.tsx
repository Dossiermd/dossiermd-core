import { useFormatPreferences } from "@/lib/formatPreferences";
/**
 * Assessments — the standardised questionnaires a person took, and where each score sat.
 *
 * The severity vocabulary is the app's, imported not re-spelt (`@/lib/questionnaires`
 * `severityBadgeClass`), so "moderate" is the same colour offline as online.
 *
 * **What an archive cannot say.** The instrument catalog (a questionnaire's display name,
 * its questions, its band table) lives server-side in `app/services/questionnaire_catalog.py`
 * and is NOT exported — so the key is the honest label here (PHQ9, GAD7 …), exactly as
 * `~/data/report` already does it, and the stored `interpretation`/`severity` the server
 * computed at the time is shown rather than recomputed from bands nothing carries.
 */
import { MeasurementChart } from "@/components/MeasurementChart";
import { severityBadgeClass } from "@/lib/questionnaires";
import type { BucketPoint } from "@/lib/rollup";
import { civilNoonIso, formatDate } from "@/lib/utils";
import { Card } from "@dossiermd/shared/ui/card";
import { StatusPill } from "@dossiermd/shared/ui/section";
import { Table, TBody, TD, TH, THead, TR } from "@dossiermd/shared/ui/table";
import { ClipboardList } from "lucide-react";
import { useMemo } from "react";
import { PageHeader } from "~/components/PageHeader";
import { SectionEmpty } from "~/components/SectionEmpty";
import type { DatasetRows } from "~/data/datasets";
import { useMemberRows } from "~/data/hooks";
import { useMemberScope } from "~/data/scope";

type AssessmentRow = DatasetRows["assessments"];

/** The instrument's offline name. There is no catalog in an archive, so the key IS the name
 *  — upper-cased the way the report already labels it. */
export function questionnaireLabel(key: string): string {
  return key.toUpperCase();
}

export function Assessments() {
  const { memberId, members } = useMemberScope();
  const { rows, status } = useMemberRows("assessments", memberId);
  const groups = useMemo(() => groupRows(rows), [rows]);
  const name = (id: string) => members.find((m) => m.id === id)?.display_name ?? "Someone";
  const showMember = memberId == null && members.length > 1;

  return (
    <div className="mx-auto max-w-4xl">
      <PageHeader
        title="Assessments"
        subtitle="Every questionnaire in this archive, grouped by instrument, with the score and interpretation recorded at the time."
      />
      {groups.length === 0 ? (
        <SectionEmpty
          status={status}
          icon={<ClipboardList />}
          loading="Loading assessments…"
          title="No assessments in this archive"
          description="Questionnaires taken in the app appear here with their score, band and trend."
        />
      ) : (
        <div className="space-y-8">
          {groups.map((group) => (
            <InstrumentGroup
              key={group.key}
              group={group}
              memberName={name}
              showMember={showMember}
            />
          ))}
        </div>
      )}
    </div>
  );
}

interface Group {
  /** Member + questionnaire, so two people's PHQ-9s never share a trend line. */
  key: string;
  memberId: string;
  questionnaireKey: string;
  rows: AssessmentRow[];
}

function InstrumentGroup({
  group,
  memberName,
  showMember,
}: {
  group: Group;
  memberName: (id: string) => string;
  showMember: boolean;
}) {
  useFormatPreferences();
  const label = questionnaireLabel(group.questionnaireKey);
  const id = `assessment-${group.key.replace(/\W+/g, "-")}`;
  const newest = group.rows[0];
  return (
    <section aria-labelledby={id}>
      <div className="flex flex-wrap items-baseline gap-x-3">
        <h2 id={id} className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3">
          {label}
        </h2>
        {showMember && (
          <span className="text-xs text-muted-foreground">{memberName(group.memberId)}</span>
        )}
      </div>
      <Card className="mt-3 p-4">
        <p className="text-sm">
          Most recent:{" "}
          <span className="font-semibold tabular-nums">
            {scoreText(newest)}
          </span>{" "}
          on {formatDate(newest.taken_on)}
          {newest.interpretation ? ` — ${newest.interpretation}` : ""}
        </p>
        <RiskFlags row={newest} />
      </Card>
      <div className="mt-3">
        <Table>
          <THead>
            <TR>
              <TH>Taken</TH>
              <TH align="right">Score</TH>
              <TH>Band</TH>
              <TH>Interpretation</TH>
              <TH>Notes</TH>
            </TR>
          </THead>
          <TBody>
            {group.rows.map((row) => (
              <TR key={row.id}>
                <TD>{formatDate(row.taken_on)}</TD>
                <TD align="right" className="tabular-nums">
                  {scoreText(row)}
                </TD>
                <TD>
                  {row.severity ? (
                    <StatusPill className={`border ${severityBadgeClass(row.severity)}`}>
                      {row.severity}
                    </StatusPill>
                  ) : (
                    "—"
                  )}
                </TD>
                <TD>{row.interpretation || "—"}</TD>
                <TD>{row.notes || "—"}</TD>
              </TR>
            ))}
          </TBody>
        </Table>
      </div>
      <ScoreTrend label={label} rows={group.rows} />
    </section>
  );
}

/** One instrument's scores over time. Two or more sittings is the point at which a trend
 *  says anything; one is a number the table already shows. */
function ScoreTrend({ label, rows }: { label: string; rows: AssessmentRow[] }) {
  const points = useMemo(() => toPoints(rows), [rows]);
  if (points.length < 2) return null;
  const max = rows[0].max_score ?? null;
  return (
    <Card className="mt-3 p-4">
      <h3 className="text-xs font-semibold uppercase tracking-[0.1em] text-muted-foreground">
        {label} score over time
      </h3>
      <div className="mt-3">
        <MeasurementChart
        spokenTrend
          data={points}
          showControls={false}
          // The instrument's real scale where the archive carries it, so a maximum score
          // never looks like it has headroom. The BANDS aren't exportable (no catalog
          // offline), so the shading the live app draws is absent here by necessity.
          yDomain={max != null ? [0, max] : undefined}
          // Sittings are point-in-time events, not a continuous signal.
          discrete
          yLabel={max != null ? `${label} score (of ${max})` : `${label} score`}
          xLabel="Date"
          seriesLabel={label}
        />
      </div>
    </Card>
  );
}

/**
 * The item-level rules a sitting tripped — PHQ-9 item 9 / EPDS item 10 (self-harm) are the
 * standard examples. They are stored WITH the assessment (label + advice in the encrypted
 * payload, so they ride the archive), which matters here: a reader opening this file years
 * later sees the same "this mattered on its own" note the app showed, not a bare score in
 * the lowest band.
 *
 * **What an archive cannot say:** the crisis-line table is Tier-0 reference data keyed on
 * the account's country and is NOT exported (it would be stale by the time this is read).
 * So the offline surface points at the one number that is always right.
 */
function RiskFlags({ row }: { row: AssessmentRow }) {
  const flags = row.flags ?? [];
  if (flags.length === 0) return null;
  return (
    <div className="mt-3 space-y-2 rounded-md border border-destructive/40 bg-destructive/5 p-3">
      {flags.map((flag) => (
        <div key={flag.question_id}>
          <p className="text-sm font-semibold">{flag.label}</p>
          <p className="mt-0.5 text-sm">{flag.advice}</p>
        </div>
      ))}
      {flags.some((f) => f.crisis) && (
        <p className="text-sm text-muted-foreground">
          If this is happening now, contact your local emergency number or a crisis line in
          your country.
        </p>
      )}
    </div>
  );
}

// --- helpers -------------------------------------------------------------------------

function scoreText(row: AssessmentRow): string {
  return row.max_score != null ? `${row.score} / ${row.max_score}` : String(row.score);
}

/** Newest sitting first inside each (person × instrument) group; groups ordered by their
 *  own newest sitting, so the most recently used instrument leads the page. */
function groupRows(rows: AssessmentRow[]): Group[] {
  const byKey = new Map<string, Group>();
  for (const row of rows) {
    const key = `${row.member_id}:${row.questionnaire_key}`;
    const group = byKey.get(key);
    if (group) group.rows.push(row);
    else {
      byKey.set(key, {
        key,
        memberId: row.member_id,
        questionnaireKey: row.questionnaire_key,
        rows: [row],
      });
    }
  }
  const groups = [...byKey.values()];
  for (const group of groups) group.rows.sort((a, b) => b.taken_on.localeCompare(a.taken_on));
  return groups.sort((a, b) => b.rows[0].taken_on.localeCompare(a.rows[0].taken_on));
}

/**
 * Scores as chart points. A sitting dates a whole questionnaire, so each point is stamped at
 * midday UTC on `taken_on` — the same convention a day bucket uses, and the one that can't
 * slide onto the neighbouring calendar day.
 */
export function toPoints(rows: AssessmentRow[]): BucketPoint[] {
  // Newest first, also within a day: turned round before the sort, which leaves a day's order alone.
  return [...rows]
    .reverse()
    .sort((a, b) => a.taken_on.localeCompare(b.taken_on))
    .map((row) => ({
      id: row.id,
      member_id: row.member_id,
      metric_type: "other",
      custom_metric: row.questionnaire_key,
      unit: null,
      measured_at: civilNoonIso(row.taken_on),
      value: row.score,
      value2: null,
      notes: row.interpretation ?? null,
      source: "manual",
      source_id: null,
      source_label: null,
    }));
}
