import { useQuery } from "@tanstack/react-query";
import { AlertTriangle, CalendarClock, FlaskConical, HeartHandshake, Pill } from "lucide-react";
import { Link } from "react-router-dom";
import { GeneratedAvatar } from "@/components/GeneratedAvatar";
import { PageHeader } from "@/components/PageHeader";
import { StatCard } from "@/components/StatCard";
import { LoadError, LoadingScreen } from "@/components/ui/feedback";
import { SectionCard, StatusPill } from "@/components/ui/section";
import { api } from "@/lib/api";
import { calendarPath } from "@/lib/calendarRoutes";
import { CAREGIVER_STATUS_LABEL, type CaregiverStatus, caregiverStatus } from "@/lib/caregiver";
import type { CaregiverMemberRow } from "@/lib/types";
import { useUnit } from "@/providers/UnitProvider";

/** How well is each person keeping up? Reads the server-side caregiver aggregation (overdue
 *  appointments, upcoming appointments, recent abnormal/critical labs, supplement adherence)
 *  and surfaces the people who need attention first. Pure read — no actions here; the tiles
 *  deep-link into the relevant page for the person. */
export function CaregiverPage() {
  const { activeUnit } = useUnit();
  const familyId = activeUnit?.id;
  const overview = useQuery({
    queryKey: ["caregiver-overview", familyId],
    queryFn: () => api.caregiverOverview(familyId!),
    enabled: !!familyId,
  });

  if (!activeUnit) return <LoadingScreen />;
  const rows = overview.data?.members ?? [];

  return (
    <div>
      <PageHeader
        eyebrow="Care"
        title="Caregiver overview"
        description="Appointments, recent lab results and regimen adherence for everyone you look after — who's overdue for a visit, whose lab results came back outside range, and who's falling behind on their regimen."
      />
      {overview.isLoading ? (
        <LoadingScreen label="Gathering everyone's pulse…" />
      ) : overview.isError ? (
        // Before the empty branch: a failed read is not "no people to summarise".
        <LoadError
          icon={<HeartHandshake />}
          title="Couldn't load the caregiver overview"
          description="We couldn't fetch this summary just now."
          onRetry={() => void overview.refetch()}
          retrying={overview.isFetching}
        />
      ) : rows.length === 0 ? (
        <SectionCard>
          <div className="flex items-center gap-3 py-4 text-sm text-muted-foreground">
            <HeartHandshake className="size-5 text-muted-foreground" />
            No people to summarise yet. Add someone on the People page to see their care pulse.
          </div>
        </SectionCard>
      ) : (
        <div className="space-y-4">
          {rows.map((m) => (
            <CaregiverRow key={m.member_id} m={m} />
          ))}
        </div>
      )}
    </div>
  );
}

// "review" shares the ochre of the abnormal-labs tile it summarises; "untracked" stays neutral.
const STATUS_PILL_CLASS: Record<CaregiverStatus, string> = {
  attention: "bg-clay-tint text-clay",
  review: "bg-ochre-tint text-ochre",
  coverage: "bg-ochre-tint text-ochre",
  clear: "bg-sage-tint text-sage",
  untracked: "bg-muted text-muted-foreground",
};

export function CaregiverRow({ m, interactive = true }: { m: CaregiverMemberRow; interactive?: boolean }) {
  const adherence =
    m.supplement_adherence == null ? "—" : `${Math.round(m.supplement_adherence * 100)}%`;
  const status = caregiverStatus(m);
  // No results in the window is "—", not 0: zero abnormal out of nothing checked says nothing.
  const labValue =
    m.labs_recent === 0 ? "—"
    : m.critical_labs_recent > 0 ? `${m.abnormal_labs_recent} (${m.critical_labs_recent} critical)`
    : m.abnormal_labs_recent > 0 ? m.abnormal_labs_recent
    : 0;

  return (
    <SectionCard>
      <div className="flex items-center gap-3">
        <GeneratedAvatar name={m.member_name} className="size-10 shrink-0" decorative />
        <div className="min-w-0 flex-1">
          {interactive ? (
            <Link
              to={`/people/${m.member_id}`}
              className="text-[15px] font-semibold hover:text-primary hover:underline"
            >
              {m.member_name}
              {m.is_self && <span className="ml-1.5 text-xs text-muted-foreground">(you)</span>}
            </Link>
          ) : (
            <span className="text-[15px] font-semibold">
              {m.member_name}
              {m.is_self && <span className="ml-1.5 text-xs text-muted-foreground">(you)</span>}
            </span>
          )}
          {status === "untracked" && (
            <p className="text-xs text-muted-foreground">
              No appointments, recent lab results or regimen on record yet.
            </p>
          )}
        </div>
        <StatusPill className={STATUS_PILL_CLASS[status]}>{CAREGIVER_STATUS_LABEL[status]}</StatusPill>
      </div>
      <div className="mt-3 grid gap-3 [grid-template-columns:repeat(auto-fit,minmax(150px,1fr))]">
        <StatCard
          label="Overdue"
          value={m.overdue_reminders}
          icon={<CalendarClock />}
          tone={m.overdue_reminders > 0 ? "clay" : "muted"}
          hint="appointments"
          to={interactive ? calendarPath(m.member_id) : undefined}
        />
        <StatCard
          label="Upcoming"
          value={m.upcoming_events}
          icon={<CalendarClock />}
          tone="steel"
          hint="next 14 days"
          to={interactive ? calendarPath(m.member_id) : undefined}
        />
        <StatCard
          label="Abnormal labs"
          value={labValue}
          icon={m.critical_labs_recent > 0 ? <AlertTriangle /> : <FlaskConical />}
          tone={m.critical_labs_recent > 0 ? "clay" : m.abnormal_labs_recent > 0 ? "ochre" : "muted"}
          hint={
            m.labs_recent === 0 ? "none in last 90 days"
            : `${m.labs_recent} ${m.labs_recent === 1 ? "result" : "results"} · last 90 days`
          }
          to={interactive ? `/people/${m.member_id}` : undefined}
        />
        <StatCard
          label="Adherence"
          value={adherence}
          icon={<Pill />}
          tone={
            m.supplement_adherence == null ? "muted"
            : m.supplement_adherence >= 0.8 ? "sage"
            : m.supplement_adherence >= 0.5 ? "ochre"
            : "clay"
          }
          hint={
            m.supplements_tracked > 0
              ? `${m.supplements_behind}/${m.supplements_tracked} behind`
              : "no regimen"
          }
          to={interactive ? `/medications/${m.member_id}` : undefined}
        />
      </div>
    </SectionCard>
  );
}
