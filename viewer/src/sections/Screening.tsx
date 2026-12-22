import { useFormatPreferences } from "@/lib/formatPreferences";
/**
 * Screening — which routine checks applied, and where each stood at the export.
 *
 * This page was ALWAYS client-side: there is no server-side screening plan (see the privacy
 * note at the top of `@/lib/screening` — which screening an event is lives in its encrypted
 * title, so the host never learns which checks apply to whom). That makes it one of the few
 * pages an archive can reproduce exactly: `screeningPlan` takes the person, their decrypted
 * events, their first-degree hereditary risk and a date, all of which the archive carries.
 *
 * The hereditary tightening is derived here rather than fetched: the app asks a server
 * endpoint for it, but the ingredients — who is a first-degree relative (`~/data/tree`, the
 * relatedness walk ported for the family tree) and which of their records are marked
 * hereditary — are both in the archive, so the note is computed rather than dropped.
 *
 * "Today" is the export date, so "overdue" means overdue then, not overdue now. Someone who has
 * died has no plan: only the checks they had are listed.
 */
import { EmptyState } from "@/components/ui/feedback";
import { hasDiedLine } from "@/lib/age";
import { GENERAL_SCREENINGS, NO_PAST_SCREENINGS, SCREENINGS, screeningPlan, type ScreeningState } from "@/lib/screening";
import type { CalendarEvent, HereditaryRiskItem, Relationship } from "@/lib/types";
import { formatDate } from "@/lib/utils";
import { Card } from "@dossiermd/shared/ui/card";
import { StatusPill } from "@dossiermd/shared/ui/section";
import { ShieldCheck } from "lucide-react";
import { useMemo } from "react";
import { PageHeader } from "~/components/PageHeader";
import { combinedStatus, SectionEmpty } from "~/components/SectionEmpty";
import type { DatasetRows, MemberRow } from "~/data/datasets";
import { useBoot, useDataset } from "~/data/hooks";
import { useMemberScope } from "~/data/scope";
import { buildTreeResponse } from "~/data/tree";

const STATE_LABEL: Record<ScreeningState, string> = {
  overdue: "Overdue",
  due: "Due",
  scheduled: "Booked",
  no_record: "Nothing recorded",
  done: "Up to date",
  past: "Done",
  not_applicable: "Not applicable",
};

const STATE_TONE: Record<ScreeningState, string> = {
  overdue: "bg-clay-tint text-clay",
  due: "bg-ochre-tint text-ochre",
  scheduled: "bg-steel-tint text-steel",
  // Nothing recorded carries no urgency — never clay or ochre.
  no_record: "bg-muted text-muted-foreground",
  done: "bg-sage-tint text-sage",
  past: "bg-muted text-muted-foreground",
  not_applicable: "bg-muted text-muted-foreground",
};

export function Screening() {
  useFormatPreferences();
  const boot = useBoot();
  const { member, members, status: membersStatus } = useMemberScope();
  // Deliberately NOT member-scoped: a screening plan is about ONE person, and the hereditary
  // tightening needs their RELATIVES' records — so the page reads the whole family and
  // narrows itself.
  const { rows: events, status: eventsStatus } = useDataset("events");
  const { rows: records, status: recordsStatus } = useDataset("records");
  const { rows: relationships, status: relationshipsStatus } = useDataset("relationships");
  // Every shard has to be read before the plan says anything: with the events missing, a check
  // someone has had would read "Nothing recorded", or overdue.
  const statuses = [membersStatus, eventsStatus, recordsStatus, relationshipsStatus];
  const exportedOn = (boot?.manifest.created_at ?? "").slice(0, 10);
  const subject = member ?? members.find((m) => m.is_self) ?? members[0];

  const hereditary = useMemo(
    () => (subject ? firstDegreeRisk(subject, members, relationships, records) : []),
    [subject, members, relationships, records],
  );
  const plan = useMemo(
    () =>
      subject && exportedOn
        ? screeningPlan(
            subject,
            (events as CalendarEvent[]).filter((e) => e.member_id === subject.id),
            hereditary,
            exportedOn,
            // Past checks come from the whole catalogue, the ones tied to a condition included.
            subject.is_deceased ? SCREENINGS : GENERAL_SCREENINGS,
          )
        : [],
    [subject, events, hereditary, exportedOn],
  );
  // Everything that applies, plus anything with a history — a check someone has had stays on
  // their record even once they age out of the programme.
  const shown = plan.filter((row) => row.state !== "not_applicable");
  // No birth at all means no age to plan by — say so rather than imply nothing applied yet.
  const birthUnknown = subject?.birth_date == null && subject?.birth_year == null;
  const died = subject?.is_deceased ? hasDiedLine(subject.display_name) : null;

  return (
    <div className="mx-auto max-w-3xl">
      <PageHeader
        title="Screening"
        subtitle={
          died ??
          (subject
            ? `Routine checks for ${subject.display_name}, as they stood when this archive was exported.`
            : "Routine checks, as they stood when this archive was exported.")
        }
      />
      {!subject || combinedStatus(...statuses) !== "settled" ? (
        <SectionEmpty
          status={statuses}
          icon={<ShieldCheck />}
          loading="Working out the plan…"
          title="This archive lists no people"
        />
      ) : shown.length === 0 ? (
        <EmptyState
          icon={<ShieldCheck />}
          title={
            died
              ? NO_PAST_SCREENINGS
              : birthUnknown ? "Age unknown" : "No routine screening applies yet"
          }
          description={
            died
              ? "Screenings and tests recorded in the app appear here."
              : birthUnknown
              ? `This archive records no date of birth or birth year for ${subject.display_name}, so it can't tell which checks applied.`
              : "Checks become relevant with age, and appear here once they do — or once one is booked."
          }
        />
      ) : (
        <div className="space-y-3">
          {shown.map((row) => (
            <Card key={row.def.key} className="p-4">
              <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
                <span className="font-semibold">{row.def.label}</span>
                <StatusPill className={STATE_TONE[row.state]}>
                  {STATE_LABEL[row.state]}
                </StatusPill>
              </div>
              <p className="mt-1 text-sm text-muted-foreground">{row.def.description}</p>
              <p className="mt-1 text-xs text-ink-3">
                {[
                  row.lastDone ? `Last done ${formatDate(row.lastDone)}` : "No record of one yet",
                  row.nextDue ? `next due ${formatDate(row.nextDue)}` : null,
                  row.scheduledFor ? `booked for ${formatDate(row.scheduledFor)}` : null,
                  died ? null : row.def.intervalYears > 0 ? `every ${row.def.intervalYears} years` : "one-off",
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </p>
              {row.hereditaryNote && (
                <p className="mt-2 text-sm text-muted-foreground">{row.hereditaryNote}</p>
              )}
            </Card>
          ))}
          {!died && (
            <p className="text-xs text-ink-3">
              A typical programme shape, not your local one — timing varies by country, and this
              is a prompt to ask rather than an instruction.
            </p>
          )}
        </div>
      )}
    </div>
  );
}

// --- helpers -------------------------------------------------------------------------

/**
 * The subject's FIRST-DEGREE hereditary risk, from the archive's own edges.
 *
 * `screeningPlan` only ever reads `degree === 1` and the risk's `title`, so this fills exactly
 * that: parents, children and siblings (degree 1 in the ported relatedness walk), and each of
 * their records marked hereditary. Tier-2 records are excluded — a record kept out of every
 * report and agent must not steer a suggestion either.
 */
function firstDegreeRisk(
  subject: MemberRow,
  members: MemberRow[],
  relationships: DatasetRows["relationships"][],
  records: DatasetRows["records"][],
): HereditaryRiskItem[] {
  const tree = buildTreeResponse(members, relationships as Relationship[], subject.id);
  const firstDegree = new Map(
    tree.nodes.filter((node) => node.degree === 1).map((node) => [node.id, node]),
  );
  return records
    .filter((r) => r.is_hereditary && !r.exclude_from_processing && firstDegree.has(r.member_id))
    .map((r) => {
      const node = firstDegree.get(r.member_id);
      return {
        title: r.title,
        relative_id: r.member_id,
        relative_name: node?.display_name ?? null,
        relation: node?.relation ?? null,
        degree: 1,
        inheritance_pattern: r.inheritance_pattern ?? null,
        occurred_on: r.occurred_on ?? null,
      };
    });
}
