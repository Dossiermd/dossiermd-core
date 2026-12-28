import { describe, expect, it } from "vitest";
import { GENERAL_SCREENINGS, screeningPlan, SCREENINGS } from "./screening";
import fixture from "../../../tests/fixtures/screening_events_v1.json";
import type { CalendarEvent, HereditaryRiskItem } from "./types";

// Twin of Android ui/Screening.kt screeningPlan — keep the cases in sync.

const TODAY = "2026-07-03";

function ev(partial: Partial<CalendarEvent>): CalendarEvent {
  return {
    id: Math.random().toString(),
    member_id: "p1",
    record_id: null,
    event_type: "screening",
    scheduled_for: TODAY,
    scheduled_time: null,
    status: "scheduled",
    completed_on: null,
    recurrence_interval: null,
    recurrence_unit: null,
    recurrence_weekdays: null,
    recurrence_until: null,
    recurrence_count: null,
    reminder_days_before: 0,
    title: "",
    notes: null,
    location: null,
    metric_type: null,
    custom_metric: null,
    created_at: TODAY,
    ...partial,
  } as CalendarEvent;
}

const woman52 = { sex: "female", birth_year: 1974 };
const man30 = { sex: "male", birth_year: 1996 };

const get = (plan: ReturnType<typeof screeningPlan>, key: string) =>
  plan.find((p) => p.def.key === key)!;

describe("screeningPlan", () => {
  it("plans nothing for someone who has died, and keeps what they had done", () => {
    const died = { ...woman52, is_deceased: true };
    const relative = [{ title: "Breast cancer", degree: 1 }] as HereditaryRiskItem[];
    const plan = screeningPlan(
      died,
      [
        ev({ screening_key: "mammogram", title: "Mammogram", status: "completed", completed_on: "2015-04-02" }),
        ev({ screening_key: "mammogram", title: "Mammogram", scheduled_for: "2027-01-01" }),
        ev({ screening_key: "dental_check", title: "Dental check-up", scheduled_for: "2027-01-01" }),
      ],
      relative,
      TODAY,
    );
    expect(get(plan, "mammogram")).toMatchObject({
      state: "past",
      lastDone: "2015-04-02",
      nextDue: null,
      scheduledFor: null,
      hereditaryNote: null,
    });
    const rest = plan.filter((p) => p.def.key !== "mammogram");
    expect(rest.every((p) => p.state === "not_applicable" && !p.scheduledFor)).toBe(true);
  });

  it("applies age/sex windows", () => {
    const plan = screeningPlan(man30, [], [], TODAY);
    expect(get(plan, "mammogram").state).toBe("not_applicable"); // wrong sex
    expect(get(plan, "psa_discussion").state).toBe("not_applicable"); // too young
    // Applicable by age, nothing completed and nothing booked — no date to derive a recall from.
    expect(get(plan, "dental_check").state).toBe("no_record");
  });

  it("tracks done → next due → overdue from completed events", () => {
    const done = ev({
      title: "Cervical screening (smear test)",
      screening_key: "cervical_smear",
      status: "completed",
      completed_on: "2024-06-01",
      scheduled_for: "2024-06-01",
    });
    const plan = screeningPlan(woman52, [done], [], TODAY);
    const smear = get(plan, "cervical_smear");
    expect(smear.lastDone).toBe("2024-06-01");
    expect(smear.nextDue).toBe("2027-06-01");
    expect(smear.state).toBe("done");

    // Five years on, the 3-year recall has lapsed.
    const later = screeningPlan(woman52, [done], [], "2029-07-03");
    expect(get(later, "cervical_smear").state).toBe("overdue");
  });

  it("counts a future scheduled event as covered", () => {
    const booked = ev({ screening_key: "cervical_smear", title: "Smear at the surgery", scheduled_for: "2026-08-01" });
    const plan = screeningPlan(woman52, [booked], [], TODAY);
    expect(get(plan, "cervical_smear").state).toBe("scheduled");
    expect(get(plan, "cervical_smear").scheduledFor).toBe("2026-08-01");
  });

  it("one-offs stay done forever", () => {
    const man70 = { sex: "male", birth_year: 1956 };
    const done = ev({
      title: "AAA screening (abdominal aortic aneurysm)",
      screening_key: "aaa_screen",
      status: "completed",
      completed_on: "2022-01-01",
      scheduled_for: "2022-01-01",
    });
    expect(get(screeningPlan(man70, [done], [], TODAY), "aaa_screen").state).toBe("done");
  });

  it("first-degree hereditary risk raises the earlier-start note (suggest-only)", () => {
    const plan = screeningPlan(
      { sex: "female", birth_year: 1990 },
      [],
      [
        {
          title: "Colorectal cancer",
          relative_id: "r1",
          relative_name: "Dad",
          relation: "Father",
          degree: 1,
          inheritance_pattern: null,
          occurred_on: null,
        },
      ],
      TODAY,
    );
    expect(get(plan, "bowel_screening").hereditaryNote).toBeTruthy();
    // Second-degree relatives don't trigger it.
    const plan2 = screeningPlan(
      { sex: "female", birth_year: 1990 },
      [],
      [
        {
          title: "Colorectal cancer",
          relative_id: "r1",
          relative_name: "Gran",
          relation: "Grandmother",
          degree: 2,
          inheritance_pattern: null,
          occurred_on: null,
        },
      ],
      TODAY,
    );
    expect(get(plan2, "bowel_screening").hereditaryNote).toBeNull();
  });

  it.each(fixture.events)("counts $event_type \"$title\" for $counts_for", ({ counts_for, ...event }) => {
    const done = ev({ ...event, status: "completed", completed_on: "2026-05-01" } as Partial<CalendarEvent>);
    const plan = screeningPlan(woman52, [done], [], TODAY);
    expect(plan.filter((p) => p.lastDone).map((p) => p.def.key)).toEqual(counts_for);
  });

  it("IBD reviews are condition-only and mirror the server's labels", () => {
    const ibd = SCREENINGS.filter((d) =>
      ["ibd_surveillance_colonoscopy", "bone_density_scan"].includes(d.key),
    );
    expect(ibd.map((d) => [d.key, d.label, d.intervalYears])).toEqual([
      [
        "ibd_surveillance_colonoscopy",
        "IBD surveillance colonoscopy",
        3,
      ],
      ["bone_density_scan", "Bone density scan (DEXA)", 0],
    ]);
    expect(ibd.every((d) => d.conditionOnly)).toBe(true);
    // One recorded as the IBD review counts for it, so it is never asked for twice.
    const done = ev({ screening_key: "ibd_surveillance_colonoscopy", title: "Colonoscopy", scheduled_for: "2025-06-01", status: "completed" });
    const plan = screeningPlan({ sex: null, birth_year: 1980 }, [done], [], TODAY, ibd);
    expect(plan.find((p) => p.def.key === "ibd_surveillance_colonoscopy")!.lastDone).toBe(
      "2025-06-01",
    );
  });

  describe("condition-specific reviews (diabetic annual review)", () => {
    const dia = SCREENINGS.filter((d) =>
      ["diabetic_eye_screening", "diabetic_foot_check", "urine_acr"].includes(d.key),
    );

    it("are kept OUT of the general Screening set", () => {
      expect(GENERAL_SCREENINGS.some((d) => d.conditionOnly)).toBe(false);
      expect(GENERAL_SCREENINGS.find((d) => d.key === "diabetic_eye_screening")).toBeUndefined();
    });

    it("plan over a hub subset applies (permissive age/sex) so a child with T1D still sees them", () => {
      const child = { sex: "male" as const, birth_year: 2016 }; // age 10
      const plan = screeningPlan(child, [], [], TODAY, dia);
      expect(plan.map((p) => p.def.key).sort()).toEqual([
        "diabetic_eye_screening",
        "diabetic_foot_check",
        "urine_acr",
      ]);
      for (const p of plan) expect(p.state).toBe("no_record"); // applicable, nothing booked yet
    });

    it("diabetic eye screening does not collide with the generic eye test", () => {
      // An event titled as the diabetic screening must NOT satisfy the generic eye_test, nor
      // vice-versa — otherwise one booking would silently cover the other.
      const dEye = ev({ screening_key: "diabetic_eye_screening", title: "Diabetic eye screening (retinopathy)", scheduled_for: "2026-08-01" });
      const generic = screeningPlan({ sex: null, birth_year: 1980 }, [dEye], [], TODAY, GENERAL_SCREENINGS);
      expect(generic.find((p) => p.def.key === "eye_test")!.state).not.toBe("scheduled");
    });
  });

  it.each(fixture.last_done)("planned $scheduled_for, marked attended $completed_on: done $last_done", (row) => {
    const { last_done, ...dates } = row;
    const plan = screeningPlan(woman52, [ev({ screening_key: "eye_test", status: "completed", ...dates })], [], TODAY);
    expect(get(plan, "eye_test").lastDone).toBe(last_done);
  });
});
