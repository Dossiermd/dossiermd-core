import { describe, expect, it } from "vitest";
import { collapseNotifications } from "@/lib/notifications";
import type { ReminderNotification } from "@/lib/types";

/** Build a supplement-reminder row with sensible defaults for the fields we don't care about. */
function suppl(overrides: Partial<ReminderNotification>): ReminderNotification {
  return {
    id: "n1",
    kind: "reminder",
    member_id: "m1",
    member_name: "Maya Hartwell",
    due_on: "2026-07-29",
    read: false,
    event_id: "e1",
    event_type: "supplement",
    metric_type: null,
    custom_metric: null,
    title: "Take Propranolol",
    scheduled_for: "2026-07-29",
    scheduled_time: null,
    shared: false,
    connection_id: null,
    link_id: null,
    supplement_id: "s1",
    questionnaire_key: null,
    record_id: null,
    ticket_id: null,
    ...overrides,
  };
}

describe("collapseNotifications", () => {
  it("collapses two identical-kind supplement rows for the same member same day into one with count=2", () => {
    const items: ReminderNotification[] = [
      suppl({ id: "n1" }),
      suppl({ id: "n2" }),
    ];
    const out = collapseNotifications(items);
    expect(out).toHaveLength(1);
    expect(out[0].id).toBe("n1"); // representative is the first one seen
    expect(out[0].count).toBe(2);
  });

  it("keeps a day's doses at different times apart", () => {
    const out = collapseNotifications([suppl({ id: "n1", scheduled_time: "08:00" }), suppl({ id: "n2", scheduled_time: "20:00" })]);
    expect(out.map((n) => n.id)).toEqual(["n1", "n2"]);
  });

  it("does not collapse rows on different days", () => {
    const items: ReminderNotification[] = [
      suppl({ id: "n1", due_on: "2026-07-29" }),
      suppl({ id: "n2", due_on: "2026-07-30" }),
    ];
    const out = collapseNotifications(items);
    expect(out).toHaveLength(2);
    expect(out.map((n) => n.count)).toEqual([1, 1]);
  });

  it("does not collapse rows for different members", () => {
    const items: ReminderNotification[] = [
      suppl({ id: "n1", member_id: "m1" }),
      suppl({ id: "n2", member_id: "m2" }),
    ];
    const out = collapseNotifications(items);
    expect(out).toHaveLength(2);
    expect(out.map((n) => n.count)).toEqual([1, 1]);
  });
});
