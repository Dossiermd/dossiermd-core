import { fireEvent, screen, within } from "@testing-library/react";
import { Toaster } from "sonner";
import { vi } from "vitest";
import { AddFoodDialog } from "@/components/AddFoodDialog";
import { AddWorkoutDialog } from "@/components/AddWorkoutDialog";
import { GettingStartedWizard } from "@/components/GettingStartedWizard";
import { UploadCollectionDialog } from "@/components/UploadCollectionDialog";
import { UploadDocumentDialog } from "@/components/UploadDocumentDialog";
import { VoiceAssistantDialog } from "@/components/VoiceAssistantDialog";
import { ExercisePage } from "@/pages/ExercisePage";
import { ReportsPage } from "@/pages/ReportsPage";
import { SleepPage } from "@/pages/SleepPage";
import type { WorkoutExercise, WorkoutRoutine, WorkoutSession } from "@/lib/types";
import {
  click, createRenderedCase, familyPath, fictionalMember, fictionalOther, input,
} from "./createRetrySupport";
import type { CreateRetryCase } from "./createRetryCases";

const group = "exercise_uploads" as const;
const day = "2026-10-16";
const exercise: WorkoutExercise = {
  catalog_item_id: null, name: "Fictional squat", measurement_type: "weight_reps",
  superset_group: null, rest_seconds: 90, note: "Fictional café 🌱",
  sets: [{ set_type: "working", completed: true, weight: 30, reps: 8, distance_m: null,
    duration_seconds: null, rpe: null, rir: null, note: null }],
};
const routine: WorkoutRoutine = {
  id: "routine-1", name: "Fictional routine", activity_type: "strength_training",
  member_id: "m1", notes: "Fictional café 🌱", exercises: [exercise], shared: true,
};
const workout: WorkoutSession = {
  id: "workout-1", member_id: "m1", performed_on: day, activity_type: "strength_training",
  status: "completed", started_at: null, ended_at: null, source: "manual", position: 0,
  title: "Fictional workout", notes: "Fictional café 🌱", exercises: [exercise], has_route: false,
};
const exerciseReads = {
  [`${familyPath}/exercise-catalog`]: [],
  [`${familyPath}/assessments`]: [],
  [`${familyPath}/workout-sessions`]: [],
  [`${familyPath}/workout-routines`]: [routine],
  [`${familyPath}/workout-plans`]: [],
  "/api/units/f1/connections": [],
  [`${familyPath}/workout-goal`]: { member_id: "m1", weekly_sessions_target: 3,
    weekly_active_minutes_target: 150, weekly_sets_target: null, weekly_distance_m_target: null,
    max_hr_override: null, resting_hr: null },
};
const uploadReads = {
  [`${familyPath}/import-runs`]: { runs: [], limits: { max_upload_mb: 20 } },
  [`${familyPath}/documents`]: [],
  [`${familyPath}/collections`]: [],
};
const file = () => new File([new Uint8Array([1, 2, 3, 195, 169])], "fictional-café.txt", { type: "text/plain" });
const documentResult = () => [{ id: "saved-document", filename: "fictional-café.txt", member_id: "m1",
  document_type: "letter", scan_status: "clean", exclude_from_processing: false }];
const selectFile = (label: string | RegExp, files: File[]) => {
  fireEvent.change(screen.getByLabelText(label, { selector: "input" }), { target: { files } });
};
const fileDraft = (label: string | RegExp) => Array.from(
  (screen.getByLabelText(label, { selector: "input" }) as HTMLInputElement).files ?? [],
).map((f) => ({ name: f.name, type: f.type, size: f.size }));

function workoutCase(kind: "custom" | "workout" | "routine" | "replace"): CreateRetryCase {
  const operation = kind === "custom" ? "createCustomExercise:1" : kind === "workout" ? "logWorkout:1"
    : kind === "routine" ? "createRoutine:1" : "createRoutine:2";
  return createRenderedCase({
    id: `web:web/src/components/AddWorkoutDialog.tsx:AddWorkoutDialog:${operation}`, group,
    path: `${familyPath}/${kind === "custom" ? "exercise-catalog" : kind === "workout" ? "workout-sessions" : "workout-routines"}`,
    fullReplay: kind !== "workout",
    reads: exerciseReads,
    responses: { [`DELETE ${familyPath}/workout-routines/routine-1`]: null },
    result: (body) => ({ id: "saved-workout-resource", ...body as object }),
    view: (changed) => <AddWorkoutDialog familyId="f1" memberId="m1" loggedOn={day} open
      initialExercises={kind === "custom" ? [] : [exercise]}
      initialTitle={changed ? "Changed external suggestion" : "Fictional workout"}
      routineEdit={kind === "replace" ? routine : undefined} />,
    async fill() {
      if (kind === "custom") {
        await screen.findByLabelText("Search exercises to add");
        input("Search exercises to add", "Fictional new lift");
        await click(/Add “Fictional new lift” as a custom exercise/);
        input("Primary muscle (optional)", "quadriceps");
      } else {
        await screen.findByLabelText(kind === "replace" ? "Routine name" : "Workout name");
        input(kind === "replace" ? "Routine name" : "Workout name", "Fictional café 🌱");
        if (kind === "workout") await click("Log workout");
      }
    },
    submit: () => click(kind === "custom" ? "Add" : kind === "workout" ? "Done"
      : kind === "routine" ? "Save as routine" : "Update routine"),
  });
}

const template = { id: "template-1", name: "Fictional report", member_id: "m1",
  member_name: "Fictional person", sections: ["records"], window_days: 30, selection_policy_version: "doctor-v1" };
const reportReads = {
  [`${familyPath}/report-templates`]: [template],
  [`${familyPath}/report-schedules`]: [],
  [`${familyPath}/care-providers`]: [],
  [`${familyPath}/members/m1/report`]: {
    generated_at: "2026-10-16T12:00:00Z", member_name: "Fictional person", sections: [],
    profile: fictionalMember, records: [], supplements: [], measurements: [], immunizations: [],
  },
};

const waterAction = {
  kind: "water", confidence: 0.9, summary: "Fictional water", member_id: "m1",
  member_name: "Fictional person", candidates: [], journal_tags: [], food_items: [],
  metric_type: "other", custom_metric: "hydration", value: 500, unit: "ml",
};
const night = { id: "sleep-1", member_id: "m1", night_of: day, sleep_start: null,
  sleep_end: null, duration_min: 480, quality: 4, awakenings: 1, nocturia: 0,
  latency_min: 10, journal: "Fictional café 🌱", tz_offset_min: 60, stages: [], source: "manual",
  // A reported total: a basis-less legacy total offers no Undo.
  duration_basis: "reported" };

// Each entry drives its real host and real API serialization. The target POST commits in the
// shared fetch fixture before the response disappears; domain adoption remains deliberately RED.
export const createRetryExerciseCases: CreateRetryCase[] = [
  workoutCase("custom"), workoutCase("workout"), workoutCase("routine"), workoutCase("replace"),
  createRenderedCase({
    id: "web:web/src/pages/ExercisePage.tsx:ImportRouteButton:importWorkoutRoute:1", group,
    path: `${familyPath}/workout-sessions/import`, reads: exerciseReads,
    view: () => <ExercisePage view="cardio" />, route: "/exercise/cardio?member=m1",
    async fill() { await screen.findByLabelText("Import route file"); },
    async submit() { selectFile("Import route file", [new File([
      '<?xml version="1.0"?><gpx version="1.1"><trk><trkseg><trkpt lat="51.5" lon="-0.1"><time>2026-10-16T10:00:00Z</time></trkpt><trkpt lat="51.501" lon="-0.101"><time>2026-10-16T10:01:00Z</time></trkpt></trkseg></trk></gpx>',
    ], "fictional-route.gpx", { type: "application/gpx+xml" })]); },
    draft: () => screen.getByLabelText("Import route file").getAttribute("accept"),
    result: () => ({ ...workout, id: "saved-route", activity_type: "running", has_route: true }),
  }),
  createRenderedCase({
    id: "web:web/src/pages/ExercisePage.tsx:ExercisePage:copyRoutine:1", group,
    path: "/api/connections/connection-1/copy-routine",
    reads: { ...exerciseReads, "/api/units/f1/connections": [{ id: "connection-1", status: "accepted", other_family_name: "Fictional relatives" }],
      "/api/connections/connection-1/shared-routines": [routine] },
    view: () => <ExercisePage />, route: "/exercise?member=m1",
    async fill() { await screen.findByRole("button", { name: "Copy" }); },
    submit: () => click("Copy"),
    draft: () => screen.getByText("Fictional relatives").textContent,
    result: () => ({ ...routine, id: "saved-copy" }),
  }),
  createRenderedCase({
    id: "web:web/src/pages/ExercisePage.tsx:ExercisePage:createPlan:1", group,
    path: `${familyPath}/workout-plans`, reads: exerciseReads,
    view: () => <ExercisePage />, route: "/exercise?member=m1",
    async fill() {
      await click("New plan");
      fireEvent.change(screen.getByPlaceholderText("Plan name (e.g. PPL)"), { target: { value: "Fictional café 🌱" } });
      fireEvent.change(screen.getByPlaceholderText("Notes (optional)"), { target: { value: "Fictional plan note" } });
      fireEvent.change(within(screen.getByRole("dialog")).getByRole("combobox"), { target: { value: routine.id } });
    },
    submit: () => click("Create plan"),
  }),
  createRenderedCase({
    id: "web:web/src/pages/ExercisePage.tsx:ExercisePage:logWorkout:1", group,
    path: `${familyPath}/workout-sessions`,
    fullReplay: false,
    reads: { ...exerciseReads, [`${familyPath}/workout-sessions`]: [workout] },
    responses: { [`DELETE ${familyPath}/workout-sessions/workout-1`]: null },
    view: () => <><ExercisePage /><Toaster /></>, route: "/exercise?member=m1",
    async fill() {
      await click("Delete workout");
      await click("Delete");
      await screen.findByRole("button", { name: "Undo" });
    },
    submit: () => click("Undo"),
    draft: () => screen.getAllByText("Fictional workout")[0].textContent,
    result: () => ({ ...workout, id: "saved-restored-workout" }),
  }),
  createRenderedCase({
    id: "web:web/src/components/UploadCollectionDialog.tsx:UploadCollectionDialog:uploadCollection:1", group,
    path: `${familyPath}/collections`, reads: uploadReads,
    view: (changed) => <UploadCollectionDialog familyId="f1" open members={[fictionalMember,
      { ...fictionalOther, display_name: changed ? "Changed external suggestion" : fictionalOther.display_name }]} />,
    async fill() {
      await screen.findByLabelText("…or files / a .zip");
      selectFile("…or files / a .zip", [file(), new File([new Uint8Array([4, 5, 6])], "fictional-second.txt", { type: "text/plain" })]);
      input("Study name", "Fictional café 🌱");
    },
    submit: () => click("Upload 2 file(s)"),
    result: () => ({ id: "saved-collection", name: "Fictional café 🌱", documents: documentResult(), document_count: 2 }),
    draft: () => ({ name: (screen.getByLabelText("Study name") as HTMLInputElement).value, files: fileDraft("…or files / a .zip") }),
  }),
  createRenderedCase({
    id: "web:web/src/components/UploadDocumentDialog.tsx:UploadDocumentDialog:uploadDocument:1", group,
    path: `${familyPath}/documents`, reads: uploadReads, result: documentResult,
    view: (changed) => <UploadDocumentDialog familyId="f1" members={[fictionalMember]} open
      defaultType={changed ? "imaging" : "letter"} />,
    async fill() { await screen.findByLabelText("File"); selectFile("File", [file()]); },
    async submit() {
      // jsdom's file input validity does not follow a synthetic FileList selection.
      // Submit the real form event after supplying the actual File to its DOM input.
      fireEvent.submit(screen.getByRole("button", { name: "Upload" }).closest("form")!);
    },
    draft: () => fileDraft("File"),
  }),
  createRenderedCase({
    id: "web:web/src/components/AddFoodDialog.tsx:EstimateTab:uploadMealPhoto:1", group,
    path: `${familyPath}/meal-photos`,
    reads: { "/api/feature-flags": { food_estimate_photo: true }, [`${familyPath}/food-catalog`]: [],
      [`${familyPath}/meal-presets`]: [], [`${familyPath}/food-entries`]: [],
      [`${familyPath}/food-estimate/status`]: { photo: true, description: true, provider_host: null } },
    flags: { food_estimate_photo: true },
    responses: { [`POST ${familyPath}/food-estimate`]: { items: [], ai_disclosure: "" } },
    view: (changed) => <AddFoodDialog familyId="f1" memberId="m1" loggedOn={day}
      defaultMeal={changed ? "dinner" : "lunch"} />,
    beforeMount() {
      // jsdom has no image decoder/canvas encoder. Keep the production resize + multipart path;
      // supply only the browser codec output that a real canvas returns.
      vi.stubGlobal("createImageBitmap", vi.fn(async () => ({ width: 2, height: 2, close() {} })));
      vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({ drawImage() {} } as unknown as CanvasRenderingContext2D);
      vi.spyOn(HTMLCanvasElement.prototype, "toBlob").mockImplementation((callback) => callback(new Blob([new Uint8Array([255, 216, 255, 217])], { type: "image/jpeg" })));
    },
    async fill() {
      await click("Add food");
      fireEvent.mouseDown(screen.getByRole("tab", { name: "Estimate" }), { button: 0, ctrlKey: false });
      fireEvent.click(screen.getByRole("tab", { name: "Estimate" }));
      await screen.findByLabelText("Photograph your meal", { selector: "input" });
      input("Describe what you ate", "Fictional café 🌱");
    },
    async submit() { selectFile("Photograph your meal", [new File([new Uint8Array([255, 216, 255, 217])], "fictional-meal.jpg", { type: "image/jpeg" })]); },
    result: () => ({ id: "saved-photo", member_id: "m1", logged_on: day, meal: "lunch" }),
  }),
  createRenderedCase({
    id: "web:web/src/components/VoiceAssistantDialog.tsx:VoiceAssistantDialog:applyVoiceBatch:1", group,
    path: `${familyPath}/voice-intent/apply-batch`,
    status: 200,
    reads: { "/api/voice/status": false, [`${familyPath}/supplements`]: [] },
    responses: { [`POST ${familyPath}/voice-intent`]: { ...waterAction, transcript: "500 ml of water", tier: "grammar", actions: [waterAction] } },
    view: () => <VoiceAssistantDialog open onOpenChange={() => {}} />,
    async fill() {
      await screen.findByLabelText("Type your entry");
      input("Type your entry", "500 ml of water");
      await click("Continue");
      await screen.findByRole("button", { name: "Confirm & save" });
    },
    submit: () => click("Confirm & save"),
    result: () => ({ results: [{ kind: "water", resource: "measurements", created_id: "saved-water", created_ids: ["saved-water"], summary: "Water logged" }], idempotent_replay: false }),
    replayResult: () => ({ results: [], idempotent_replay: true }),
  }),
  createRenderedCase({
    id: "web:web/src/pages/ReportsPage.tsx:SaveTemplateDialog:createReportTemplate:1", group,
    path: `${familyPath}/report-templates`, reads: reportReads,
    view: () => <ReportsPage />, route: "/reports?member=m1",
    async fill() { await click("Save as template"); input("Name", "Fictional café 🌱"); },
    submit: () => click("Save"), result: (body) => ({ ...template, ...body as object, id: "saved-template" }),
  }),
  createRenderedCase({
    id: "web:web/src/pages/ReportsPage.tsx:ScheduleDialog:createReportSchedule:1", group,
    path: `${familyPath}/report-schedules`, reads: reportReads,
    view: () => <ReportsPage />, route: "/reports?member=m1",
    async fill() { await click("Schedule Fictional report by email"); input("Send to", "fictional@example.test"); input("Cadence", "weekly"); },
    submit: () => click("Schedule"),
    result: () => ({ id: "saved-schedule", template_id: template.id, template_name: template.name,
      member_id: "m1", recipient_email: "fictional@example.test", cadence: "weekly", active: true,
      created_at: "2026-10-16T12:00:00Z", next_run_at: "2026-10-23T12:00:00Z", last_run_at: null,
      last_status: "", password_set: true, password: "fictional-password" }),
    replayResult: (saved) => ({ ...saved as object, password: "fictional-reissued-password" }),
  }),
  createRenderedCase({
    id: "web:web/src/components/GettingStartedWizard.tsx:DocumentForm:uploadDocument:1", group,
    path: `${familyPath}/documents`, reads: uploadReads, result: documentResult,
    // The final tick uploads the chosen file, then records the walkthrough as done on /me.
    responses: { "PATCH /api/me": {} },
    view: () => <GettingStartedWizard open onOpenChange={() => {}} />,
    async fill() {
      await click("Get started");
      for (let step = 0; step < 4; step++) await click(/^(Next|Skip step)$/);
      await screen.findByLabelText("File");
      selectFile("File", [file()]);
    },
    submit: () => click("Upload and continue"), draft: () => fileDraft("File"),
  }),
  createRenderedCase({
    id: "web:web/src/pages/SleepPage.tsx:SleepPage:createSleep:1", group: "tracking",
    path: `${familyPath}/sleep-entries`,
    fullReplay: false,
    reads: { [`${familyPath}/sleep-entries`]: [night], "/api/feature-flags": {},
      [`${familyPath}/supplements`]: [], [`${familyPath}/supplement-intakes`]: [],
      [`${familyPath}/doses`]: [], [`${familyPath}/episodes`]: [] },
    responses: { [`DELETE ${familyPath}/sleep-entries/sleep-1`]: null },
    view: () => <><SleepPage /><Toaster /></>, route: "/sleep?member=m1",
    async fill() {
      await click(/^Delete the night of /);
      await click("Delete");
      await screen.findByRole("button", { name: "Undo" });
    },
    submit: () => click("Undo"),
    draft: () => screen.getByText("Fictional café 🌱").textContent,
    result: () => ({ ...night, id: "saved-night" }),
  }),
];
