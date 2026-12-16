import type { occurrencesInRange } from "@/lib/schedule";

export type RecurringEvent = Parameters<typeof occurrencesInRange>[0];

/** Starting points, each one of the server-generated vectors in web/src/lib/schedule.test.ts. */
export const RECURRENCE_PRESETS: { key: string; label: string; month: string; event: RecurringEvent }[] = [
  {
    key: "monthly31",
    label: "Monthly from 31 January",
    month: "2023-03",
    event: { scheduled_for: "2023-01-31", recurrence_interval: 1, recurrence_unit: "month", recurrence_weekdays: null, recurrence_until: null, recurrence_count: null },
  },
  {
    key: "monthly31Leap",
    label: "The same in a leap year",
    month: "2024-03",
    event: { scheduled_for: "2024-01-31", recurrence_interval: 1, recurrence_unit: "month", recurrence_weekdays: null, recurrence_until: null, recurrence_count: null },
  },
  {
    key: "weeklyWeekdays",
    label: "Mon, Wed and Fri",
    month: "2026-01",
    event: { scheduled_for: "2026-01-05", recurrence_interval: 1, recurrence_unit: "week", recurrence_weekdays: "0,2,4", recurrence_until: null, recurrence_count: null },
  },
  {
    key: "weeklyUnselectedAnchor",
    label: "Every 2 weeks, Mon and Fri, from a Tuesday",
    month: "2026-01",
    event: { scheduled_for: "2026-01-06", recurrence_interval: 2, recurrence_unit: "week", recurrence_weekdays: "0,4", recurrence_until: null, recurrence_count: null },
  },
];
