import { vi } from "vitest";
vi.unmock("@/lib/api");
vi.mock("@/lib/familyKeyChange", async (original) => {
  const actual = await original<typeof import("@/lib/familyKeyChange")>();
  return { ...actual, requestKeyChange: vi.fn(), pendingKeyChange: vi.fn(() => null) };
});

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it } from "vitest";
import { api, ApiError } from "@/lib/api";
import { KEY_CHANGE_COPY, KEY_CHANGE_FAILED, pendingKeyChange, requestKeyChange } from "@/lib/familyKeyChange";
import type { Role } from "@/lib/types";
import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import { FamilyKeyChangeBanner, FamilyKeyChangeCard, FamilyKeyChangeOffer } from "./FamilyKeyChangeCard";

const idle = { recommended: false, attempt: null };
const attempt = (status: "running" | "done" | "failed", error: string | null = null) =>
  ({ recommended: false, attempt: { attempt_id: "a", status, status_at: "2026-12-22T00:00:00Z", error } }) as never;

beforeEach(() => {
  vi.spyOn(api, "familyKeyChange").mockResolvedValue(idle);
  vi.spyOn(api, "vaultKeys").mockResolvedValue({ user_id: "user-a", has_secret_key: false, family_keys: [{ family_id: "fam-a" }] } as never);
  vi.spyOn(api, "twofaStatus").mockResolvedValue({ enabled: false, recovery_acknowledged: false, recovery_codes_remaining: 0, has_passkey: false });
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.mocked(pendingKeyChange).mockReturnValue(null);
  vi.mocked(requestKeyChange).mockReset();
});

function mount(node = <FamilyKeyChangeCard />, role: Role = "owner", on = true) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}><MemoryRouter>
      <ResolvedFlagFixture familyId="fam-a" role={role} flags={{ family_key_change: on }}>{node}</ResolvedFlagFixture>
    </MemoryRouter></QueryClientProvider>,
  );
}
const start = () => screen.findByRole("button", { name: KEY_CHANGE_COPY.start });

it.each([["admin", true], ["owner", false]] as const)("is not there for %s with the feature %s", async (role, on) => {
  mount(<><FamilyKeyChangeCard /><FamilyKeyChangeOffer /></>, role, on);
  await Promise.resolve();
  expect(screen.queryByText(KEY_CHANGE_COPY.title)).toBeNull();
  expect(api.familyKeyChange).not.toHaveBeenCalled();
});

it("says what happens before it asks for the password, then asks once", async () => {
  mount();
  await waitFor(async () => expect((await start() as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(await start());
  for (const effect of KEY_CHANGE_COPY.effects) expect(screen.getByText(effect)).toBeTruthy();
  const submit = screen.getAllByRole("button", { name: KEY_CHANGE_COPY.start }).slice(-1)[0] as HTMLButtonElement;
  expect(submit.disabled).toBe(true);
  fireEvent.change(screen.getByLabelText("Current password"), { target: { value: "pw" } });
  vi.mocked(requestKeyChange).mockRejectedValueOnce(new ApiError(400, "current password is incorrect", "current password is incorrect", true));
  fireEvent.click(submit);
  expect(await screen.findByText("That password didn't match.")).toBeTruthy();
  vi.mocked(requestKeyChange).mockResolvedValueOnce();
  fireEvent.click(submit);
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(vi.mocked(requestKeyChange).mock.calls[1][0]).toMatchObject({ familyId: "fam-a", password: "pw" });
});

it("shows the new phrase only when the change is done", async () => {
  const pending = { familyId: "fam-a", attemptId: "a", recoveryPhrase: "alpha beta gamma", done: false };
  vi.mocked(pendingKeyChange).mockReturnValue(pending);
  vi.mocked(api.familyKeyChange).mockResolvedValue(attempt("running"));
  mount();
  expect(await screen.findByText(KEY_CHANGE_COPY.running)).toBeTruthy();
  expect(screen.queryByText(/alpha/)).toBeNull();
  cleanup();
  vi.mocked(pendingKeyChange).mockReturnValue({ ...pending, done: true });
  mount();
  expect(await screen.findByText(KEY_CHANGE_COPY.done)).toBeTruthy();
  expect(screen.getByText(/alpha/)).toBeTruthy();
});

it("still shows the new phrase when the person is no longer an owner or the feature is off", async () => {
  vi.mocked(pendingKeyChange).mockReturnValue({ familyId: "fam-a", attemptId: "a", recoveryPhrase: "alpha bravo", done: true });
  mount(<FamilyKeyChangeCard />, "viewer", false);
  expect(await screen.findByText(KEY_CHANGE_COPY.done)).toBeTruthy();
});

it("words a change that failed, and one started elsewhere", async () => {
  vi.mocked(api.familyKeyChange).mockResolvedValue(attempt("failed", "expired"));
  mount();
  expect(await screen.findByText(KEY_CHANGE_FAILED.expired)).toBeTruthy();
  cleanup();
  vi.mocked(api.familyKeyChange).mockResolvedValue(attempt("running"));
  mount();
  expect(await screen.findByText(KEY_CHANGE_COPY.running_elsewhere)).toBeTruthy();
});

it("offers the change where people are removed, once somebody has left", async () => {
  vi.mocked(api.familyKeyChange).mockResolvedValue({ ...idle, recommended: true });
  mount(<FamilyKeyChangeOffer />);
  expect((await screen.findByRole("link", { name: KEY_CHANGE_COPY.offer_action })).getAttribute("href")).toBe("/security");
});

it("is not there for a family whose keys the server holds", async () => {
  vi.mocked(api.vaultKeys).mockResolvedValue({ user_id: "user-a", has_secret_key: false, family_keys: [] } as never);
  mount();
  await waitFor(() => expect(api.vaultKeys).toHaveBeenCalled());
  expect(screen.queryByText(KEY_CHANGE_COPY.title)).toBeNull();
});

it("points back to the new phrase from every other page", () => {
  const pending = { familyId: "fam-a", attemptId: "a", recoveryPhrase: "alpha beta gamma", done: false };
  vi.mocked(pendingKeyChange).mockReturnValue(pending);
  mount(<FamilyKeyChangeBanner />);
  expect(screen.queryByRole("status")).toBeNull();
  cleanup();
  vi.mocked(pendingKeyChange).mockReturnValue({ ...pending, done: true });
  mount(<FamilyKeyChangeBanner />);
  expect(screen.getByRole("link").getAttribute("href")).toBe("/security");
});

it("points a family you do not own back to the one whose phrase is waiting", () => {
  vi.mocked(pendingKeyChange).mockReturnValue({ familyId: "fam-b", attemptId: "a", recoveryPhrase: "alpha beta gamma", done: true });
  mount(<FamilyKeyChangeCard />, "admin");
  expect(screen.getByRole("status").textContent).toContain("Switch back to it for its new recovery phrase.");
  expect(screen.queryByText(/alpha/)).toBeNull();
});

it("says how many damaged days a finished change could not open", async () => {
  vi.mocked(api.familyKeyChange).mockResolvedValue({
    ...idle, attempt: { attempt_id: "a", status: "done", status_at: "2026-12-22T00:00:00Z", error: null, unreadable_days: 2 },
  } as never);
  mount();
  expect(await screen.findByText(/^2 journal or cycle days were damaged and couldn't be opened/)).toBeTruthy();
  cleanup();
  vi.mocked(api.familyKeyChange).mockResolvedValue(attempt("done"));
  mount();
  await start();
  expect(screen.queryByText(/damaged/)).toBeNull();
});
