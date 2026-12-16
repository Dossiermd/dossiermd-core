import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { api, ApiError, sessionIdentity, LOCAL_PHI_CLEARED_EVENT } from "@/lib/api";
import { AddFoodDialog } from "./AddFoodDialog";
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "u1" } }) }));

const policy = vi.hoisted(() => ({ photo: false }));
vi.mock("@/lib/featureFlags", () => ({ useOperatorFlag: () => (key: string) => key !== "food_estimate_photo" || policy.photo }));
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); policy.photo = false; });

async function mount(photo: boolean) {
  vi.spyOn(api, "foodEstimateStatus").mockResolvedValue({ photo } as never);
  vi.spyOn(api, "searchFoodCatalog").mockResolvedValue({ items: [], scope: "full" as const });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><AddFoodDialog familyId="B" memberId="member-B" loggedOn="2026-10-20" /></QueryClientProvider>);
  await userEvent.click(screen.getByRole("button", { name: /add food/i }));
  await userEvent.click(screen.getByRole("tab", { name: "Estimate" }));
  await waitFor(() => expect(api.foodEstimateStatus).toHaveBeenCalledWith("B"));
  return client;
}

it.each([[false, true], [true, false], [true, true]])("requires family photo policy %s and provider availability %s", async (allowed, provider) => {
  policy.photo = allowed;
  await mount(provider);
  await waitFor(() => expect(!!screen.queryByRole("button", { name: "Photograph your meal" })).toBe(allowed && provider));
  expect(screen.getByLabelText("Describe what you ate")).toBeTruthy();
});

it("retains a stale refused estimate and session for an explicit description retry", async () => {
  policy.photo = true;
  let reject: (e: unknown) => void = () => {};
  const estimate = vi.spyOn(api, "estimateFood").mockImplementationOnce(() => new Promise((_resolve, fail) => { reject = fail; }));
  vi.spyOn(api, "uploadMealPhoto").mockResolvedValue({ id: "plate-B" } as never);
  vi.stubGlobal("createImageBitmap", vi.fn(async () => ({ width: 1, height: 1, close: vi.fn() })));
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({ drawImage: vi.fn() } as never);
  vi.spyOn(HTMLCanvasElement.prototype, "toBlob").mockImplementation(callback => callback(new Blob(["image"], { type: "image/jpeg" })));
  const cleared = vi.fn();
  window.addEventListener(LOCAL_PHI_CLEARED_EVENT, cleared);
  try {
    const owner = sessionIdentity();
    await mount(true);
    fireEvent.change(screen.getByLabelText("Describe what you ate"), { target: { value: "two eggs" } });
    await userEvent.upload(screen.getByLabelText("Photograph your meal", { selector: "input" }), new File(["image"], "meal.jpg", { type: "image/jpeg" }));
    await waitFor(() => expect(estimate).toHaveBeenCalledTimes(1));
    expect(estimate).toHaveBeenCalledWith("B", { member_id: "member-B", meal_photo_id: "plate-B" });
    policy.photo = false;
    await act(async () => reject(new ApiError(404, "feature not available")));
    expect(await screen.findByText("This action is no longer available for this family.")).toBeTruthy();
    expect((screen.getByLabelText("Describe what you ate") as HTMLTextAreaElement).value).toBe("two eggs");
    expect(estimate).toHaveBeenCalledTimes(1);
    expect(sessionIdentity()).toBe(owner);
    expect(cleared).not.toHaveBeenCalled();
    estimate.mockResolvedValueOnce({ items: [], ai_disclosure: "" } as never);
    fireEvent.click(screen.getByRole("button", { name: "Estimate" }));
    await waitFor(() => expect(estimate).toHaveBeenCalledTimes(2));
    expect(estimate).toHaveBeenLastCalledWith("B", { member_id: "member-B", description: "two eggs" });
  } finally { window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, cleared); }
});

// A definite refusal of the plate photo stored nothing, so the tab
// stays editable and the next photo corrects the same attempt under the same key.
it("a refused meal photo is corrected by the next photo under the same key", async () => {
  policy.photo = true;
  vi.spyOn(api, "estimateFood").mockResolvedValue({ items: [], ai_disclosure: "" } as never);
  const upload = vi.spyOn(api, "uploadMealPhoto")
    .mockRejectedValueOnce(new ApiError(429, "Fictional rate limit", { code: "rate_limited" }, true))
    .mockResolvedValue({ id: "plate-B" } as never);
  vi.stubGlobal("createImageBitmap", vi.fn(async () => ({ width: 1, height: 1, close: vi.fn() })));
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({ drawImage: vi.fn() } as never);
  vi.spyOn(HTMLCanvasElement.prototype, "toBlob").mockImplementation(callback => callback(new Blob(["image"], { type: "image/jpeg" })));
  await mount(true);
  const picker = () => screen.getByLabelText("Photograph your meal", { selector: "input" }) as HTMLInputElement;
  await userEvent.upload(picker(), new File(["image"], "meal.jpg", { type: "image/jpeg" }));
  await waitFor(() => expect(upload).toHaveBeenCalledTimes(1));
  await waitFor(() => expect(picker().matches(":disabled")).toBe(false));
  await userEvent.upload(picker(), new File(["second"], "meal-2.jpg", { type: "image/jpeg" }));
  await waitFor(() => expect(upload).toHaveBeenCalledTimes(2));
  const [first, second] = upload.mock.calls as unknown as [string, unknown, { idempotencyKey?: string }][];
  expect(second[2]?.idempotencyKey).toBeTruthy();
  expect(second[2]?.idempotencyKey).toBe(first[2]?.idempotencyKey);
});
