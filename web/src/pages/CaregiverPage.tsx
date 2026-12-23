import { useQuery } from "@tanstack/react-query";
import { AlertTriangle, CalendarClock, FlaskConical, HeartHandshake, Pill, UserPlus } from "lucide-react";
import { Link } from "react-router-dom";
import { GeneratedAvatar } from "@/components/GeneratedAvatar";
import { PageHeader } from "@/components/PageHeader";
import { StatCard } from "@/components/StatCard";
import { buttonVariants } from "@/components/ui/button";
import { LoadError, LoadingScreen } from "@/components/ui/feedback";
import { SectionCard, StatusPill } from "@/components/ui/section";
import { api } from "@/lib/api";
import { calendarPath } from "@/lib/calendarRoutes";
import {
  CAREGIVER_STATUS_LABEL,
  type CaregiverStatus,
  caregiverAdherenceValue,
  caregiverCanAddPerson,
  caregiverCoverageLine,
  caregiverIsSolo,
  caregiverLastRecorded,
  caregiverPercentCaption,
  caregiverSoloNote,
  caregiverStatus,
  caregiverUntrackedNote,
  caregiverUntrackedTitle,
  caregiverWindowLabel,
} from "@/lib/caregiver";
import { useOffline } from "@/lib/offlineState";
import { useUnitRole } from "@/lib/roles";
import type { CaregiverMemberRow } from "@/lib/types";
import { formatDate } from "@/lib/utils";
import { useAuth } from "@/providers/AuthProvider";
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
  const solo = caregiverIsSolo(rows);
  // Two groups, each in the server's order. Someone on their own still gets their row: the
  // missed-dose notification opens this page.
  const tracked = rows.filter((m) => caregiverStatus(m) !== "untracked");
  const untracked = rows.filter((m) => caregiverStatus(m) === "untracked");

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
      ) : (
        <div className="space-y-4">
          {solo && <CaregiverSolo familyId={activeUnit.id} selfId={rows[0]?.member_id} />}
          {tracked.map((m) => (
            <CaregiverRow key={m.member_id} m={m} windowDays={overview.data!.adherence_window_days} />
          ))}
          {!solo && untracked.length > 0 && <CaregiverUntracked rows={untracked} />}
        </div>
      )}
    </div>
  );
}

/** Nobody else to look after yet: what the page is for, and the way to add someone. */
function CaregiverSolo({ familyId, selfId }: { familyId: string; selfId?: string }) {
  const { user } = useAuth();
  const { canEdit } = useUnitRole();
  const offline = useOffline();
  const usage = useQuery({ queryKey: ["usage", familyId], queryFn: () => api.unitUsage(familyId) });
  // Add only from a usage read that answered: a failed one says nothing about room.
  const canAdd =
    !usage.isError && caregiverCanAddPerson(usage.data, canEdit) && !user?.is_demo && !offline;
  return (
    <SectionCard>
      <div className="flex flex-wrap items-center gap-3 py-4">
        <HeartHandshake className="size-5 text-muted-foreground" />
        <p className="min-w-0 flex-1 text-sm text-muted-foreground">{caregiverSoloNote}</p>
        {selfId && (
          <Link to={`/people/${selfId}`} className={buttonVariants({ variant: "outline" })}>
            View my health
          </Link>
        )}
        {canAdd && (
          <Link to="/people?do=add-person" className={buttonVariants()}>
            <UserPlus /> Add a person
          </Link>
        )}
      </div>
    </SectionCard>
  );
}

function lastRecorded(m: CaregiverMemberRow): string | null {
  return caregiverLastRecorded(
    m.last_lab_on ? formatDate(m.last_lab_on) : null,
    m.last_appointment_on ? formatDate(m.last_appointment_on) : null,
  );
}

/** People with nothing to check yet: names only, never a grid of zeros that reads as "all fine". */
function CaregiverUntracked({ rows }: { rows: CaregiverMemberRow[] }) {
  return (
    <SectionCard label={caregiverUntrackedTitle}>
      <p className="text-sm text-muted-foreground">{caregiverUntrackedNote}</p>
      <ul className="mt-3 space-y-2">
        {rows.map((m) => {
          const last = lastRecorded(m);
          return (
            <li key={m.member_id} className="flex flex-wrap items-center gap-x-3 gap-y-1">
              <GeneratedAvatar name={m.member_name} className="size-7 shrink-0" decorative />
              <PersonLink m={m} />
              {last && <span className="text-xs text-muted-foreground">{last}</span>}
            </li>
          );
        })}
      </ul>
    </SectionCard>
  );
}

function PersonLink({ m }: { m: CaregiverMemberRow }) {
  return (
    <Link to={`/people/${m.member_id}`} className="text-[15px] font-semibold hover:text-primary hover:underline">
      {m.member_name}
      {m.is_self && <span className="ml-1.5 text-xs text-muted-foreground">(you)</span>}
    </Link>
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

export function CaregiverRow({
  m,
  windowDays,
  interactive = true,
}: {
  m: CaregiverMemberRow;
  /** The overview's own window, for a person whose figure doesn't name a wider one. */
  windowDays: number;
  interactive?: boolean;
}) {
  const status = caregiverStatus(m);
  const last = lastRecorded(m);
  // No results in the window is "—", not 0: zero abnormal out of nothing checked says nothing.
  const labValue =
    m.labs_recent === 0 && m.abnormal_labs_recent === 0 ? "—"
    : m.critical_labs_recent > 0 ? `${m.abnormal_labs_recent} (${m.critical_labs_recent} critical)`
    : m.abnormal_labs_recent > 0 ? m.abnormal_labs_recent
    : 0;

  return (
    <SectionCard>
      <div className="flex items-center gap-3">
        <GeneratedAvatar name={m.member_name} className="size-10 shrink-0" decorative />
        <div className="min-w-0 flex-1">
          {interactive ? (
            <PersonLink m={m} />
          ) : (
            <span className="text-[15px] font-semibold">
              {m.member_name}
              {m.is_self && <span className="ml-1.5 text-xs text-muted-foreground">(you)</span>}
            </span>
          )}
          {last && <p className="text-xs text-muted-foreground">{last}</p>}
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
            m.labs_recent === 0 && m.abnormal_labs_recent === 0 ? "none in last 90 days"
            : `${m.labs_recent} ${m.labs_recent === 1 ? "result" : "results"} · last 90 days`
          }
          to={interactive ? `/people/${m.member_id}` : undefined}
        />
        <StatCard
          label="Adherence"
          value={caregiverAdherenceValue(m.supplement_adherence)}
          icon={<Pill />}
          tone={
            m.supplement_adherence == null ? "muted"
            : m.supplement_adherence >= 0.8 ? "sage"
            : m.supplement_adherence >= 0.5 ? "ochre"
            : "clay"
          }
          hint={
            m.supplements_tracked > 0
              ? (
                <>
                  {caregiverPercentCaption}
                  <br />
                  {caregiverWindowLabel(m.supplement_adherence_window_days ?? windowDays)}
                </>
              )
              : "no scheduled regimen"
          }
          to={interactive ? `/medications/${m.member_id}` : undefined}
        />
      </div>
      <p className="mt-3 text-sm text-muted-foreground">{caregiverCoverageLine(m)}</p>
    </SectionCard>
  );
}
