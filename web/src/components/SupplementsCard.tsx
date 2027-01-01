import { useQuery } from "@tanstack/react-query";
import { ExternalLink, Pill } from "lucide-react";
import { PollReadError } from "@/components/PollReadError";
import { Badge } from "@/components/ui/badge";
import { UnderstandRecordButton } from "@/components/record-explanations/UnderstandRecordButton";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { api } from "@/lib/api";
import { regimenNextDueLabel, isDueToday, scheduleOf } from "@/lib/doseSchedule";
import { readState, sectionReadError } from "@/lib/readState";
import {
  answeredToday,
  ADHERENCE_BUILDING,
  regimenHistoryMessage,
  safeHttpUrl,
  regimenClassLabel,
  supplementSummary,
} from "@/lib/supplements";
import type { Member, Supplement } from "@/lib/types";
import { cn, today } from "@/lib/utils";

/** A scheduled item on a non-dose day (weekdays, every few days, a cycle's off week): nothing
 *  is expected today. As-needed items (no target) are never "not due". */
const notDueToday = (s: Supplement, todayIso: string) =>
  s.target_per_day != null && !isDueToday(s, todayIso);

/** Read-only summary of a person's active supplement (or medication) stack — mirrors the
 *  Records / Measurements / Lab-results cards. Logging/editing lives on the dedicated page.
 *  `kind` switches it between Supplements and Medications (one component, two uses). */
export function SupplementsCard({
  familyId,
  member,
  kind = "supplement",
}: {
  familyId: string;
  member: Member;
  kind?: "supplement" | "medication";
}) {
  const supplements = useQuery({
    queryKey: ["supplements", familyId, member.id, kind],
    queryFn: () => api.listSupplements(familyId, { member_id: member.id, kind }),
    enabled: !!familyId && !!member.id,
  });
  const noun = kind === "medication" ? "Medications" : "Supplements";
  const pageName = kind === "medication" ? "Medications" : "Supplements";

  // A finished course leaves the active stack even though its row is still "active".
  // "No active medications." is a clinical claim, so it is made only from a read that landed:
  // `?? []` typeset a failed or still-pending read as an empty stack.
  const read = readState(supplements, (rows) =>
    rows.filter((s) => s.active && !s.course_complete),
  );
  const stack = read.state === "known" ? read.value : [];
  const subject = `this person's ${noun.toLowerCase()}`;

  // Overall "how often do they take their supplements": average the per-supplement 30-day
  // adherence across the trackable (non as-needed) stack + today's "taken" progress — a
  // single glanceable answer alongside the per-supplement detail.
  const trackable = stack.filter((s) => s.frequency !== "as_needed" && s.adherence_30d != null);
  const overall =
    trackable.length > 0
      ? Math.round((trackable.reduce((t, s) => t + (s.adherence_30d ?? 0), 0) / trackable.length) * 100)
      : null;
  const takenToday = stack.filter((s) => s.taken_today).length;

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <Pill className="size-4 text-muted-foreground" /> {noun}
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-2">
        {read.state === "pending" ? (
          <p className="py-4 text-center text-sm text-muted-foreground">Checking {subject}…</p>
        ) : read.state === "unavailable" ? (
          <PollReadError
            message={sectionReadError(subject)}
            onRetry={() => void supplements.refetch()}
            checking={false}
          />
        ) : stack.length === 0 ? (
          <p className="py-4 text-center text-sm text-muted-foreground">
            No active {noun.toLowerCase()}. Add them on the {pageName} page.
          </p>
        ) : (
          <>
            <div className="flex items-center justify-between gap-3 rounded-md bg-muted/50 px-3 py-2 text-sm">
              <span className="text-muted-foreground">Taken today</span>
              <span className="font-semibold tabular-nums">
                {takenToday} / {stack.length}
                {overall != null && (
                  <span
                    className={cn(
                      "ml-2 text-xs font-normal",
                      overall >= 80 ? "text-success" : overall >= 50 ? "text-ochre" : "text-destructive",
                    )}
                  >
                    {overall}% over 30 days
                  </span>
                )}
              </span>
            </div>
            {stack.map((s) => (
              <SupplementSummaryRow key={s.id} familyId={familyId} supplement={s} />
            ))}
          </>
        )}
      </CardContent>
    </Card>
  );
}

function SupplementSummaryRow({
  familyId,
  supplement,
}: {
  familyId: string;
  supplement: Supplement;
}) {
  const todayIso = today();
  const nextDueText = regimenNextDueLabel(supplement, answeredToday(supplement), new Date());
  const schedule = scheduleOf(supplement, todayIso);
  const sourceUrl = safeHttpUrl(supplement.source_url);
  const courseLabel = supplement.is_course
    ? supplement.course_complete
      ? "Course complete"
      : supplement.days_remaining === 0
        ? "Course · ends today"
        : supplement.days_remaining != null
          ? `Course · ${supplement.days_remaining}d left`
          : "Course"
    : "";
  // The page row's own line, then what only this card says.
  const meta = [
    supplementSummary(supplement, todayIso),
    courseLabel,
    notDueToday(supplement, todayIso) ? "Not due today" : "",
  ]
    .filter(Boolean)
    .join(" · ");

  const adherence =
    supplement.frequency === "as_needed" || supplement.adherence_30d == null
      ? null
      : Math.round(supplement.adherence_30d * 100);

  return (
    <div className="flex flex-col sm:flex-row items-start justify-between gap-3 rounded-md border bg-card p-3">
      <div className="min-w-0 flex-1 [overflow-wrap:anywhere]">
        <div className="flex flex-wrap items-center gap-1.5">
          <p className="text-sm font-medium">{supplement.name}</p>
          {supplement.brand && (
            <span className="text-xs text-muted-foreground">{supplement.brand}</span>
          )}
          {supplement.supplement_class && supplement.supplement_class !== "other" && (
            <Badge variant="outline" className="font-normal text-[11px]">
              {regimenClassLabel(supplement.kind, supplement.supplement_class)}
            </Badge>
          )}
        </div>
        {meta && <p className="text-xs text-muted-foreground">{meta}</p>}
        {nextDueText && <p className="text-xs text-muted-foreground">{nextDueText}</p>}
        {sourceUrl && (
          <a
            href={sourceUrl}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex max-w-full items-center gap-1 text-xs text-primary hover:underline"
          >
            <ExternalLink className="size-3 shrink-0" aria-hidden />
            <span className="truncate">Source</span>
          </a>
        )}
      </div>
      <div className="flex shrink-0 flex-col items-end gap-2">
        <UnderstandRecordButton
          familyId={familyId}
          source={{ kind: "supplement", id: supplement.id }}
          excluded={supplement.exclude_from_processing}
        />
        {adherence != null ? (
          <div className="w-24 shrink-0">
            <div className="mb-1 flex items-baseline justify-between gap-2">
              <span className="text-[11px] font-medium text-muted-foreground">30d</span>
              <span
                className={cn(
                  "text-xs font-semibold tabular-nums",
                  adherence >= 80
                    ? "text-primary"
                    : adherence >= 50
                      ? "text-ochre"
                      : "text-clay",
                )}
              >
                {adherence}%
              </span>
            </div>
            <div className="h-1.5 w-full overflow-hidden rounded-full bg-muted">
              <div
                className={cn(
                  "h-full rounded-full transition-[width]",
                  adherence >= 80
                    ? "bg-primary"
                    : adherence >= 50
                      ? "bg-ochre"
                      : "bg-clay",
                )}
                style={{ width: `${adherence}%` }}
              />
            </div>
          </div>
        ) : (
          // Two different statements, never collapsed: only an as-needed SCHEDULE is "As
          // needed"; one WITH a schedule that the server declined to score says why, in
          // full — the person card has no list explanation region to point at.
          schedule.pattern === "as_needed" ? (
            <Badge variant="outline" className="shrink-0 font-normal">As needed</Badge>
          ) : (
            <p className="min-w-0 max-w-[16rem] text-right text-xs text-muted-foreground [overflow-wrap:anywhere]">
              {regimenHistoryMessage(supplement, todayIso) ?? ADHERENCE_BUILDING}
            </p>
          )
        )}
      </div>
    </div>
  );
}
