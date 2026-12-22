import { useFormatPreferences } from "@/lib/formatPreferences";
import { useOriginalTarget } from "~/data/useOriginalTarget";
import { SavedExplanationLinks } from "./RecordExplanations";
/**
 * Medical history — everything clinical, twice: grouped the way a visit summary reads, and
 * merged into one dated timeline.
 *
 * The grouping is `groupClinicalRecords` (`@/lib/report`) — the SAME split the physician
 * report and the person page use, so a record never lands in one bucket here and another
 * there. The timeline merges the five datasets that date a life clinically: records,
 * calendar events, immunisations, pregnancies and episodes.
 *
 * Tier-2 records (`exclude_from_processing`) are SHOWN here and marked. This archive is the
 * user's own copy of their own record — the "keep private" flag governs egress (reports,
 * shares, the assistant), not whether someone may read their own history. Every path that
 * leaves the device still filters them: `~/data/report` does, and this page has no export.
 */
import { episodeDay, episodeDuration, episodeKindLabel } from "@/lib/episodes";
import { onsetAgeLabel, onsetPrecisionOf } from "@/lib/recordOnset";
import { groupClinicalRecords } from "@/lib/report";
import { eventTypeLabel } from "@/lib/schedule";
import { vaccineName } from "@/lib/immunizations";
import type { EventType } from "@/lib/types";
import { formatDate, titleCase } from "@/lib/utils";
import { Badge } from "@dossiermd/shared/ui/badge";
import { Card } from "@dossiermd/shared/ui/card";
import type { Tone } from "@dossiermd/shared/ui/section";
import { History as HistoryIcon } from "lucide-react";
import { sectionReadError } from "@/lib/readState";
import { useEffect, useMemo, useRef } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { PageHeader } from "~/components/PageHeader";
import { SectionEmpty } from "~/components/SectionEmpty";
import { LoadRetry, RecordDocumentList } from "~/components/RecordLinks";
import { Timeline, type TimelineItem } from "~/components/Timeline";
import type { DatasetRows } from "~/data/datasets";
import { recordDates } from "~/data/display";
import { useMemberRows } from "~/data/hooks";
import { useMemberScope } from "~/data/scope";

type RecordRow = DatasetRows["records"];

/** Record type → the rail's word and tone. Anything unlisted keeps its own type name. */
const RECORD_TONE: Record<string, Tone> = {
  condition: "clay",
  allergy: "ochre",
  intolerance: "ochre",
  medication: "plum",
  immunization: "sage",
  procedure: "steel",
  visit: "teal",
  note: "muted",
};

export function History() {
  const formatContext = useFormatPreferences();
  const scope = useMemberScope();
  const { members } = scope;
  // A link from a document or study addresses ONE person's record
  // (`?member=&record=`). It opens that person's history locally — the shell's picker is not
  // changed — and only when the record really is theirs in this archive; anything else says
  // the record is unavailable rather than showing someone else's.
  const [params] = useSearchParams();
  const addressedMember = params.get("member");
  const addressedRecord = params.get("record");
  const allRecords = useMemberRows("records", null);
  const addressing = addressedMember != null && addressedRecord != null;
  const addressedOk =
    addressing &&
    members.some((m) => m.id === addressedMember) &&
    allRecords.rows.some((r) => r.id === addressedRecord && r.member_id === addressedMember);
  // "Unavailable" is a verdict, so only from a landed read; a failed one says it failed.
  const unavailable = addressing && !addressedOk && allRecords.status === "ready" && scope.status === "ready";
  const addressFailed = addressing && (allRecords.status === "error" || scope.status === "error");
  // A person picked AFTER the address opened is a new instruction: drop the address and show
  // whoever was picked (the default applied at start is not a pick).
  const navigate = useNavigate();
  const choicesAtOpen = useRef(scope.choices);
  useEffect(() => {
    if (scope.choices === choicesAtOpen.current) return;
    choicesAtOpen.current = scope.choices;
    if (addressing) navigate("/history", { replace: true });
  }, [scope.choices, addressing, navigate]);
  const memberId = addressedOk ? addressedMember : scope.memberId;
  const member = addressedOk ? (members.find((m) => m.id === addressedMember) ?? null) : scope.member;
  const { rows: records, status } = useMemberRows("records", memberId);
  const { rows: events, status: eventsStatus } = useMemberRows("events", memberId);
  const { rows: immunizations, status: immunizationsStatus } = useMemberRows("immunizations", memberId);
  const { rows: pregnancies, status: pregnanciesStatus } = useMemberRows("pregnancies", memberId);
  const { rows: episodes, status: episodesStatus } = useMemberRows("episodes", memberId);

  const groups = useMemo(() => groupClinicalRecords(records), [records]);
  const timeline = useMemo(
    () => buildTimeline(records, events, immunizations, pregnancies, episodes),
    [records, events, immunizations, pregnancies, episodes, formatContext],
  );
  useOriginalTarget("record", status === "ready" && (!addressing || addressedOk));
  const showMember = memberId == null && members.length > 1;
  const name = (id: string) => members.find((m) => m.id === id)?.display_name ?? "Someone";

  return (
    <div className="mx-auto max-w-3xl">
      <PageHeader
        title="Medical history"
        subtitle={
          member
            ? `Everything clinical recorded for ${member.display_name}, grouped and dated.`
            : "Everything clinical in this archive, grouped and dated."
        }
      />
      {unavailable && (
        <p role="alert" className="mb-6 rounded-lg border border-dashed border-border bg-muted/40 px-4 py-3 text-sm text-muted-foreground">
          That record isn't available in this archive for that person.
        </p>
      )}
      {addressFailed && (
        <div className="mb-6">
          <LoadRetry message={sectionReadError("this record")} keys={["records", "members"]} />
        </div>
      )}
      {records.length === 0 && timeline.length === 0 ? (
        <SectionEmpty
          status={[status, eventsStatus, immunizationsStatus, pregnanciesStatus, episodesStatus]}
          icon={<HistoryIcon />}
          loading="Loading records…"
          title="No medical history in this archive"
          description="Conditions, medications, visits and episodes recorded in the app appear here as a summary and a timeline."
        />
      ) : (
        <div className="space-y-8">
          <section aria-labelledby="history-summary">
            <h2
              id="history-summary"
              className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
            >
              Summary
            </h2>
            <div className="mt-3 space-y-4">
              <Group title="Allergies & intolerances" records={groups.allergies} who={showMember ? name : null} />
              <Group title="Current conditions" records={groups.activeConditions} who={showMember ? name : null} />
              <Group title="Resolved conditions" records={groups.pastConditions} who={showMember ? name : null} />
              <Group title="Medications" records={groups.medications} who={showMember ? name : null} />
              <Group title="Immunisations" records={groups.immunisations} who={showMember ? name : null} />
              <Group title="Other" records={groups.other} who={showMember ? name : null} />
            </div>
          </section>

          {timeline.length > 0 && (
            <section aria-labelledby="history-timeline">
              <h2
                id="history-timeline"
                className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
              >
                Timeline
              </h2>
              <div className="mt-3">
                <Timeline items={timeline} />
              </div>
            </section>
          )}
        </div>
      )}
    </div>
  );
}

function Group({
  title,
  records,
  who,
}: {
  title: string;
  records: RecordRow[];
  who: ((id: string) => string) | null;
}) {
  if (records.length === 0) return null;
  const id = `history-${title.toLowerCase().replace(/\W+/g, "-")}`;
  return (
    <div>
      <h3 id={id} className="text-xs font-semibold uppercase tracking-[0.1em] text-muted-foreground">
        {title}
      </h3>
      <div className="mt-2 space-y-2">
        {[...records]
          .sort((a, b) => (b.occurred_on ?? "").localeCompare(a.occurred_on ?? ""))
          .map((record) => (
            <Card key={record.id} id={`record-${record.id}`} tabIndex={-1} className="p-3">
              <SavedExplanationLinks source={{ kind: "record", id: record.id }} />
              <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
                <span className="font-medium">{record.title}</span>
                {record.is_hereditary && (
                  <Badge variant="secondary" className="shrink-0">
                    hereditary
                  </Badge>
                )}
                {record.exclude_from_processing && (
                  <Badge variant="outline" className="shrink-0">
                    kept private
                  </Badge>
                )}
                {who && (
                  <span className="text-xs text-muted-foreground">{who(record.member_id)}</span>
                )}
                <span className="text-xs text-muted-foreground">{recordDates(record)}</span>
                {/* A hereditary record says its age at onset, unknown included; any
                    other record only when one is on file. Never derived from a date. */}
                {(record.is_hereditary || onsetPrecisionOf(record) !== "unknown") && (
                  <span className="text-xs text-muted-foreground">{onsetAgeLabel(record)}</span>
                )}
              </div>
              {record.body && <p className="mt-1 text-sm text-muted-foreground">{record.body}</p>}
              {record.code_display && (
                <p className="mt-1 text-xs text-ink-3">
                  {record.code_display}
                  {record.code ? ` · ${record.code}` : ""}
                </p>
              )}
              <RecordDocumentList record={record} />
            </Card>
          ))}
      </div>
    </div>
  );
}

/** The five dated clinical datasets, merged. Anything undated is left out — a timeline
 *  entry with no date has nowhere to go. */
function buildTimeline(
  records: RecordRow[],
  events: DatasetRows["events"][],
  immunizations: DatasetRows["immunizations"][],
  pregnancies: DatasetRows["pregnancies"][],
  episodes: DatasetRows["episodes"][],
): TimelineItem[] {
  const items: TimelineItem[] = [];
  for (const r of records) {
    if (!r.occurred_on) continue;
    items.push({
      id: `record:${r.id}`,
      date: r.occurred_on,
      kind: titleCase(r.record_type),
      tone: RECORD_TONE[r.record_type] ?? "steel",
      title: r.title,
      subtitle: r.ended_on ? `until ${formatDate(r.ended_on)}` : null,
      body: r.body ?? null,
    });
  }
  for (const e of events) {
    items.push({
      id: `event:${e.id}`,
      date: e.completed_on ?? e.scheduled_for,
      kind: eventTypeLabel(e.event_type as EventType),
      tone: "teal",
      title: e.title,
      subtitle: [e.location, e.status].filter(Boolean).join(" · ") || null,
    });
  }
  for (const i of immunizations) {
    if (!i.given_on) continue;
    items.push({
      id: `immunisation:${i.id}`,
      date: i.given_on,
      kind: "Immunisation",
      tone: "sage",
      title: vaccineName(i.vaccine_code),
      subtitle: [i.dose_number ? `dose ${i.dose_number}` : null, i.provider]
        .filter(Boolean)
        .join(" · ") || null,
    });
  }
  for (const p of pregnancies) {
    if (!p.started_on) continue;
    items.push({
      id: `pregnancy:${p.id}`,
      date: p.started_on,
      kind: "Pregnancy",
      tone: "plum",
      title: p.due_date ? `Pregnancy, due ${formatDate(p.due_date)}` : "Pregnancy",
      subtitle: p.ended_on ? `ended ${formatDate(p.ended_on)}` : "active at export",
      href: "/pregnancy",
    });
  }
  for (const ep of episodes) {
    items.push({
      id: `episode:${ep.id}`,
      // The LOCAL day it started (`episodeDay`), not the ISO prefix: an episode that began
      // at 23:30 would otherwise be filed under the next day.
      date: episodeDay(ep),
      kind: "Episode",
      tone: "sage",
      title: episodeKindLabel(ep.kind),
      subtitle: episodeDuration(ep),
    });
  }
  return items;
}
