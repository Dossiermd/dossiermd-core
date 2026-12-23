import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api";
import type { RecapItem } from "@/lib/onboardingRecap";
import type { Member } from "@/lib/types";
import { StarterDirtyContext, StarterRecapContext } from "./contexts";
import { TargetsStep } from "./TargetsStep";

const api = vi.hoisted(() => ({
  getNutritionGoal: vi.fn(),
  setNutritionGoal: vi.fn(),
  getWeightGoal: vi.fn(),
  putWeightGoal: vi.fn(),
  listMetricRanges: vi.fn(),
  setMetricRange: vi.fn(),
  setWorkoutGoal: vi.fn(),
  getWorkoutGoal: vi.fn(),
  updateMember: vi.fn(),
}));
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  api,
}));
const authState = vi.hoisted(() => ({ unit_system: "metric" }));
vi.mock("@/providers/AuthProvider", async (original) => ({
  ...(await original<typeof import("@/providers/AuthProvider")>()),
  useAuth: () => ({ user: { id: "u1", unit_system: authState.unit_system } }),
}));

const flags = vi.hoisted(() => ({ off: [] as string[] }));
vi.mock("@/lib/featureFlags", async (original) => ({
  ...(await original<typeof import("@/lib/featureFlags")>()),
  useFeatureFlags: () => (key: string) => !flags.off.includes(key),
}));

const self = { id: "self-1", display_name: "Jamie", is_self: true } as Member;
const GOAL = {
  member_id: "self-1", calorie_target: 2000, protein_g: 100, carbs_g: 250, fat_g: 67,
  water_target_ml: 2000, dri_preset: "", nutrient_targets: {}, meals: null,
};

function setup() {
  const onDone = vi.fn();
  const recap: RecapItem[] = [];
  const dirty = vi.fn();
  render(
    <StarterDirtyContext.Provider value={dirty}>
      <StarterRecapContext.Provider value={(i) => recap.push(i)}>
        <TargetsStep familyId="f1" self={self} onDone={onDone} />
      </StarterRecapContext.Provider>
    </StarterDirtyContext.Provider>,
  );
  return { onDone, recap, dirty };
}
const type = (label: RegExp, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const saveBtn = () => screen.getByRole("button", { name: /^save/i });

beforeEach(() => {
  authState.unit_system = "metric";
  flags.off = [];
  for (const fn of Object.values(api)) fn.mockReset();
  api.getNutritionGoal.mockResolvedValue(GOAL);
  api.setNutritionGoal.mockResolvedValue(GOAL);
  api.getWeightGoal.mockResolvedValue(null);
  api.putWeightGoal.mockResolvedValue({});
  api.listMetricRanges.mockResolvedValue([]);
  api.setMetricRange.mockResolvedValue({});
  api.getWorkoutGoal.mockResolvedValue({ member_id: "self-1", weekly_sessions_target: 3, weekly_active_minutes_target: 150,
    weekly_sets_target: null, weekly_distance_m_target: null, max_hr_override: null, resting_hr: null });
  api.setWorkoutGoal.mockResolvedValue({});
  api.updateMember.mockResolvedValue({});
});
afterEach(cleanup);

describe("TargetsStep", () => {
  it("sends nothing when every field is blank, and Save is off", () => {
    setup();
    expect((saveBtn() as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(saveBtn());
    for (const fn of Object.values(api)) expect(fn).not.toHaveBeenCalled();
  });

  it.each([
    ["nutrition", /daily calories/i],
    ["exercise", /workouts per week/i],
    ["sleep", /sleep target/i],
  ])("leaves out a target whose page is switched off: %s", (key, label) => {
    flags.off = [key];
    setup();
    expect(screen.queryByLabelText(label)).toBeNull();
    expect(document.querySelectorAll("input")).toHaveLength(4);
  });

  it("keeps a target that was typed before its page was switched off", () => {
    setup();
    type(/daily calories/i, "1900");
    flags.off = ["nutrition"];
    type(/steps/i, "8000");
    expect((screen.getByLabelText(/daily calories/i) as HTMLInputElement).value).toBe("1900");
  });

  it("calories: reads the goal and puts it back with only the calories changed", async () => {
    const { onDone, recap } = setup();
    type(/daily calories/i, "1900");
    fireEvent.click(saveBtn());
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    expect(api.setNutritionGoal).toHaveBeenCalledWith("f1", "self-1", {
      calorie_target: 1900, protein_g: 100, carbs_g: 250, fat_g: 67,
      water_target_ml: 2000, dri_preset: "", nutrient_targets: {},
    });
    expect(api.putWeightGoal).not.toHaveBeenCalled();
    expect(api.updateMember).not.toHaveBeenCalled();
    expect(recap).toEqual([expect.objectContaining({ kind: "target", id: "calories", href: "/nutrition" })]);
  });

  it("weight goal: puts the goal in the account unit and mirrors the chart target", async () => {
    authState.unit_system = "imperial";
    const { onDone, recap } = setup();
    type(/body weight goal/i, "165,5");
    fireEvent.click(saveBtn());
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    expect(api.putWeightGoal).toHaveBeenCalledWith("f1", "self-1", {
      target_value: 165.5, unit: "lb", start_value: null, start_date: expect.stringMatching(/^\d{4}-\d{2}-\d{2}$/),
      target_date: null, active: true,
    });
    expect(api.setMetricRange).toHaveBeenCalledWith("f1", {
      member_id: "self-1", metric_type: "weight", custom_metric: null, unit: "lb", low: null, high: null,
      value2_low: null, value2_high: null, target: 165.5,
    });
    expect(recap[0]).toMatchObject({ kind: "target", id: "weight", label: expect.stringContaining("165.5 lb") });
  });

  it("weighs in kg for a metric account", async () => {
    const { onDone } = setup();
    type(/body weight goal/i, "70");
    fireEvent.click(saveBtn());
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    expect(api.putWeightGoal.mock.calls[0][2]).toMatchObject({ target_value: 70, unit: "kg" });
  });

  it("weight goal refused for a child: plain sentence, the other fields still save, the step carries on", async () => {
    api.putWeightGoal.mockRejectedValue(new ApiError(422, "Weight goals aren't offered for children"));
    const { onDone, recap } = setup();
    type(/body weight goal/i, "40");
    type(/workouts per week/i, "3");
    fireEvent.click(saveBtn());
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    expect(screen.getByText(/weight goals aren't offered for children/i)).toBeTruthy();
    expect(api.setMetricRange).not.toHaveBeenCalled();
    expect(recap.map((r) => r.id)).toEqual(["workouts"]);
  });

  it("workouts per week: reads the goal, changes only the sessions", async () => {
    const { onDone, recap } = setup();
    type(/workouts per week/i, "4");
    fireEvent.click(saveBtn());
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    expect(api.setWorkoutGoal).toHaveBeenCalledWith("f1", "self-1", {
      weekly_sessions_target: 4, weekly_active_minutes_target: 150, weekly_sets_target: null,
      weekly_distance_m_target: null, max_hr_override: null, resting_hr: null,
    });
    expect(recap[0]).toMatchObject({ kind: "target", id: "workouts", href: "/exercise" });
  });

  it("daily steps: a steps range with a target only", async () => {
    const { onDone, recap } = setup();
    type(/daily steps/i, "8000");
    fireEvent.click(saveBtn());
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    expect(api.setMetricRange).toHaveBeenCalledWith("f1", {
      member_id: "self-1", metric_type: "steps", custom_metric: null, unit: "steps", low: null, high: null,
      value2_low: null, value2_high: null, target: 8000,
    });
    expect(recap[0]).toMatchObject({ kind: "target", id: "steps" });
  });

  it("replay keeps a steps band the person set and changes only the target", async () => {
    api.listMetricRanges.mockResolvedValue([
      { id: "r1", member_id: "self-1", metric_type: "steps", custom_metric: null, unit: "steps", low: 6000, high: 20000, target: 7000,
        value2_low: null, value2_high: null },
    ]);
    const { onDone } = setup();
    type(/daily steps/i, "8000");
    fireEvent.click(saveBtn());
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    expect(api.listMetricRanges).toHaveBeenCalledWith("f1", "self-1");
    expect(api.setMetricRange).toHaveBeenCalledWith("f1", expect.objectContaining({ low: 6000, high: 20000, target: 8000 }));
  });

  it("replay keeps an existing weight goal's start and date, and drops a band only when its unit differs", async () => {
    api.getWeightGoal.mockResolvedValue({ member_id: "self-1", target_value: 80, unit: "kg", start_value: 92,
      start_date: "2026-01-02", target_date: "2026-12-31", active: true });
    api.listMetricRanges.mockResolvedValue([
      { id: "r2", member_id: "self-1", metric_type: "weight", custom_metric: null, unit: "lb", low: 150, high: 190, target: null,
        value2_low: null, value2_high: null },
    ]);
    const { onDone } = setup();
    type(/body weight goal/i, "75");
    fireEvent.click(saveBtn());
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    expect(api.putWeightGoal).toHaveBeenCalledWith("f1", "self-1", {
      target_value: 75, unit: "kg", start_value: 92, start_date: "2026-01-02", target_date: "2026-12-31", active: true,
    });
    expect(api.setMetricRange).toHaveBeenCalledWith("f1", expect.objectContaining({ unit: "kg", low: null, high: null, target: 75 }));
  });

  it("sleep: hours become minutes on the person", async () => {
    const { onDone, recap } = setup();
    type(/sleep target/i, "7,5");
    fireEvent.click(saveBtn());
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    expect(api.updateMember).toHaveBeenCalledWith("f1", "self-1", { sleep_target_min: 450 });
    expect(recap[0]).toMatchObject({ kind: "target", id: "sleep", href: "/sleep" });
  });

  it.each([["3.9"], ["14.5"], ["abc"]])("sleep hours %s is refused before anything is sent", (v) => {
    setup();
    type(/sleep target/i, v);
    expect((saveBtn() as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText(/between 4 and 14 hours/i)).toBeTruthy();
  });

  it("a failed field is reported inline while the others still save; retry sends only the failed one", async () => {
    api.updateMember.mockRejectedValueOnce(new ApiError(400, "Could not save that."));
    const { onDone, recap } = setup();
    type(/daily steps/i, "9000");
    type(/sleep target/i, "8");
    fireEvent.click(saveBtn());
    expect(await screen.findByText("Could not save that.")).toBeTruthy();
    expect(onDone).not.toHaveBeenCalled();
    expect(recap.map((r) => r.id)).toEqual(["steps"]);
    expect((screen.getByLabelText(/sleep target/i) as HTMLInputElement).value).toBe("8");
    fireEvent.click(saveBtn());
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    expect(api.setMetricRange).toHaveBeenCalledTimes(1);
    expect(api.updateMember).toHaveBeenCalledTimes(2);
    expect(recap.map((r) => r.id)).toEqual(["steps", "sleep"]);
  });

  it("reports typed input as unsaved work", () => {
    const { dirty } = setup();
    type(/daily steps/i, "9000");
    expect(dirty).toHaveBeenLastCalledWith(true);
  });
});
