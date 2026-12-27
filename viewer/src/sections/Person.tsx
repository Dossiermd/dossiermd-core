import { useFormatPreferences } from "@/lib/formatPreferences";
/**
 * One person — the archive's answer to "what do we have about them?".
 *
 * A summary page, not an editor: it groups their records the way a visit summary reads
 * (`groupClinicalRecords`, the same split the physician report uses — one definition, shared),
 * then hands off to the sections that own each domain rather than re-implementing them, so a
 * measurement links into its chart and a file into its preview.
 */
import { MemberAvatar } from "@/components/MemberAvatar";
import { documentName, documentTypeLabel, formatBytes } from "@/lib/documents";
import { birthIdentityLine } from "@/lib/emergencyCard";
import { groupClinicalRecords } from "@/lib/report";
import { formatDate, titleCase } from "@/lib/utils";
import { Badge } from "@dossiermd/shared/ui/badge";
import { Card } from "@dossiermd/shared/ui/card";
import { Table, TBody, TD, TH, THead, TR } from "@dossiermd/shared/ui/table";
import { UserRound } from "lucide-react";
import { useMemo } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { familyHistoryBackLabel, familyHistoryReturnPath, rosterSelector } from "@/lib/familyHistoryNavigation";
import { onsetAgeLabel, onsetPrecisionOf } from "@/lib/recordOnset";
import { PageHeader } from "~/components/PageHeader";
import { Panel } from "~/components/Panel";
import { SectionEmpty } from "~/components/SectionEmpty";
import type { DatasetRows } from "~/data/datasets";
import { recordDates } from "~/data/display";
import { useBoot, useDataset } from "~/data/hooks";
import { summariseSeries, summaryReading } from "~/data/series";
import { metricPath } from "~/sections/Measurements";
import { memberSummary } from "~/sections/People";

type RecordRow = DatasetRows["records"];

export function Person() {
  useFormatPreferences();
  const { id: memberId } = useParams();
  const intakeOmission = useBoot()?.manifest.dataset_omissions?.intake_submissions;
  const { rows: members, status } = useDataset("members");
  const { rows: records, status: recordsStatus } = useDataset("records");
  // Day buckets, not readings — see `summariseSeries`. A person page is a summary; it should
  // not be the page that pulls a decade of CGM off disk.
  const { rows: buckets, status: bucketsStatus } = useDataset("measurements_daily");
  const { rows: documents, status: documentsStatus } = useDataset("documents");
  const { rows: histories } = useDataset("social_histories");
  const { rows: intake, status: intakeStatus } = useDataset("intake_submissions");

  const member = members.find((m) => m.id === memberId);
  // Opened from family history (`?historySubject=<id>`): Back returns to that subject's
  // family history. Validated against this archive's roster; the shell's picker never changes.
  const [search] = useSearchParams();
  const context = rosterSelector(search, "historySubject", members.map((m) => m.id));
  const subject = context.state === "valid" ? members.find((m) => m.id === context.id) : undefined;
  const back = subject
    ? { to: familyHistoryReturnPath(subject.id), label: familyHistoryBackLabel(subject.display_name) }
    : { to: "/people", label: "All people" };
  const mine = useMemo(
    () => ({
      records: records
        .filter((r) => r.member_id === memberId)
        .sort((a, b) => (b.occurred_on ?? "").localeCompare(a.occurred_on ?? "")),
      series: summariseSeries(buckets.filter((b) => b.member_id === memberId)),
      documents: documents
        .filter((d) => d.member_id === memberId)
        .sort((a, b) => (b.document_date ?? "").localeCompare(a.document_date ?? "")),
      history: histories.find((h) => h.member_id === memberId) ?? null,
      intake: intake.filter((i) => i.member_id === memberId),
    }),
    [records, buckets, documents, histories, intake, memberId],
  );

  if (!member) {
    return (
      <div className="mx-auto max-w-4xl">
        <PageHeader title="Person" back={{ to: "/people", label: "All people" }} />
        <SectionEmpty
          status={status}
          icon={<UserRound />}
          loading="Loading this person…"
          title="This archive lists nobody at that address"
          description="They may have been added after the export, or the link is from another archive."
        />
      </div>
    );
  }

  const groups = groupClinicalRecords(mine.records);
  return (
    <div className="mx-auto max-w-4xl">
      <PageHeader
        title={member.display_name}
        back={back}
        subtitle={memberSummary(member, birthIdentityLine(member, formatDate))}
        actions={
          <MemberAvatar memberId={member.id} name={member.display_name} className="size-14" decorative />
        }
      />

      <div className="space-y-8">
        <Panel title="Records" status={recordsStatus} empty="No records for this person.">
          {mine.records.length > 0 && (
            <div className="space-y-4">
              <RecordGroup title="Allergies & intolerances" records={groups.allergies} />
              <RecordGroup title="Current conditions" records={groups.activeConditions} />
              <RecordGroup title="Resolved conditions" records={groups.pastConditions} />
              <RecordGroup title="Medications" records={groups.medications} />
              <RecordGroup title="Immunisations" records={groups.immunisations} />
              <RecordGroup title="Other" records={groups.other} />
            </div>
          )}
        </Panel>

        <Panel title="Latest measurements" status={bucketsStatus} empty="No readings for this person.">
          {mine.series.length > 0 && (
            <Table>
              <THead>
                <TR>
                  <TH>Metric</TH>
                  <TH align="right">Latest</TH>
                  <TH>Measured</TH>
                  <TH align="right">Readings</TH>
                </TR>
              </THead>
              <TBody>
                {mine.series.map((s) => (
                  <TR key={s.key}>
                    <TD>
                      <Link to={metricPath(s.key)} className="font-medium hover:text-primary">
                        {s.label}
                      </Link>
                    </TD>
                    <TD align="right" className="tabular-nums">
                      {summaryReading(s)}
                      {s.paired && (
                        <span className="ml-1 text-xs text-muted-foreground">systolic</span>
                      )}
                    </TD>
                    <TD>{formatDate(s.latestDay)}</TD>
                    <TD align="right" className="tabular-nums">
                      {s.count}
                    </TD>
                  </TR>
                ))}
              </TBody>
            </Table>
          )}
        </Panel>

        <Panel title="Documents" status={documentsStatus} empty="No files for this person.">
          {mine.documents.length > 0 && (
            <div className="space-y-2">
              {mine.documents.map((doc) => (
                <Card key={doc.id} className="p-3 transition-colors hover:border-primary/40">
                  <Link to={`/documents/${doc.id}`} className="block hover:text-primary">
                    <span className="block truncate font-medium">{documentName(doc)}</span>
                    <span className="block truncate text-xs text-muted-foreground">
                      {[
                        titleCase(documentTypeLabel(doc.document_type)),
                        doc.document_date ? formatDate(doc.document_date) : null,
                        formatBytes(doc.size_bytes),
                      ]
                        .filter(Boolean)
                        .join(" · ")}
                    </span>
                  </Link>
                </Card>
              ))}
            </div>
          )}
        </Panel>

        {mine.history && <SocialHistory history={mine.history} />}
        {(intakeOmission != null || intakeStatus === "ready" || intakeStatus === "missing" || mine.intake.length > 0) && (
          <IntakeSubmissions submissions={mine.intake} omission={intakeOmission} />
        )}
      </div>
    </div>
  );
}

function RecordGroup({ title, records }: { title: string; records: RecordRow[] }) {
  if (records.length === 0) return null;
  return (
    <div>
      <h3 className="text-xs font-semibold uppercase tracking-[0.1em] text-muted-foreground">
        {title}
      </h3>
      <div className="mt-2 space-y-2">
        {records.map((r) => (
          <Card key={r.id} className="p-3">
            <div className="flex flex-wrap items-baseline gap-x-2">
              <span className="font-medium">{r.title}</span>
              {r.is_hereditary && (
                <Badge variant="secondary" className="shrink-0">
                  hereditary
                </Badge>
              )}
              <span className="text-xs text-muted-foreground">{recordDates(r)}</span>
              {/* The same onset rule as History — hereditary records, or a known age. */}
              {(r.is_hereditary || onsetPrecisionOf(r) !== "unknown") && (
                <span className="text-xs text-muted-foreground">{onsetAgeLabel(r)}</span>
              )}
            </div>
            {r.body && <p className="mt-1 text-sm text-muted-foreground">{r.body}</p>}
            {r.code_display && (
              <p className="mt-1 text-xs text-ink-3">
                {r.code_display}
                {r.code ? ` · ${r.code}` : ""}
              </p>
            )}
          </Card>
        ))}
      </div>
    </div>
  );
}

function SocialHistory({ history }: { history: DatasetRows["social_histories"] }) {
  useFormatPreferences();
  const lines: [string, string][] = [];
  if (history.smoking_status) lines.push(["Smoking", titleCase(history.smoking_status)]);
  if (history.smoking_quit_date) lines.push(["Quit", formatDate(history.smoking_quit_date)]);
  if (history.cigarettes_per_day != null)
    lines.push(["Cigarettes / day", String(history.cigarettes_per_day)]);
  if (history.smoking_years != null) lines.push(["Years smoked", String(history.smoking_years)]);
  if (history.alcohol_units_per_week != null)
    lines.push(["Alcohol units / week", String(history.alcohol_units_per_week)]);
  if (lines.length === 0) return null;
  return (
    <section aria-labelledby="person-lifestyle">
      <h2
        id="person-lifestyle"
        className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
      >
        Lifestyle
      </h2>
      <Card className="mt-3 p-4">
        <dl className="grid gap-x-6 gap-y-2 sm:grid-cols-2">
          {lines.map(([label, value]) => (
            <div key={label} className="flex justify-between gap-4 text-sm">
              <dt className="text-muted-foreground">{label}</dt>
              <dd className="font-medium tabular-nums">{value}</dd>
            </div>
          ))}
        </dl>
      </Card>
    </section>
  );
}

function IntakeSubmissions({
  submissions,
  omission,
}: {
  submissions: DatasetRows["intake_submissions"][];
  omission?: string;
}) {
  useFormatPreferences();
  // Missing metadata in older archives says nothing about completeness. Never echo
  // future omission codes, or let display preferences override dataset authorization.
  const notice = omission === "not_authorized"
    ? "Health-history questionnaires were not included because this export was not authorized to contain them."
    : omission != null
      ? "Some data was not included in this archive."
      : submissions.length === 0
        ? "No health-history questionnaires are included in this archive."
        : null;
  return (
    <section aria-labelledby="person-intake">
      <h2 id="person-intake" className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3">
        Health-history questionnaires
      </h2>
      <div className="mt-3">
        {notice ? <p className="text-sm text-muted-foreground">{notice}</p> : <Table>
          <THead>
            <TR>
              <TH>Submitted</TH>
              <TH>Source</TH>
              <TH>Status</TH>
              <TH>Answered</TH>
            </TR>
          </THead>
          <TBody>
            {[...submissions]
              .sort((a, b) => b.created_at.localeCompare(a.created_at))
              .map((s) => (
                <TR key={s.id}>
                  <TD>{formatDate(s.created_at)}</TD>
                  <TD>{titleCase(s.source)}</TD>
                  <TD>{titleCase(s.status)}</TD>
                  <TD>{answeredGroups(s.answers).join(", ") || "—"}</TD>
                </TR>
              ))}
          </TBody>
        </Table>}
      </div>
    </section>
  );
}

/** Which parts of the questionnaire were actually filled in — the answers themselves are the
 *  person's records by now, so this page names the groups rather than re-listing them. */
function answeredGroups(answers: unknown): string[] {
  if (!answers || typeof answers !== "object") return [];
  return Object.entries(answers as Record<string, unknown>)
    .filter(([, value]) => (Array.isArray(value) ? value.length > 0 : value != null))
    .map(([key]) => titleCase(key));
}
