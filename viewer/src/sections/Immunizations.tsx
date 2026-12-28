import { useFormatPreferences } from "@/lib/formatPreferences";
/**
 * Immunisations — what was given, and where that leaves the catalog schedule.
 *
 * The vaccine catalog and the schedule maths are the app's (`@/lib/immunizations`:
 * `VACCINES`, `vaccineName`, `scheduleStatus`, `summarize`, `doseStatusLabel`) —
 * a curated client-side catalog, which is exactly why it still works with no server.
 *
 * Age is taken AS OF THE EXPORT, so "overdue" means what it meant on the day the archive was
 * made. Recomputing it against the reader's clock would turn a complete childhood schedule
 * into a wall of red the moment the child grew up. Someone who has died has no schedule at all:
 * their doses are listed, and nothing is due.
 */
import { hasDiedLine } from "@/lib/age";
import {
  doseDueOn,
  doseStatusLabel,
  nextDoseLine,
  scheduleStatus,
  summarize,
  vaccineName,
  type DoseStatus,
} from "@/lib/immunizations";
import type { Immunization } from "@/lib/types";
import { formatDate } from "@/lib/utils";
import { Card } from "@dossiermd/shared/ui/card";
import { StatusPill } from "@dossiermd/shared/ui/section";
import { Table, TBody, TD, TH, THead, TR } from "@dossiermd/shared/ui/table";
import { Syringe } from "lucide-react";
import { useMemo } from "react";
import { PageHeader } from "~/components/PageHeader";
import { SectionEmpty } from "~/components/SectionEmpty";
import type { MemberRow } from "~/data/datasets";
import { useBoot, useMemberRows } from "~/data/hooks";
import { useMemberScope } from "~/data/scope";

const STATUS_TONE: Record<DoseStatus, string> = {
  given: "bg-sage-tint text-sage",
  // Not up to date, and not a missed dose: neither is a colour of its own.
  date_unknown: "bg-muted text-muted-foreground",
  no_record: "bg-muted text-muted-foreground",
  not_needed: "bg-muted text-muted-foreground",
  due: "bg-ochre-tint text-ochre",
  overdue: "bg-clay-tint text-clay",
  upcoming: "bg-muted text-muted-foreground",
  // Neither carries urgency: an unrecorded age is a gap, a closed window is not a claim.
  unknown: "bg-muted text-muted-foreground",
  not_applicable: "bg-muted text-muted-foreground",
};

export function Immunizations() {
  useFormatPreferences();
  const boot = useBoot();
  const { memberId, member, members } = useMemberScope();
  const { rows, status } = useMemberRows("immunizations", memberId);
  const exportedOn = (boot?.manifest.created_at ?? "").slice(0, 10);
  const subjects = member ? [member] : members;
  const showMember = subjects.length > 1;

  return (
    <div className="mx-auto max-w-4xl">
      <PageHeader
        title="Immunisations"
        subtitle="Every vaccination in this archive, and how the recorded doses line up with the routine schedule."
      />
      {rows.length === 0 ? (
        <SectionEmpty
          status={status}
          icon={<Syringe />}
          loading="Loading vaccinations…"
          title="No vaccinations in this archive"
          description="Vaccinations recorded in the app appear here with their date, provider and batch."
        />
      ) : (
        <div className="space-y-10">
          <section aria-labelledby="immunisation-given">
            <h2
              id="immunisation-given"
              className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
            >
              Given
            </h2>
            <div className="mt-3">
              <Table>
                <THead>
                  <TR>
                    {showMember && <TH>Person</TH>}
                    <TH>Vaccine</TH>
                    <TH align="right">Dose</TH>
                    <TH>Given</TH>
                    <TH>Provider</TH>
                    <TH>Batch</TH>
                  </TR>
                </THead>
                <TBody>
                  {[...(rows as Immunization[])]
                    .sort((a, b) => (b.given_on ?? "").localeCompare(a.given_on ?? ""))
                    .map((row) => (
                      <TR key={row.id}>
                        {showMember && (
                          <TD>
                            {members.find((m) => m.id === row.member_id)?.display_name ?? "—"}
                          </TD>
                        )}
                        <TD>{[vaccineName(row.vaccine_code), row.brand].filter(Boolean).join(" · ")}</TD>
                        <TD align="right" className="tabular-nums">
                          {row.dose_number ?? "—"}
                        </TD>
                        <TD>{row.given_on ? formatDate(row.given_on) : "Date unknown"}</TD>
                        <TD>{row.provider || "—"}</TD>
                        <TD>{[row.lot, row.site].filter(Boolean).join(" · ") || "—"}</TD>
                      </TR>
                    ))}
                </TBody>
              </Table>
            </div>
          </section>

          {subjects.map((subject) =>
            subject.is_deceased ? (
              <p key={subject.id} className="text-sm text-muted-foreground">
                {hasDiedLine(subject.display_name)}
              </p>
            ) : (
              <Schedule
                key={subject.id}
                member={subject}
                records={(rows as Immunization[]).filter((r) => r.member_id === subject.id)}
                exportedOn={exportedOn}
                showName={showMember}
              />
            ),
          )}
        </div>
      )}
    </div>
  );
}

/** The catalog schedule for one person, resolved against what they actually received. */
function Schedule({
  member,
  records,
  exportedOn,
  showName,
}: {
  member: MemberRow;
  records: Immunization[];
  exportedOn: string;
  showName: boolean;
}) {
  useFormatPreferences();
  const schedule = useMemo(
    () => scheduleStatus(records, member.birth_date, exportedOn),
    [records, member, exportedOn],
  );
  const summary = useMemo(() => summarize(schedule, records), [schedule, records]);
  // A dose the person is not near yet is noise on a record page, and one whose routine
  // window has closed for them is not a gap at all — show what happened and what was
  // outstanding at export. Same `not_applicable` idiom as the Screening section.
  const shown = schedule.filter(
    (dose) => dose.status !== "upcoming" && dose.status !== "not_applicable",
  );
  const next = nextDoseLine(schedule, member.birth_date);
  const id = `schedule-${member.id}`;

  return (
    <section aria-labelledby={id}>
      <h2 id={id} className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3">
        {showName ? `${member.display_name} — routine schedule` : "Routine schedule"}
      </h2>
      <Card className="mt-3 p-4">
        <p className="text-sm">
          {summary.recorded} recorded · {summary.given} credited against the catalog ·{" "}
          {summary.due} due · {summary.overdue} overdue
          {exportedOn ? `, as of ${formatDate(exportedOn)}` : ""}.
        </p>
        {next && <p className="mt-1 text-sm font-medium">{next}.</p>}
        {member.birth_date == null && (
          <p className="mt-1 text-sm text-muted-foreground">
            This archive records no full date of birth for {member.display_name}, so the
            schedule can only say which doses are recorded — not which were due.
          </p>
        )}
        <p className="mt-1 text-xs text-ink-3">
          A widely-used routine schedule, not your local programme — timing varies by country, and some health
          conditions need more doses.
        </p>
      </Card>
      {shown.length > 0 && (
        <div className="mt-3">
          <Table>
            <THead>
              <TR>
                <TH>Vaccine</TH>
                <TH>Dose</TH>
                <TH align="right">Usual age</TH>
                <TH>Due</TH>
                <TH>Status</TH>
                <TH>Given</TH>
              </TR>
            </THead>
            <TBody>
              {shown.map((dose) => (
                <TR key={`${dose.vaccine.code}-${dose.dose.dose}`}>
                  <TD>{dose.vaccine.name}</TD>
                  <TD className="tabular-nums">{dose.dose.dose}</TD>
                  <TD align="right">{dose.dose.label}</TD>
                  <TD>{formatDate(doseDueOn(dose, member.birth_date)) || "—"}</TD>
                  <TD>
                    <StatusPill className={STATUS_TONE[dose.status]}>
                      {doseStatusLabel(dose)}
                    </StatusPill>
                  </TD>
                  <TD>{dose.givenOn ? formatDate(dose.givenOn) : "—"}</TD>
                </TR>
              ))}
            </TBody>
          </Table>
        </div>
      )}
    </section>
  );
}
