import { afterEach, beforeEach, expect, it, vi } from "vitest";
vi.unmock("@/lib/api");
import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { toast } from "sonner";
import { establishSession } from "@/lib/browserSession.apiTestSupport";
import { createRetryCases, normalizeWriteBody } from "@/test/createRetryCases";
import { formWriteManifest as manifest } from "@/test/formWriteManifest";

vi.mock("@/providers/AuthProvider", async () => ({
  ...await vi.importActual<typeof import("@/providers/AuthProvider")>("@/providers/AuthProvider"),
  useAuth: () => ({ user: { id: "u1", unit_system: "metric", country: "GB", onboarding: { immunizations: "done", welcome: "done", nutrition: "done", measurements: "done", records: "done", supplements: "done", medications: "done", people: "done", hubs: "done" } } }),
}));
vi.unmock("sonner");

beforeEach(async () => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-10-16T12:00:00Z"));
  await establishSession({ access_token: "fictional-access" });
});
afterEach(async () => {
  const fetches = vi.isMockFunction(fetch) ? vi.mocked(fetch).mock.results.filter((r) => r.type === "return").map((r) => r.value) : [];
  const settled = await Promise.allSettled(fetches);
  cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.useRealTimers(); localStorage.clear();
  // An unmounted case's late continuation must neither reach the network nor publish a toast
  // into the next case's Toaster (sonner state is global): fail it fast and let it settle here.
  vi.stubGlobal("fetch", () => Promise.reject(new TypeError("Case ended")));
  await new Promise((resolve) => setTimeout(resolve, 50));
  toast.dismiss();
  expect(settled.filter((r) => r.status === "rejected" && String(r.reason).includes("Unmatched fixture")).map((r) => r.status === "rejected" ? String(r.reason) : "")).toEqual([]);
});

// Dialogs that may close at once over a lost answer, and why.
const CLOSES_AT_ONCE = new Set([
  // Uploads a photo for an estimate: the diary holds nothing yet, and Retry is there on reopening.
  "web:web/src/components/AddFoodDialog.tsx:EstimateTab:uploadMealPhoto:1",
  // The page keeps the attempt, and reopening shows it with its Retry.
  "web:web/src/pages/ReportsPage.tsx:ScheduleDialog:createReportSchedule:1",
]);

for (const site of createRetryCases) it(`${site.group}/${site.id} recovers the committed original`, async () => {
  await site.mount();
  await site.fill();
  const draft = site.submittedDraft();
  site.lossAfterCommit();
  await site.submit();
  expect(site.savedCount()).toBe(1);
  expect((await screen.findByRole("alert")).textContent).toContain("We couldn't confirm whether this was saved. Your details are still here.");
  expect((within(screen.getByRole("alert").parentElement!).getByRole("button", { name: "Retry" }) as HTMLButtonElement).disabled).toBe(false);
  expect(site.submittedDraft()).toEqual(draft);
  const form = screen.queryAllByRole("dialog").pop();
  if (form && !CLOSES_AT_ONCE.has(site.id)) {
    fireEvent.keyDown(form, { key: "Escape" });
    fireEvent.click(await screen.findByRole("button", { name: "Keep editing" }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Leave form" })).toBeNull());
    expect(site.submittedDraft()).toEqual(draft);
  }
  await site.changeLiveContext();
  await site.retry();
  expect(site.wire()).toHaveLength(2);
  const [first, second] = site.wire();
  expect(first.key).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
  expect(second).toEqual(first);
  expect(site.savedCount()).toBe(1);
});

for (const site of createRetryCases.filter((s) => s.failNext)) it(`${site.group}/${site.id} asks nothing after a refusal`, async () => {
  await site.mount();
  await site.fill();
  site.failNext!(403);
  await site.submit();
  await screen.findAllByRole("alert");
  const form = screen.queryAllByRole("dialog").pop();
  if (!form) return;
  fireEvent.keyDown(form, { key: "Escape" });
  await new Promise((resolve) => setTimeout(resolve, 20));
  expect(screen.queryByRole("button", { name: "Leave form" })).toBeNull();
});

it("covers every adopted source-site ID without missing or extra cases", () => {
  const ids = createRetryCases.map((site) => site.id);
  expect(new Set(ids).size).toBe(ids.length);
  const adopted = new Set(manifest.sites.filter((site) => site.mode === "form" && site.id.startsWith("web:")).map((site) => site.testCaseId));
  expect(new Set(ids)).toEqual(adopted);
});

it("normalizes actual multipart fields, metadata and bytes without boundary framing", async () => {
  const body = new FormData();
  body.append("member_id", "fictional-member");
  body.append("file", new File([new Uint8Array([1, 2, 3])], "fictional.bin", { type: "application/octet-stream" }));
  body.append("password", "fictional-password");
  expect(JSON.parse(await normalizeWriteBody(body))).toEqual([
    { name: "member_id", value: "fictional-member" },
    { name: "file", filename: "fictional.bin", contentType: "application/octet-stream", bytes: [1, 2, 3] },
    { name: "password", value: "fictional-password" },
  ]);
});
