import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { PageHeader } from "@/components/PageHeader";
import { ScheduleScreeningDialog, ScreeningRow } from "@/components/ScreeningRow";
import { ScreeningStatusRow } from "@/components/ScreeningStatusRow";
import { MedicalDisclaimer } from "@/components/ui/disclaimer";
import { PollReadError } from "@/components/PollReadError";
import { LoadingScreen, PageSkeleton } from "@/components/ui/feedback";
import { DividedList, ListRow, SectionCard } from "@/components/ui/section";
import { hasDiedLine } from "@/lib/age";
import { api } from "@/lib/api";
import { useMemberRoute } from "@/lib/memberRoute";
import { readState } from "@/lib/readState";
import {
  GENERAL_SCREENINGS,
  NO_PAST_SCREENINGS,
  SCREENING_EVENTS_START,
  SCREENINGS,
  type ScreeningDef,
  screeningPlan,
} from "@/lib/screening";
import { today as todayIso } from "@/lib/utils";
import { useUnit } from "@/providers/UnitProvider";

/**
 * Screening & prevention planner — which routine screenings apply to this person
 * (by age/sex), what's been done, what's due, and one-tap scheduling. Matching is
 * entirely client-side over DECRYPTED events + hereditary risk (no Tier-0
 * screening kind, no server plan endpoint — the host never learns which
 * screenings apply). Coverage pattern shared with Immunisations/Travel.
 */
export function ScreeningPage() {
  const { activeUnit } = useUnit();
  const familyId = activeUnit?.id ?? "";
  const [scheduling, setScheduling] = useState<ScreeningDef | null>(null);

  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId),
    enabled: !!familyId,
  });
  const selfId = members.data?.find((m) => m.is_self)?.id ?? members.data?.[0]?.id ?? "";
  const { activeMember } = useMemberRoute({ basePath: "/screening", selfId });

  const events = useQuery({
    queryKey: ["events", familyId, activeMember, "screening"],
    queryFn: () => api.listEvents(familyId, { member_id: activeMember, start: SCREENING_EVENTS_START }),
    enabled: !!familyId && !!activeMember,
  });
  const hereditary = useFeatureQuery(["family_history"], {
    queryKey: ["hereditary-risk", familyId, activeMember],
    queryFn: ({ signal }) => api.hereditaryRisk(familyId, activeMember, signal),
    enabled: !!familyId && !!activeMember,
  });

  if (!activeUnit) return <LoadingScreen />;
  const person = members.data?.find((m) => m.id === activeMember);
  const eventsRead = readState(events);
  // Family history only tightens a plan, and someone who has died has none.
  const hereditaryRead = person?.is_deceased
    ? { state: "known" as const, value: [] }
    : readState(hereditary);
  if (
    members.isLoading ||
    (person && (eventsRead.state === "pending" || hereditaryRead.state === "pending"))
  ) {
    return (
      <div className="">
        <PageHeader title="Screening" />
        <PageSkeleton kind="list" rows={5} />
      </div>
    );
  }
  if (!person) {
    // A stale deep link (deleted person) or a family with no members — never an
    // infinite spinner (the Android twin shows "Add a person first." the same way).
    return (
      <div className="">
        <PageHeader title="Screening" />
        <p className="py-8 text-center text-sm text-muted-foreground">
          {members.data?.length
            ? "That person wasn't found — pick someone from the switcher above."
            : "Add a person first."}
        </p>
      </div>
    );
  }

  // A FAILED read is not an empty one, and neither may reach the plan (twin: Android
  // `ScreeningScreen`, states-05/states-07). `hereditary.data ?? []` fed a failed family-history
  // read in as "no family history", silently downgrading a first-degree history to the
  // ordinary-population interval — and then stating that interval as a recommendation. A screen
  // with no advice is recoverable; wrong advice is not.
  if (eventsRead.state !== "known" || hereditaryRead.state !== "known") {
    const failed = eventsRead.state !== "known" ? events : hereditary;
    return (
      <div className="">
        <PageHeader title="Screening" />
        <PollReadError
          message={
            eventsRead.state !== "known"
              ? person.is_deceased
                ? "Couldn't load this person's appointments, so past screenings can't be shown."
                : "Couldn't load this person's appointments, so what is due can't be worked out."
              : "Couldn't load this person's family history. The screening plan is withheld rather than shown, because without it the intervals would read as though there were no family history."
          }
          onRetry={() => void failed.refetch()}
          checking={failed.isFetching}
        />
      </div>
    );
  }

  const plan = screeningPlan(
    person,
    eventsRead.value,
    hereditaryRead.value,
    todayIso(),
    // Past checks come from the whole catalogue, the ones tied to a condition included.
    person.is_deceased ? SCREENINGS : GENERAL_SCREENINGS,
  );
  const applicable = plan.filter((p) => p.state !== "not_applicable");
  const notApplicable = plan.filter((p) => p.state === "not_applicable");

  if (person.is_deceased) {
    return (
      <div className="">
        <PageHeader title="Screening" />
        <p className="mb-4 text-sm text-muted-foreground">{hasDiedLine(person.display_name)}</p>
        <SectionCard label="Past screenings">
          {applicable.length === 0 ? (
            <p className="text-sm text-muted-foreground">{NO_PAST_SCREENINGS}</p>
          ) : (
            <DividedList>
              {applicable.map((p) => (
                <ScreeningStatusRow key={p.def.key} p={p} />
              ))}
            </DividedList>
          )}
        </SectionCard>
      </div>
    );
  }

  return (
    <div className="">
      <PageHeader title="Screening" />

      <div className="space-y-4">
        <SectionCard label={`Suggested for ${person.display_name}`}>
          {applicable.length === 0 ? (
            <p className="py-4 text-center text-sm text-muted-foreground">
              {/* With no birth on record the planner can't tell what applies — say the age is
                  unknown rather than imply nothing is due at "this age". */}
              {!person.birth_date && !person.birth_year
                ? "Age unknown — add a date of birth or birth year to see which routine screenings apply."
                : "No routine screenings suggested at this age — add a date of birth and sex so the planner knows what applies."}
            </p>
          ) : (
            <DividedList>
              {applicable.map((p) => (
                <ScreeningRow key={p.def.key} p={p} onSchedule={() => setScheduling(p.def)} />
              ))}
            </DividedList>
          )}
          <MedicalDisclaimer>
            Typical programme ages and intervals — your local programme (and your own history) may
            differ. Timing decisions belong with you and your clinician.
          </MedicalDisclaimer>
        </SectionCard>

        {notApplicable.length > 0 && (
          <SectionCard label="Not currently suggested" bodyClassName="opacity-70">
            <DividedList>
              {notApplicable.map((p) => (
                <ListRow
                  key={p.def.key}
                  title={p.def.label}
                  subtitle={[
                    p.def.sex ? (p.def.sex === "female" ? "Women" : "Men") : "Everyone",
                    p.def.maxAge != null
                      ? `ages ${p.def.minAge}–${p.def.maxAge}`
                      : `ages ${p.def.minAge}+`,
                  ].join(" · ")}
                />
              ))}
            </DividedList>
          </SectionCard>
        )}
      </div>

      {plan.map((entry) => (
        <ScheduleScreeningDialog key={`${familyId}|${person.id}|${entry.def.key}`}
          familyId={familyId} memberId={person.id} def={entry.def}
          open={scheduling?.key === entry.def.key} onClose={() => setScheduling(null)} />
      ))}
    </div>
  );
}
