import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { MemoryRouter } from "react-router-dom";
import { toast } from "sonner";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { api, ApiError, NetworkError } from "@/lib/api";
import type { Member } from "@/lib/types";
const auth = vi.hoisted(() => ({ user: { id: "u", is_demo: false, hidden_features: [], unit_system: "metric" } }));
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => auth }));
vi.mock("@/providers/UnitProvider", () => ({ useUnit: () => ({ activeUnit: { id: "f" } }) }));
vi.mock("@/lib/memberRoute", () => ({ useMemberRoute: () => ({ activeMember: "m" }) }));
vi.mock("@/lib/roles", () => ({ useUnitRole: () => ({ canEdit: true }) }));
const member = { id: "m", display_name: "Maya", is_self: true, sex: "female", birth_year: 1990 } as Member;
const valid = [["6,2", 6.2], ["6.2", 6.2], [" 6,2 ", 6.2], [",5", .5], [".5", .5], ["6,", 6], ["6.", 6], ["1,234", 1.234]] as const;
const invalid = ["1,234,567", "1.234,5", "1,234.5", "1 234", "1\u00a0234", "1\u202f234", "1'234", "6,,2", "6..2", "1e3", "1E-7", "0x10", "NaN", "Infinity", "+", ",", "−6", "６.２"];
function mount(node: React.ReactNode, data: [unknown[], unknown][] = []) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity }, mutations: { retry: false } } });
  qc.setQueryData(["members", "f"], [member]);
  for (const [key, value] of data) qc.setQueryData(key, value);
  // Keep the captured save separate from subsequent reads of this fictional fixture.
  vi.spyOn(qc, "invalidateQueries").mockResolvedValue();
  return render(<QueryClientProvider client={qc}><MemoryRouter>{node}</MemoryRouter></QueryClientProvider>);
}
function replace(label: string, raw: string) {
  const field = screen.getByLabelText(label, { exact: true });
  fireEvent.change(field, { target: { value: raw } }); fireEvent.blur(field);
  expect((field as HTMLInputElement).value).toBe(raw);
  return field;
}
beforeEach(() => { vi.useFakeTimers({ toFake: ["Date"] }); vi.setSystemTime(new Date("2026-10-19T08:05:00Z")); });
afterEach(() => { auth.user.unit_system = "metric"; localStorage.clear(); cleanup(); vi.restoreAllMocks(); vi.useRealTimers(); });

import { AddWorkoutDialog } from "./AddWorkoutDialog";
import { loadWorkoutDraft, setLiveWorkoutOpen } from "./LiveWorkoutShell";
import { emptySet, sessionDurationSeconds } from "@/lib/workouts";
import { DECIMAL_HINT } from "@/lib/utils";
import type { WorkoutExercise } from "@/lib/types";
const oversized = ["35791394.2", "35791394,2", "2147483647:00", "596523:14:08", "9223372036854775807:00", "0:9223372036854775807", "9".repeat(308) + ".5", "9".repeat(308) + ",5", "9".repeat(308) + ":00"];
function workout(live = false) {
  const exercises = [{id:"ex",name:"Synthetic lift",measurement_type:"weight_reps",sets:[{...emptySet(),weight:20,reps:6,rpe:2}],rest_seconds:60}, {id:"run",name:"Synthetic run",measurement_type:"distance_duration",sets:[{...emptySet(),distance_m:1000,duration_seconds:60}]}] as WorkoutExercise[];
  return mount(<AddWorkoutDialog familyId="f" memberId="m" loggedOn="2026-10-01" open live={live} initialExercises={exercises} />, [
    [["exercise-catalog", "f", "", null], []], [["routines", "f"], []], [["workouts", "f", "m"], []],
  ]);
}
it("shares one decimal hint across compact set fields and retains a local RPE error", () => {
  workout();
  const hint = screen.getByText(DECIMAL_HINT);
  for (const label of ["kg", "km", "RPE"]) {
    const field = screen.getByLabelText(label, { exact: true });
    expect(field.getAttribute("aria-describedby")).toBe(hint.id);
    expect(field.parentElement?.contains(hint)).toBe(false);
  }
  const rpe = replace("RPE", "1e3");
  const ids = rpe.getAttribute("aria-describedby")!.split(/\s+/);
  expect(ids).toContain(hint.id);
  const error = ids.map(id => document.getElementById(id)).find(node => node?.getAttribute("role") === "alert");
  expect(error?.textContent).toBe("Enter a number of zero or more.");
  expect(rpe.parentElement?.contains(error!)).toBe(true);
  expect(screen.getAllByText(DECIMAL_HINT)).toHaveLength(1);
});

// DECIMAL_FORM_CASE D25.weight
// DECIMAL_FORM_CASE D25.distance
// DECIMAL_FORM_CASE D25.rpe
it.each([["kg","weight",0,1],["km","distance_m",1,1000],["RPE","rpe",0,1]] as const)("%s commaAndDotReachTheRealSave / malformedNonblankBlocksTheRealSave", async (label,key,index,factor) => {
  const save = vi.spyOn(api,"logWorkout").mockResolvedValue({} as never);
  for (const [raw,n] of valid) {
    workout();
    for (const bad of raw === valid[0][0] ? invalid : []) {
      const input = replace(label,bad); fireEvent.click(screen.getByRole("button",{name:"Log workout"}));
      expect(input.getAttribute("aria-invalid")).toBe("true"); expect(save).not.toHaveBeenCalled();
    }
    replace(label,raw); fireEvent.click(screen.getByRole("button",{name:"Log workout"}));
    fireEvent.click(screen.getByRole("button",{name:"Done"}));
    await waitFor(() => expect(save).toHaveBeenCalledOnce());
    const body = save.mock.calls[0][1] as {exercises:{sets:Record<string,number>[]}[]};
    expect(body.exercises[index].sets[0][key]).toBeCloseTo(n*factor,10); cleanup();save.mockClear();
  }
});

it.each(["kg", "km", "RPE", "Duration (mm:ss or minutes)"])("minimize/resume retains invalid %s and prevents a stale write", async label => {
  const save = vi.spyOn(api, "logWorkout").mockResolvedValue({} as never);
  workout(true);
  replace(label, "1e3");
  fireEvent.click(screen.getByRole("button", { name: "Minimize workout" }));
  expect(screen.queryByLabelText(label, { exact: true })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: /Reopen workout in progress/ }));
  expect((screen.getByRole("button", { name: "Finish workout" }) as HTMLButtonElement).disabled).toBe(true);
  expect((screen.getByLabelText(label, { exact: true }) as HTMLInputElement).value).toBe("1e3");
  fireEvent.click(screen.getByRole("button", { name: "Finish workout" }));
  expect(save).not.toHaveBeenCalled();
  replace(label, "6,2");
  fireEvent.click(screen.getByRole("button", { name: "Finish workout" }));
  fireEvent.click(screen.getByRole("button", { name: "Done" }));
  await waitFor(() => expect(save).toHaveBeenCalledOnce());
});

it("distance keeps exact comma text through conversion, sibling updates and minimize/resume", async () => {
  const save = vi.spyOn(api, "logWorkout").mockResolvedValue({} as never);
  workout(true);
  replace("km", "0,0021");
  replace("RPE", "2,5");
  fireEvent.click(screen.getByRole("button", { name: "Minimize workout" }));
  fireEvent.click(screen.getByRole("button", { name: /Reopen workout in progress/ }));
  expect((screen.getByLabelText("km") as HTMLInputElement).value).toBe("0,0021");
  fireEvent.click(screen.getByRole("button", { name: "Finish workout" }));
  fireEvent.click(screen.getByRole("button", { name: "Done" }));
  await waitFor(() => expect(save).toHaveBeenCalledOnce());
  expect((save.mock.calls[0][1] as { exercises: WorkoutExercise[] }).exercises[1].sets[0].distance_m).toBeCloseTo(2.1, 10);
  expect(JSON.stringify(save.mock.calls[0][1])).not.toContain('"inputs"');
});

// TWIN: DecimalWorkoutFormsTest / DecimalWorkoutFormsTests tiny comma capture.
it.each([["0,0021", 0.0021], ["0,0000001", 0.0000001]] as const)("metric weight %s keeps input precision through the real save", async (raw, expected) => {
  const save = vi.spyOn(api, "logWorkout").mockResolvedValue({} as never);
  workout(true);
  replace("kg", raw); replace("km", "0,0021"); replace("RPE", "2,5");
  fireEvent.click(screen.getByRole("button", { name: "Minimize workout" }));
  fireEvent.click(screen.getByRole("button", { name: /Reopen workout in progress/ }));
  expect((screen.getByLabelText("kg") as HTMLInputElement).value).toBe(raw);
  expect((screen.getByLabelText("km") as HTMLInputElement).value).toBe("0,0021");
  fireEvent.click(screen.getByRole("button", { name: "Finish workout" }));
  fireEvent.click(screen.getByRole("button", { name: "Done" }));
  await waitFor(() => expect(save).toHaveBeenCalledOnce());
  const body = save.mock.calls[0][1] as { exercises: WorkoutExercise[] };
  expect(body.exercises[0].sets[0].weight).toBe(expected);
  expect(body.exercises[1].sets[0].distance_m).toBe(0.0021 * 1000);
});

it("persisted live drafts retain invalid raw input and refuse stale saves after remount", () => {
  workout(true);
  replace("kg", "1e3"); replace("km", "0,0021");
  const draft = loadWorkoutDraft();
  expect(draft).not.toBeNull();
  cleanup();
  mount(<AddWorkoutDialog familyId="f" memberId="m" loggedOn="2026-10-01" open live draft={draft!} />);
  expect((screen.getByLabelText("kg") as HTMLInputElement).value).toBe("1e3");
  expect((screen.getByLabelText("km") as HTMLInputElement).value).toBe("0,0021");
  expect((screen.getByRole("button", { name: "Finish workout" }) as HTMLButtonElement).disabled).toBe(true);
});

it("removing an invalid exercise clears only its drafts, even when remaining row indices shift", () => {
  workout();
  replace("kg", "1e3"); replace("km", "6,");
  fireEvent.click(screen.getAllByRole("button", { name: "Remove exercise" })[0]);
  expect((screen.getByLabelText("km") as HTMLInputElement).value).toBe("6,");
  expect((screen.getByRole("button", { name: "Log workout" }) as HTMLButtonElement).disabled).toBe(false);
});

it("marking a set complete never replaces malformed text with a previous value", () => {
  const lift = { name: "Synthetic lift", measurement_type: "weight_reps", sets: [{ ...emptySet(), reps: 6, completed: false }] } as WorkoutExercise;
  const previous = { ...lift, sets: [{ ...emptySet(), weight: 20, reps: 6 }] };
  mount(<AddWorkoutDialog familyId="f" memberId="m" loggedOn="2026-10-01" open live initialExercises={[lift]}
    priorSessions={[{ id: "prior", performed_on: "2026-09-30", exercises: [previous] } as never]} />);
  replace("kg", "1e3");
  fireEvent.click(screen.getByRole("button", { name: "Mark complete" }));
  expect((screen.getByLabelText("kg") as HTMLInputElement).value).toBe("1e3");
  expect((screen.getByRole("button", { name: "Finish workout" }) as HTMLButtonElement).disabled).toBe(true);
});
// DECIMAL_FORM_CASE D26.sessionDuration
// DECIMAL_FORM_CASE D26.setDuration
it.each(["Duration (mm:ss or minutes, optional)","Duration (mm:ss or minutes)"])("%s retains oversized drafts and refuses stale saves", async label => {
  const save = vi.spyOn(api,"logWorkout").mockResolvedValue({} as never);
  workout();
  replace(label,"6,2");
  for (const raw of oversized) {
    const field = replace(label,raw); fireEvent.click(screen.getByRole("button",{name:"Log workout"}));
    expect(field.getAttribute("aria-invalid")).toBe("true"); expect(save).not.toHaveBeenCalled();
  }
  replace(label,"2:29"); fireEvent.click(screen.getByRole("button",{name:"Log workout"}));
  fireEvent.click(screen.getByRole("button",{name:"Done"}));
  await waitFor(() => expect(save).toHaveBeenCalledOnce());
  const body = save.mock.calls[0][1] as {duration_min:number;exercises:{sets:{duration_seconds:number}[]}[]};
  expect(label.includes("optional") ? body.duration_min : body.exercises[1].sets[0].duration_seconds).toBe(label.includes("optional") ? 149/60 : 149);
});


it("adopting the previous set replaces an invalid draft even when the stored number is unchanged", async () => {
  const lift = {name:"Synthetic lift",measurement_type:"weight_reps",sets:[{...emptySet(),weight:20,reps:6}]} as WorkoutExercise;
  mount(<AddWorkoutDialog familyId="f" memberId="m" loggedOn="2026-10-01" open initialExercises={[lift]}
    priorSessions={[{id:"prior",performed_on:"2026-09-30",exercises:[lift]} as never]} />);
  replace("kg","1e3");
  fireEvent.click(screen.getByRole("button",{name:/Use last time's values/}));
  await waitFor(() => expect((screen.getByLabelText("kg") as HTMLInputElement).value).toBe("20"));
  expect((screen.getByRole("button",{name:"Log workout"}) as HTMLButtonElement).disabled).toBe(false);
});

it.each(["metric","imperial"])("%s routine saves keep unit conversions and incomplete comma text", async system => {
  auth.user.unit_system = system;
  const create = vi.spyOn(api,"createRoutine").mockResolvedValue({id:"new"} as never);
  const remove = vi.spyOn(api,"deleteRoutine").mockResolvedValue(undefined);
  const lift = {name:"Synthetic lift",measurement_type:"weight_reps",sets:[{...emptySet(),weight:20,reps:6}],rest_seconds:60} as WorkoutExercise;
  mount(<AddWorkoutDialog familyId="f" memberId="m" loggedOn="2026-10-01" open routineEdit={{id:"old",name:"Routine",exercises:[lift]} as never} />);
  const label = system === "metric" ? "kg" : "lb";
  replace(label,"6,"); replace("RPE","2,5"); expect((screen.getByLabelText(label) as HTMLInputElement).value).toBe("6,");
  replace(label,"1e3"); fireEvent.click(screen.getByRole("button",{name:"Update routine"})); expect(create).not.toHaveBeenCalled();
  replace(label,"6,2"); fireEvent.click(screen.getByRole("button",{name:"Update routine"}));
  await waitFor(() => expect(create).toHaveBeenCalledOnce());
  expect((create.mock.calls[0][1] as {exercises:WorkoutExercise[]}).exercises[0].sets[0].weight).toBe(system === "metric" ? 6.2 : Math.round(6.2 * .45359237 * 1000) / 1000);
  expect((create.mock.calls[0][1] as {exercises:WorkoutExercise[]}).exercises[0].rest_seconds).toBe(60);
  await waitFor(() => expect(remove).toHaveBeenCalledWith("f","old"));
});

// (TWIN: iOS WriteSubmitTests.testAPartialRefusalStaysLockedWithRetry):
// the copy is stored and only the cleanup DELETE was refused. Unlocking the editor would let a
// change ride the same key and replay the OLD copy, so it stays locked; Retry replays the copy
// under the same key and deletes the original.
it("a refused routine cleanup keeps the editor locked and Retry deletes the original", async () => {
  const create = vi.spyOn(api,"createRoutine").mockResolvedValue({id:"new"} as never);
  const { ApiError } = await import("@/lib/api");
  const remove = vi.spyOn(api,"deleteRoutine")
    .mockRejectedValueOnce(new ApiError(409, "Fictional conflict", { code: "conflict" }, true))
    .mockResolvedValue(undefined);
  const lift = {name:"Synthetic lift",measurement_type:"weight_reps",sets:[{...emptySet(),weight:20,reps:6}],rest_seconds:60} as WorkoutExercise;
  mount(<AddWorkoutDialog familyId="f" memberId="m" loggedOn="2026-10-01" open routineEdit={{id:"old",name:"Routine",exercises:[lift]} as never} />);
  replace("kg","25");
  fireEvent.click(screen.getByRole("button",{name:"Update routine"}));
  await screen.findByText(/The new copy was saved, but the original routine could not be removed/);
  expect(screen.getByLabelText("kg").matches(":disabled")).toBe(true);
  fireEvent.click(screen.getByRole("button",{name:"Retry"}));
  await waitFor(() => expect(remove).toHaveBeenCalledTimes(2));
  expect(create).toHaveBeenCalledTimes(2);
  const [first, second] = create.mock.calls as unknown as [string, {exercises:WorkoutExercise[]}, {idempotencyKey?: string}][];
  expect(second[2]?.idempotencyKey).toBe(first[2]?.idempotencyKey);
  expect(second[1]).toEqual(first[1]);
  expect(remove).toHaveBeenLastCalledWith("f","old");
});

it("a resumed live draft retains comma text across sibling updates and finish retry", async () => {
  const save = vi.spyOn(api,"logWorkout").mockRejectedValueOnce(new Error("Synthetic refusal")).mockResolvedValue({} as never);
  const exercise = {name:"Synthetic lift",measurement_type:"weight_reps",sets:[{...emptySet(),weight:20,reps:6,completed:true}]} as WorkoutExercise;
  mount(<AddWorkoutDialog familyId="f" memberId="m" loggedOn="2026-10-01" open live
    draft={{familyId:"f",memberId:"m",loggedOn:"2026-10-01",live:true,startedAtMs:Date.now()-60000,exercises:[exercise],title:"Resume",activity:"strength_training",notes:""} as never} />);
  replace("kg","6,"); replace("RPE","2,5"); expect((screen.getByLabelText("kg") as HTMLInputElement).value).toBe("6,");
  replace("kg","6,2"); fireEvent.click(screen.getByRole("button",{name:"Finish workout"})); fireEvent.click(screen.getByRole("button",{name:"Done"}));
  // The canonical presenter; Retry resends the same frozen body and live-draft key.
  await screen.findByText(/We couldn't confirm whether this was saved/); fireEvent.click(screen.getByRole("button",{name:"Retry"}));
  await waitFor(() => expect(save).toHaveBeenCalledTimes(2));
  expect(save.mock.calls[1][1]).toEqual(save.mock.calls[0][1]);
  expect(save.mock.calls[1][2]).toEqual(save.mock.calls[0][2]);
  expect((save.mock.calls[0][2] as {idempotencyKey:string}).idempotencyKey).toMatch(/^wk-m-\d+$/);
  expect((save.mock.calls[1][1] as {exercises:WorkoutExercise[]}).exercises[0].sets[0].weight).toBe(6.2);
});

// The first Finish was stored and its answer lost; the workout was then resumed and trained on.
const replayed = (id: string) => ({ id, idempotent_replay: true }) as never;
const gone = () => new ApiError(404, "workout not found", undefined, true);
function resumeAndFinish() {
  const exercise = {name:"Synthetic lift",measurement_type:"weight_reps",sets:[{...emptySet(),weight:20,reps:6,completed:true},{...emptySet(),weight:22,reps:5,completed:true}]} as WorkoutExercise;
  mount(<AddWorkoutDialog familyId="f" memberId="m" loggedOn="2026-10-01" open live
    draft={{familyId:"f",memberId:"m",loggedOn:"2026-10-01",live:true,startedAtMs:Date.now()-60000,exercises:[exercise],title:"Resume",activity:"strength_training",notes:""} as never} />);
  fireEvent.click(screen.getByRole("button",{name:"Finish workout"})); fireEvent.click(screen.getByRole("button",{name:"Done"}));
}

it("a resumed workout whose first save had landed stores the sets added since", async () => {
  const save = vi.spyOn(api,"logWorkout").mockResolvedValue(replayed("stored-1"));
  const update = vi.spyOn(api,"updateWorkout").mockRejectedValueOnce(new NetworkError()).mockResolvedValue({} as never);
  resumeAndFinish();
  // An unanswered replacement stays unconfirmed: the workout is not called saved.
  fireEvent.click(await screen.findByRole("button",{name:"Retry"}));
  await waitFor(() => expect(loadWorkoutDraft()).toBeNull());
  expect(update).toHaveBeenCalledTimes(2);
  const [family, id, body] = update.mock.calls[1];
  expect([family, id]).toEqual(["f", "stored-1"]);
  expect(body).toEqual(save.mock.calls[0][1]);
  expect((body as {exercises:WorkoutExercise[]}).exercises[0].sets).toHaveLength(2);
  expect(save.mock.calls[1]).toEqual(save.mock.calls[0]);
});

it("a resumed workout whose stored copy was deleted is logged again", async () => {
  const save = vi.spyOn(api,"logWorkout").mockResolvedValueOnce(replayed("stored-1-abcdef")).mockResolvedValue({ id: "stored-2" } as never);
  const update = vi.spyOn(api,"updateWorkout").mockRejectedValue(gone());
  resumeAndFinish();
  await waitFor(() => expect(loadWorkoutDraft()).toBeNull());
  expect(update).toHaveBeenCalledTimes(1);
  expect(save).toHaveBeenCalledTimes(2);
  const keys = save.mock.calls.map((c) => (c[2] as { idempotencyKey: string }).idempotencyKey);
  expect(keys[1]).toBe(`${keys[0]}-stored-1`);
  expect(save.mock.calls[1][1]).toEqual(save.mock.calls[0][1]);
});

it("a starred exercise keeps its catalogue link and type", async () => {
  const plank = { id: "cat-plank", name: "Plank", measurement_type: "duration", category: "strength", equipment: null, primary_muscles: [] };
  const shelves: [unknown[], unknown][] = [[["routines", "f"], []], [["workouts", "f", "m"], []]];
  vi.spyOn(api,"searchExerciseCatalog").mockResolvedValue({ items: [plank], scope: "full" } as never);
  const save = vi.spyOn(api,"logWorkout").mockResolvedValue({ id: "w" } as never);
  mount(<AddWorkoutDialog familyId="f" memberId="m" loggedOn="2026-10-01" open />, shelves);
  fireEvent.change(screen.getByPlaceholderText(/search/i), { target: { value: "plank" } });
  fireEvent.click(await screen.findByRole("button", { name: "Add Plank to favourites" }));
  cleanup();

  mount(<AddWorkoutDialog familyId="f" memberId="m" loggedOn="2026-10-01" open />, shelves);
  fireEvent.click(await screen.findByRole("button", { name: "Plank" }));
  fireEvent.change(screen.getByPlaceholderText("mm:ss"), { target: { value: "1:00" } });
  fireEvent.blur(screen.getByPlaceholderText("mm:ss"));
  fireEvent.click(screen.getByRole("button", { name: "Log workout" }));
  fireEvent.click(screen.getByRole("button", { name: "Done" }));
  await waitFor(() => expect(save).toHaveBeenCalled());
  expect((save.mock.calls[0][1] as {exercises:WorkoutExercise[]}).exercises[0]).toMatchObject({
    name: "Plank", catalog_item_id: "cat-plank", measurement_type: "duration",
  });
});

it("collapsing set options retains invalid effort text and blocks stale saves", async () => {
  localStorage.setItem("dm.exercise.effort","rir");
  const save = vi.spyOn(api,"logWorkout").mockResolvedValue({} as never);
  workout();
  fireEvent.click(screen.getAllByRole("button",{name:"More set options"})[0]);
  replace("RPE","1e3");
  fireEvent.click(screen.getByRole("button",{name:"Hide set options"}));
  fireEvent.click(screen.getByRole("button",{name:"Log workout"}));
  expect((screen.getByRole("button",{name:"Log workout"}) as HTMLButtonElement).disabled).toBe(true);
  expect(save).not.toHaveBeenCalled();
  fireEvent.click(screen.getAllByRole("button",{name:"More set options"})[0]);
  expect((screen.getByLabelText("RPE") as HTMLInputElement).value).toBe("1e3");
});

const button = (name: string) => screen.getByRole("button", { name }) as HTMLButtonElement;
const editor = (props: Partial<Parameters<typeof AddWorkoutDialog>[0]> = {}) =>
  mount(<AddWorkoutDialog familyId="f" memberId="m" loggedOn="2026-10-01" open {...props} />);

it("logs a workout that has a duration and no sets, and says what is missing until then", async () => {
  const save = vi.spyOn(api, "logWorkout").mockResolvedValue({} as never);
  editor({ initialActivity: "yoga", initialTitle: "Flow" });
  const missing = screen.getByText("Enter a duration greater than zero or add an exercise with a set.");
  expect(button("Log workout").getAttribute("aria-describedby")).toBe(missing.id);
  expect(button("Log workout").disabled).toBe(true);
  replace("Duration (mm:ss or minutes, optional)", "1e3");
  expect(screen.getByText("Correct the highlighted numbers before saving.")).toBeTruthy();
  replace("Duration (mm:ss or minutes, optional)", "40");
  expect(button("Save as routine").disabled).toBe(true); // a routine is its exercises
  fireEvent.click(button("Log workout"));
  fireEvent.click(button("Done"));
  await waitFor(() => expect(save).toHaveBeenCalledOnce());
  expect(save.mock.calls[0][1]).toMatchObject({ activity_type: "yoga", duration_min: 40, exercises: [] });
});

it("a strength workout or a routine still needs an exercise with a set", () => {
  editor({ initialActivity: "strength_training" });
  replace("Duration (mm:ss or minutes, optional)", "40");
  expect(button("Log workout").disabled).toBe(true);
  expect(screen.getByText("Add an exercise with at least one set.")).toBeTruthy();
  cleanup();
  editor({ routineEdit: { id: "r", name: "Flow", activity_type: "yoga", exercises: [] } as never });
  expect(button("Update routine").disabled).toBe(true);
  expect(screen.getByText("Add an exercise with at least one set.")).toBeTruthy();
});

it("edits a workout whose only duration is its recorded start and end", async () => {
  const update = vi.spyOn(api, "updateWorkout").mockResolvedValue({} as never);
  const span = { started_at: "2026-10-01T08:00:00Z", ended_at: "2026-10-01T08:40:00Z" };
  editor({ session: { id: "s", performed_on: "2026-10-01", activity_type: "yoga", exercises: [], ...span } as never });
  fireEvent.click(button("Save changes"));
  await waitFor(() => expect(update).toHaveBeenCalledOnce());
  expect(update.mock.calls[0][2]).toMatchObject(span);
});

it("a duration typed on an edit replaces the recorded clock, and an untouched one changes nothing", async () => {
  const update = vi.spyOn(api, "updateWorkout").mockResolvedValue({} as never);
  const session = { id: "s", performed_on: "2026-10-01", activity_type: "yoga", exercises: [], source: "manual", duration_min: null,
    started_at: "2026-10-01T18:00:00Z", ended_at: "2026-10-02T17:00:00Z" };
  const saved = async () => {
    fireEvent.click(button("Save changes"));
    await waitFor(() => expect(update).toHaveBeenCalledOnce());
    const body = update.mock.calls[0][2] as typeof session;
    cleanup(); update.mockClear();
    return body;
  };
  editor({ session: session as never });
  expect((screen.getByLabelText("Duration (mm:ss or minutes, optional)") as HTMLInputElement).value).toBe("1380:00");
  replace("Class name", "Flow");
  expect(await saved()).toMatchObject({ title: "Flow", started_at: session.started_at, ended_at: session.ended_at, duration_min: null });

  editor({ session: session as never });
  replace("Duration (mm:ss or minutes, optional)", "45");
  const body = await saved();
  expect(body).toMatchObject({ started_at: session.started_at, ended_at: "2026-10-01T18:45:00.000Z", duration_min: 45 });
  expect(sessionDurationSeconds({ ...session, ...body } as never)).toBe(45 * 60);
  // A cleared field is no correction: the recorded clock stays.
  editor({ session: session as never });
  replace("Duration (mm:ss or minutes, optional)", "");
  expect(await saved()).toMatchObject({ ended_at: session.ended_at });
  // A route's moving time always wins, so no duration is offered beside it.
  for (const moving_seconds of [1800, 0]) {
    editor({ session: { ...session, moving_seconds } as never });
    expect(screen.queryByLabelText("Duration (mm:ss or minutes, optional)")).toBeNull();
    expect(button("Save changes").disabled).toBe(false);
    cleanup();
  }
});

it("keeps a length corrected elsewhere while the edit was open", async () => {
  const update = vi.spyOn(api, "updateWorkout").mockResolvedValue({} as never);
  const session = { id: "s", performed_on: "2026-10-01", activity_type: "yoga", exercises: [], source: "manual", duration_min: null as number | null,
    started_at: "2026-10-01T18:00:00Z", ended_at: "2026-10-02T17:00:00Z" };
  const corrected: typeof session = { ...session, ended_at: "2026-10-01T18:45:00Z", duration_min: 45 };
  let refetched!: () => void;
  function Host() {
    const [current, setCurrent] = useState(session);
    refetched = () => setCurrent(corrected);
    return <AddWorkoutDialog familyId="f" memberId="m" loggedOn="2026-10-01" open session={current as never} />;
  }
  mount(<Host />);
  act(refetched);
  replace("Class name", "Flow");
  fireEvent.click(button("Save changes"));
  await waitFor(() => expect(update).toHaveBeenCalledOnce());
  expect(update.mock.calls[0][2]).toMatchObject({ title: "Flow", ended_at: corrected.ended_at, duration_min: 45 });
});

it("asks for the real length when a live clock ran on overnight", async () => {
  const save = vi.spyOn(api, "logWorkout").mockResolvedValue({} as never);
  editor({ live: true, initialActivity: "yoga" });
  const draft = loadWorkoutDraft()!;
  cleanup();
  vi.setSystemTime(Date.now() + 23 * 3600_000);
  editor({ live: true, draft });
  fireEvent.click(button("Finish workout"));
  expect(screen.getByText("The clock ran for 23h 0m. How long was the workout?")).toBeTruthy();
  expect(button("Done").disabled).toBe(true);
  replace("Workout length (h:mm or minutes)", "24:00:00");
  expect(screen.getByRole("alert").textContent).toBe("Enter a time no longer than the clock ran, such as 45 or 1:15.");
  expect(button("Done").disabled).toBe(true);
  replace("Workout length (h:mm or minutes)", "40");
  fireEvent.click(button("Done"));
  await waitFor(() => expect(save).toHaveBeenCalledOnce());
  expect(save.mock.calls[0][1]).toMatchObject({ started_at: "2026-10-19T08:05:00.000Z", ended_at: "2026-10-19T08:45:00.000Z" });
});

it("does not save the clock when the computer slept with the summary open", () => {
  const save = vi.spyOn(api, "logWorkout").mockResolvedValue({} as never);
  editor({ live: true, initialActivity: "yoga" });
  const draft = loadWorkoutDraft()!;
  cleanup();
  vi.setSystemTime(Date.now() + 40 * 60_000);
  editor({ live: true, draft });
  fireEvent.click(button("Finish workout"));
  vi.setSystemTime(Date.now() + 9 * 3600_000);
  fireEvent.click(button("Done"));
  expect(save).not.toHaveBeenCalled();
  expect(screen.getByText("The clock ran for 9h 40m. How long was the workout?")).toBeTruthy();
});

function resumeYogaAfter(minutes: number) {
  editor({ live: true, initialActivity: "yoga" });
  const draft = loadWorkoutDraft()!;
  cleanup();
  vi.setSystemTime(Date.now() + minutes * 60_000);
  editor({ live: true, draft });
}

it("a live workout corrected after a refusal keeps when it was first finished", async () => {
  const save = vi.spyOn(api, "logWorkout").mockRejectedValue(new ApiError(422, "Check value", undefined, true));
  resumeYogaAfter(40);
  const finished = new Date().toISOString();
  fireEvent.click(button("Finish workout"));
  fireEvent.click(button("Done"));
  await waitFor(() => expect(loadWorkoutDraft()?.finishedAtMs).toBe(Date.parse(finished)));
  const draft = loadWorkoutDraft()!;
  cleanup();
  vi.setSystemTime(Date.now() + 9 * 3600_000);
  editor({ live: true, draft });
  replace("Class name", "Flow");
  // A lost answer to the corrected save does not move the end either.
  save.mockRejectedValueOnce(new NetworkError()).mockResolvedValue({} as never);
  fireEvent.click(button("Finish workout"));
  fireEvent.click(button("Done"));
  await screen.findByRole("button", { name: "Retry" });
  expect(loadWorkoutDraft()?.finishedAtMs).toBe(Date.parse(finished));
  expect(save.mock.calls[1][1]).toMatchObject({ title: "Flow", ended_at: finished });
});

it("a live workout refused for now keeps when it was first finished", async () => {
  vi.spyOn(api, "logWorkout").mockRejectedValue(new ApiError(429, "Too many requests", undefined, true));
  resumeYogaAfter(40);
  const finished = Date.now();
  fireEvent.click(button("Finish workout"));
  fireEvent.click(button("Done"));
  await waitFor(() => expect(loadWorkoutDraft()?.finishedAtMs).toBe(finished));
  // Closing asks nothing and keeps the draft to resume.
  fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
  expect(screen.queryByText("Discard this workout?")).toBeNull();
  expect(screen.queryByRole("button", { name: "Leave form" })).toBeNull();
  expect(loadWorkoutDraft()?.activity).toBe("yoga");
});

it("a live workout whose first save got no answer ends when it is finished again", async () => {
  vi.spyOn(api, "logWorkout").mockRejectedValue(new NetworkError());
  resumeYogaAfter(40);
  fireEvent.click(button("Finish workout"));
  fireEvent.click(button("Done"));
  await screen.findByRole("button", { name: "Retry" });
  expect(loadWorkoutDraft()!.finishedAtMs).toBeNull();
});

it("protects a live workout that only has its clock, and resumes it", () => {
  editor({ live: true, initialActivity: "yoga" });
  const draft = loadWorkoutDraft()!;
  expect(draft).toMatchObject({ activity: "yoga", exercises: [] });
  fireEvent.click(button("Cancel"));
  expect(screen.getByText("Discard this workout?")).toBeTruthy();
  cleanup();
  vi.setSystemTime(Date.now() + 40 * 60_000);
  const onOpenChange = vi.fn();
  editor({ live: true, draft, onOpenChange });
  expect(button("Finish workout").disabled).toBe(false);
  fireEvent.change(screen.getByLabelText("Type"), { target: { value: "strength_training" } });
  expect(loadWorkoutDraft()).toMatchObject({ activity: "strength_training", startedAtMs: draft.startedAtMs });
  fireEvent.click(button("Cancel"));
  fireEvent.click(button("Discard workout"));
  expect(loadWorkoutDraft()).toBeNull();
  expect(onOpenChange).toHaveBeenCalledWith(false);
});

it.each([
  ["f", ["Finish or discard the workout in progress first."]],
  ["g", [
    "You have an unfinished workout in another family. Switch to that family to finish it.",
    { action: { label: "Discard it", onClick: expect.any(Function) }, duration: 10_000 },
  ]],
])("does not start a live workout in family %s while an unfinished one is waiting", (family, notice) => {
  const info = vi.spyOn(toast, "info");
  workout(true);
  const crashed = loadWorkoutDraft();
  expect(crashed?.exercises).toHaveLength(2);
  cleanup();
  mount(<AddWorkoutDialog familyId={family} memberId="m" loggedOn="2026-10-01" live initialActivity="yoga"
    trigger={<button type="button">Start workout</button>} />);
  fireEvent.click(button("Start workout"));
  expect(info).toHaveBeenCalledWith(...notice);
  expect(screen.queryByRole("button", { name: "Finish workout" })).toBeNull();
  expect(loadWorkoutDraft()).toEqual(crashed);
});

it("removing the last exercise keeps the live workout and asks before discarding it", () => {
  editor({
    live: true,
    initialActivity: "strength_training",
    initialExercises: [{ name: "Row", measurement_type: "weight_reps", sets: [emptySet()] }] as WorkoutExercise[],
  });
  fireEvent.click(button("Remove exercise"));
  expect(loadWorkoutDraft()).toMatchObject({ exercises: [] });
  fireEvent.click(button("Cancel"));
  expect(screen.getByText("Discard this workout?")).toBeTruthy();
  fireEvent.click(button("Discard workout"));
  expect(loadWorkoutDraft()).toBeNull();
});

it("the start button goes back to a minimized workout instead of starting over", () => {
  mount(<AddWorkoutDialog familyId="f" memberId="m" loggedOn="2026-10-01" live initialActivity="yoga"
    trigger={<button type="button">Start workout</button>} />);
  fireEvent.click(button("Start workout"));
  const draft = loadWorkoutDraft()!;
  fireEvent.click(button("Minimize workout"));
  vi.setSystemTime(Date.now() + 40 * 60_000);
  fireEvent.click(button("Start workout"));
  expect(button("Finish workout")).toBeTruthy();
  expect(loadWorkoutDraft()!.startedAtMs).toBe(draft.startedAtMs);
});

it("a minimized workout stays with the person and day it was started for", async () => {
  const save = vi.spyOn(api, "logWorkout").mockResolvedValue({} as never);
  const info = vi.spyOn(toast, "info");
  const trigger = <button type="button">Start workout</button>;
  // The page's person and day pickers, which stay in reach of a minimized workout.
  function Page() {
    const [[person, day], move] = useState(["m", "2026-10-01"]);
    return <>
      <button type="button" onClick={() => move(["other", "2026-09-30"])}>Move</button>
      <AddWorkoutDialog familyId="f" memberId={person} loggedOn={day} live initialActivity="yoga"
        weekMinutes={200} weekMinutesTarget={150} trigger={trigger} />
    </>;
  }
  mount(<Page />);
  fireEvent.click(button("Start workout"));
  const started = loadWorkoutDraft()!;
  fireEvent.click(button("Minimize workout"));
  vi.setSystemTime(Date.now() + 40 * 60_000);
  fireEvent.click(button("Move"));
  fireEvent.click(button("Start workout")); // the other person's page does not open this workout
  expect(info).toHaveBeenCalledWith("Finish or discard the workout in progress first.");
  expect(screen.queryByRole("button", { name: "Finish workout" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: /Reopen workout in progress/ }));
  expect(loadWorkoutDraft()).toMatchObject({ memberId: "m", loggedOn: "2026-10-01", startedAtMs: started.startedAtMs });
  await waitFor(() => expect(button("Finish workout").disabled).toBe(false), { timeout: 2000 });
  fireEvent.click(button("Finish workout"));
  expect(screen.queryByText(/200/)).toBeNull(); // the week's minutes on the page are someone else's
  fireEvent.click(button("Done"));
  await waitFor(() => expect(save).toHaveBeenCalledOnce());
  expect(save.mock.calls[0][1]).toMatchObject({ member_id: "m", performed_on: "2026-10-01" });
});

it("does not start a second live workout beside a running one", () => {
  const info = vi.spyOn(toast, "info");
  const start = (name: string) => <AddWorkoutDialog familyId="f" memberId="m" loggedOn="2026-10-01" live
    initialActivity="yoga" trigger={<button type="button">{name}</button>} />;
  mount(<>{start("First")}{start("Second")}</>);
  fireEvent.click(button("First"));
  fireEvent.click(button("Minimize workout"));
  fireEvent.click(button("Second"));
  expect(info).toHaveBeenCalledWith("Finish or discard the workout in progress first.");
  expect(screen.queryByRole("button", { name: "Finish workout" })).toBeNull();
});

it("offers to discard another family's unfinished workout, never one still running", () => {
  const info = vi.spyOn(toast, "info");
  workout(true);
  cleanup();
  mount(<AddWorkoutDialog familyId="g" memberId="m" loggedOn="2026-10-01" live trigger={<button type="button">Start workout</button>} />);
  fireEvent.click(button("Start workout"));
  const discard = (info.mock.lastCall![1]!.action as { onClick: (e: never) => void }).onClick;
  setLiveWorkoutOpen(true); // resumed since the notice appeared
  discard({} as never);
  expect(loadWorkoutDraft()).not.toBeNull();
  fireEvent.click(button("Start workout"));
  expect(info).toHaveBeenLastCalledWith("Finish or discard the workout in progress first.");
  setLiveWorkoutOpen(false);
  discard({} as never);
  expect(loadWorkoutDraft()).toBeNull();
});

it("closing a refused past workout asks before it is lost", async () => {
  vi.spyOn(api, "logWorkout").mockRejectedValue(new ApiError(429, "Too many requests", undefined, true));
  const exercises = [{ id: "ex", name: "Synthetic lift", measurement_type: "weight_reps", sets: [{ ...emptySet(), weight: 20, reps: 6 }], rest_seconds: 60 }] as WorkoutExercise[];
  mount(<AddWorkoutDialog familyId="f" memberId="m" loggedOn="2026-10-01" initialExercises={exercises} trigger={<button>Open</button>} />, [
    [["exercise-catalog", "f", "", null], []], [["routines", "f"], []], [["workouts", "f", "m"], []],
  ]);
  fireEvent.click(button("Open"));
  replace("kg", "62");
  fireEvent.click(button("Log workout"));
  fireEvent.click(button("Done"));
  await screen.findByRole("button", { name: "Retry" });
  fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
  fireEvent.click(await screen.findByRole("button", { name: "Keep training" }));
  expect(screen.getByRole("button", { name: "Retry" })).toBeTruthy();
  fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
  fireEvent.click(await screen.findByRole("button", { name: "Discard workout" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  fireEvent.click(button("Open"));
  expect((screen.getByLabelText("kg") as HTMLInputElement).value).toBe("20");
});
