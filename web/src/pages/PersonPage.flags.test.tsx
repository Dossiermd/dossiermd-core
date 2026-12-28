import { act, screen, waitFor } from "@testing-library/react";
import { beforeEach, afterEach, expect, it, vi } from "vitest";
import { api, sessionEpoch } from "@/lib/api";
import { deferred, memberFixture, cleanupFlagHarness, renderFlagHarness } from "@/test/featureFlagHarness";
import { PersonPage } from "./PersonPage";
import { historyPageOf } from "@/lib/historyPage";
const none = vi.hoisted(() => () => null);
vi.mock("@/components/AddRecordDialog", () => ({ AddRecordDialog: none }));
vi.mock("@/components/CaregiverCard", () => ({ CaregiverCard: none }));
vi.mock("@/components/TreatmentsCard", () => ({ TreatmentsCard: none }));
vi.mock("@/components/EmergencyCard", () => ({ EmergencyCard: none }));
vi.mock("@/components/GlucoseAnalyticsCard", () => ({ GlucoseAnalyticsCard: none }));
vi.mock("@/components/IntakeCard", () => ({ IntakeCard: none }));
vi.mock("@/components/EditPhotoButton", () => ({ EditPhotoButton: none }));
vi.mock("@/components/BiologicalAgeCard", () => ({ BiologicalAgeCard: none }));
vi.mock("@/components/LabResultsCard", () => ({ LabResultsCard: none }));
vi.mock("@/components/DosesCard", () => ({ DosesCard: none }));
vi.mock("@/components/AssessmentsCard", () => ({ AssessmentsCard: none }));
vi.mock("@/components/MeasurementSparklines", () => ({ MeasurementSparklines: none }));
vi.mock("@/components/MemberAvatar", () => ({ MemberAvatar: none }));
vi.mock("@/components/MoveOutDialog", () => ({ MoveOutDialog: none }));
vi.mock("@/components/NutrientsCard", () => ({ NutrientsCard: none }));
vi.mock("@/components/NutritionCard", () => ({ NutritionCard: none }));
vi.mock("@/components/ExerciseCard", () => ({ ExerciseCard: none }));
vi.mock("@/components/PersonTimeline", () => ({ PersonTimeline: none }));
vi.mock("@/components/RecordDetailDialog", () => ({ RecordDetailDialog: none }));
vi.mock("@/components/RelationshipsCard", () => ({ RelationshipsCard: none }));
vi.mock("@/components/SleepCard", () => ({ SleepCard: none }));
vi.mock("@/components/SocialHistoryCard", () => ({ SocialHistoryCard: none }));
vi.mock("@/components/CycleCard", () => ({ CycleCard: none }));
vi.mock("@/components/GraduateDialog", () => ({ GraduateDialog: none }));
vi.mock("@/components/UploadDocumentDialog", () => ({ UploadDocumentDialog: none }));
beforeEach(() => {
  vi.spyOn(api, "getMember").mockResolvedValue(memberFixture);
  vi.spyOn(api, "listMembers").mockResolvedValue([memberFixture]);
  for (const method of ["listRecords", "listDocuments", "listCollections", "hereditaryRisk", "listGeneticVariants", "listMeasurements", "listMetricRanges", "listSupplements"] as const) vi.spyOn(api, method).mockResolvedValue([]);
  vi.spyOn(api, "getMeasurementIndex").mockResolvedValue({ complete: true, readings: [] });
  vi.spyOn(api, "familyHistory").mockResolvedValue({entries: []});
  vi.spyOn(api, "unitUsage").mockResolvedValue({members: 1, users: 1, member_seats: null, user_seats: null} as never);
});
afterEach(cleanupFlagHarness);
it.each(["pending", "error", "off", "hidden", "enabled"])("Person clinical reads respect %s", async state => {
  const pending = deferred<Record<string, boolean>>();
  vi.spyOn(api, "featureFlags").mockReturnValue(pending.promise);
  const h = renderFlagHarness(<PersonPage />, { domains: true, path: "/people/member-a", route: "/people/:memberId", hidden: state === "hidden" ? ["genetics", "documents", "family_history"] : [] });
  await act(async () => {
    if (state === "error") pending.reject(new Error("unavailable"));
    else if (state !== "pending") pending.resolve({genetics: state !== "off", documents: state !== "off", family_history: state !== "off"});
  });
  for (const method of ["listDocuments", "listCollections", "hereditaryRisk", "familyHistory"] as const) {
    if (state === "enabled") await waitFor(() => expect(api[method]).toHaveBeenCalled());
    else expect(api[method]).not.toHaveBeenCalled();
  }
  if (state === "pending") expect(api.listRecords).not.toHaveBeenCalled();
  else await waitFor(() => expect(api.listRecords).toHaveBeenCalled());
  if (state !== "enabled") expect(api.listGeneticVariants).not.toHaveBeenCalled();
  else {
    await waitFor(() => expect(api.listGeneticVariants).toHaveBeenCalledTimes(1));
    act(() => h.client.setQueryData(["feature-flags", "user-a", sessionEpoch(), "family-a"], {genetics: false, documents: false, family_history: false}));
    expect(screen.queryByText("Couldn't load genetics information")).toBeNull();
  }
});


it("viewer Person reads genetics without an edit action and drops a held variant after off", async () => {
  vi.spyOn(api, "featureFlags").mockResolvedValue({genetics: true, documents: false, labs: false, family_history: false});
  const held = deferred<Awaited<ReturnType<typeof api.listGeneticVariants>>>();
  vi.mocked(api.listGeneticVariants).mockReturnValue(held.promise);
  const h = renderFlagHarness(<PersonPage />, {domains: true, role: "viewer", path: "/people/member-a", route: "/people/:memberId"});
  await waitFor(() => expect(api.listGeneticVariants).toHaveBeenCalledTimes(1));
  expect(vi.mocked(api.listGeneticVariants).mock.calls[0].slice(0, 2)).toEqual(["family-a", {member_id: "member-a"}]);
  expect(screen.queryByRole("button", {name: "Add variant"})).toBeNull();
  h.rerenderScope({hidden: ["genetics"]});
  await act(async () => held.resolve(historyPageOf([{id: "variant-a", gene: "Retired Person variant"} as never])));
  expect(screen.queryByText("Retired Person variant")).toBeNull();
  expect(h.client.getQueryData(["genetics", "family-a", "member-a"])).toBeUndefined();
});

it.each([
  { hidden: [], shown: true },
  { hidden: ["assessments"], shown: false },
])("keeps Assessments when the flags can't be read, unless the person hid it ($hidden)", async ({ hidden, shown }) => {
  vi.spyOn(api, "featureFlags").mockRejectedValue(new Error("unavailable"));
  renderFlagHarness(<PersonPage />, {domains: true, path: "/people/member-a", route: "/people/:memberId", hidden});
  await waitFor(() => expect(document.getElementById("sleep")).toBeTruthy());
  expect(document.getElementById("assessments") !== null).toBe(shown);
});

it.each(["off", "hidden"])("%s optional sections and nav chips are absent, not permanent loaders", async state => {
  vi.spyOn(api, "featureFlags").mockResolvedValue({documents: state !== "off", labs: state !== "off", family_history: state !== "off", assessments: state !== "off"});
  renderFlagHarness(<PersonPage />, {domains: true, path: "/people/member-a", route: "/people/:memberId",
    hidden: state === "hidden" ? ["documents", "labs", "family_history", "assessments"] : []});
  await waitFor(() => expect(api.listRecords).toHaveBeenCalled());
  expect(screen.queryByText("Hereditary risk")).toBeNull();
  expect(document.getElementById("documents")).toBeNull();
  expect(document.getElementById("labs")).toBeNull();
  expect(document.getElementById("assessments")).toBeNull();
  expect(screen.queryByRole("link", { name: "Assessments" })).toBeNull();
});
