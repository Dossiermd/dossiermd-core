// One person's status in the caregiver overview. Pure and import-free apart from
// types (a viewer build input).
//
// Twin: Android ui/Caregiver.kt ↔ iOS UI/Caregiver.swift. Keep status/copy/capacity identical.
// The server counts; this only ranks what it sent:
//   attention — a critical lab result, an overdue appointment, or a regimen falling behind;
//   review    — lab results flagged outside range but not critical. It exists so a flagged
//               result is never summarised as "No flagged issues";
//   coverage  — a regimen has unassessed items or an old payload lacks coverage counts;
//   clear     — something is on record (lab results, appointments or a regimen) and none of it
//               is flagged. Never "On track": the overview can't observe how someone is doing;
//   untracked — nothing on record to check, which is not the same as nothing wrong.
import type { CaregiverMemberRow, UnitUsage } from "@/lib/types";

export type CaregiverStatus = "attention" | "review" | "coverage" | "clear" | "untracked";

type CaregiverCoverage = Pick<CaregiverMemberRow, "supplements_tracked" | "supplements_behind"> &
  Partial<Pick<CaregiverMemberRow, "supplements_assessed" | "supplements_unassessed">>;

export function caregiverStatus(
  m: CaregiverCoverage & Pick<
    CaregiverMemberRow,
    | "critical_labs_recent"
    | "abnormal_labs_recent"
    | "overdue_reminders"
    | "labs_recent"
    | "appointments_tracked"
  >,
): CaregiverStatus {
  if (m.critical_labs_recent > 0 || m.overdue_reminders > 0 || m.supplements_behind > 0) {
    return "attention";
  }
  if (m.abnormal_labs_recent > 0) return "review";
  if (
    m.supplements_tracked > 0 &&
    (m.supplements_assessed == null || m.supplements_unassessed == null || m.supplements_unassessed > 0)
  ) return "coverage";
  if (m.labs_recent > 0 || m.appointments_tracked > 0 || m.supplements_tracked > 0) return "clear";
  return "untracked";
}

export const CAREGIVER_STATUS_LABEL: Readonly<Record<CaregiverStatus, string>> = {
  attention: "Needs attention",
  review: "Results to review",
  coverage: "Assessment incomplete",
  clear: "No flagged issues",
  untracked: "Not enough logged",
};

export const caregiverPercentCaption = "Lowest assessed item";

export const caregiverUntrackedTitle = "No tracking data yet";
export const caregiverUntrackedNote = "No appointments, recent lab results or scheduled regimen on record yet.";
export const caregiverSoloNote = "Caregiver overview brings together the people you help care for.";

// Nobody but the signed-in person in the overview. Decided from the overview alone: the family's
// plan and seats say who could be added, never who is there.
export function caregiverIsSolo(rows: readonly Pick<CaregiverMemberRow, "is_self">[]): boolean {
  return rows.every((m) => m.is_self);
}

// The newest lab result and attended appointment, from dates already formatted for the reader.
// Null when there is neither: the server never says whether a private one exists.
export function caregiverLastRecorded(lab: string | null, appointment: string | null): string | null {
  const parts = [lab && `Last lab result ${lab}`, appointment && `Last appointment ${appointment}`].filter(Boolean);
  return parts.length ? parts.join(" · ") : null;
}

export function caregiverCoverageLine(m: CaregiverCoverage): string {
  const tracked = m.supplements_tracked;
  const items = tracked === 1 ? "item" : "items";
  if (tracked === 0) return "No scheduled regimen to assess";
  if (m.supplements_assessed == null || m.supplements_unassessed == null) {
    return `${tracked} ${items} tracked; assessment coverage unavailable`;
  }
  if (m.supplements_assessed === 0) return `${tracked} ${items} tracked; none assessed yet`;
  const coverage = m.supplements_unassessed > 0
    ? `${m.supplements_unassessed} not yet assessed`
    : "all assessed";
  return `${m.supplements_behind} of ${tracked} ${items} behind; ${coverage}`;
}

export function caregiverWindowLabel(days: number): string {
  return `Over the last ${days} ${days === 1 ? "day" : "days"}`;
}

export function caregiverAdherenceValue(value: number | null | undefined): string {
  return value == null ? "—" : `${Math.round(value * 100)}%`;
}

// Create capacity only; visibility and the action's demo/offline write gates stay with callers.
export function caregiverCanAddPerson(usage: UnitUsage | undefined, canEdit: boolean): boolean {
  return !!usage && canEdit && (usage.member_seats == null || usage.members_used < usage.member_seats);
}

// The function screens the overview lists: whichever questionnaires the server's catalog
// returns in these categories, in catalog order, labelled by their short name. Never a
// fixed list of keys — an edition without an instrument simply has no row for it.
export const CAREGIVER_SCREEN_CATEGORIES = ["cognition", "function", "falls"] as const;

export function caregiverScreens(
  catalog: readonly { key: string; short_name: string; category: string }[],
): { key: string; label: string }[] {
  return catalog
    .filter((q) => (CAREGIVER_SCREEN_CATEGORIES as readonly string[]).includes(q.category))
    .map((q) => ({ key: q.key, label: q.short_name }));
}
