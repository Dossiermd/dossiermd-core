import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { SectionCard } from "@/components/ui/section";
import { api } from "@/lib/api";
import { calendarReminderPath } from "@/lib/calendarRoutes";
import { caregiverScreens } from "@/lib/caregiver";
import type { Member } from "@/lib/types";
import { formatDate, localDaysAgo, localMonthsAgo } from "@/lib/utils";

/**
 * Caregiver dashboard — a compact geriatric overview shown on the person page
 * for adults 65+ (suggest-only, like questionnaire audience hints). Pure
 * composition of existing queries: polypharmacy + adherence (medications),
 * falls/incidents in the last 6 months (the "2 falls in 6 months" clinical
 * trigger), the latest cognition/function/falls screens, and the next
 * appointment. TWIN: Android `ui/PersonScreen.kt` CaregiverSection.
 */
export function CaregiverCard({ familyId, member }: { familyId: string; member: Member }) {
  useFormatPreferences();
  const meds = useQuery({
    queryKey: ["supplements", familyId, member.id, "medication"],
    queryFn: () => api.listSupplements(familyId, { member_id: member.id, kind: "medication" }),
    enabled: !!familyId,
  });
  const incidents = useFeatureQuery([], {
    queryKey: ["records", familyId, member.id, "incident"],
    queryFn: ({ signal }) => api.listRecords(familyId, { member_id: member.id, record_type: "incident" }, signal),
    enabled: !!familyId,
  });
  const assessments = useQuery({
    queryKey: ["assessments", familyId, member.id],
    queryFn: () => api.listAssessments(familyId, { member_id: member.id }),
    enabled: !!familyId,
  });
  const catalog = useQuery({
    queryKey: ["questionnaire-catalog", familyId],
    queryFn: () => api.getQuestionnaireCatalog(familyId),
    enabled: !!familyId,
  });
  const events = useQuery({
    queryKey: ["events", familyId, member.id],
    queryFn: () => api.listEvents(familyId, { member_id: member.id }),
    enabled: !!familyId,
  });

  const activeMeds = (meds.data ?? []).filter((s) => s.active);
  const adherences = activeMeds
    .map((s) => s.adherence_30d)
    .filter((a): a is number => a != null);
  const avgAdherence = adherences.length
    ? Math.round((adherences.reduce((s, a) => s + a, 0) / adherences.length) * 100)
    : null;

  // Calendar-6-months window on the device calendar (TWIN: Android minusMonths(6)).
  const cutoff = localMonthsAgo(6);
  const recentIncidents = (incidents.data ?? []).filter(
    (r) => r.occurred_on && r.occurred_on >= cutoff,
  );
  const falls = recentIncidents.filter((r) => /fall/i.test(r.title)).length;

  // Latest function screen per instrument the catalog offers (the list is newest-first per
  // taken_on order isn't guaranteed — sort defensively).
  const screens = caregiverScreens(catalog.data?.questionnaires ?? []);
  const latest = new Map<string, { taken_on: string; interpretation: string | null }>();
  for (const a of [...(assessments.data ?? [])].sort((x, y) =>
    x.taken_on.localeCompare(y.taken_on),
  )) {
    if (screens.some((s) => s.key === a.questionnaire_key)) {
      latest.set(a.questionnaire_key, {
        taken_on: a.taken_on,
        interpretation: a.interpretation,
      });
    }
  }

  const today = localDaysAgo(0);
  const nextEvent = (events.data ?? [])
    .filter((e) => e.status === "scheduled" && e.scheduled_for >= today)
    .sort((a, b) => a.scheduled_for.localeCompare(b.scheduled_for))[0];

  const rows: { label: string; value: string; warn?: boolean; to?: string }[] = [
    {
      label: "Medications",
      value: `${activeMeds.length} active${activeMeds.length >= 5 ? " — polypharmacy" : ""}`,
      warn: activeMeds.length >= 5,
      to: `/medications?member=${member.id}`,
    },
  ];
  if (avgAdherence !== null)
    rows.push({
      label: "Adherence (30 d)",
      value: `${avgAdherence}%`,
      warn: avgAdherence < 80,
      to: `/medications?member=${member.id}`,
    });
  rows.push({
    label: "Falls / incidents (6 mo)",
    value:
      recentIncidents.length === 0
        ? "None"
        : `${recentIncidents.length}${falls ? ` (${falls} fall${falls === 1 ? "" : "s"})` : ""}`,
    warn: falls >= 2 || recentIncidents.length >= 2,
    to: `/history?member=${member.id}`,
  });
  for (const screen of screens) {
    const a = latest.get(screen.key);
    if (a)
      rows.push({
        label: screen.label,
        value: `${a.interpretation ?? "Taken"} · ${formatDate(a.taken_on)}`,
        to: `/assessments/${member.id}`,
      });
  }
  rows.push({
    label: "Next appointment",
    value: nextEvent ? formatDate(nextEvent.scheduled_for) : "None scheduled",
    to: calendarReminderPath(nextEvent?.id, member.id),
  });

  return (
    <SectionCard
      label="Caregiver overview"
      action={<span className="text-xs text-muted-foreground">A geriatric snapshot — meds, falls, function screens, appointments</span>}
    >
      <dl className="divide-y divide-border">
        {rows.map((row) => (
          <div key={row.label} className="flex items-center justify-between gap-3 py-2">
            <dt className="text-sm text-muted-foreground">{row.label}</dt>
            <dd
              className={`text-sm font-medium ${
                row.warn ? "text-amber-600 dark:text-amber-400" : "text-ink-1"
              }`}
            >
              {row.to ? (
                <Link to={row.to} className="hover:underline">
                  {row.value}
                </Link>
              ) : (
                row.value
              )}
            </dd>
          </div>
        ))}
      </dl>
      {falls >= 2 && (
        <p className="mt-1 rounded-lg bg-amber-500/10 px-3 py-2 text-xs text-amber-700 dark:text-amber-400">
          Two or more falls in six months is the point clinicians recommend a falls
          assessment — consider the STEADI questionnaire and a doctor's visit.
        </p>
      )}
    </SectionCard>
  );
}
