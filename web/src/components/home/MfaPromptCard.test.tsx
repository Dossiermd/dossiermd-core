import { vi } from "vitest";
vi.unmock("@/lib/api");
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it } from "vitest";
import { api } from "@/lib/api";
import { ONBOARDING_KEYS } from "@/lib/onboarding";
import { AuthContext } from "@/providers/AuthProvider";
import { demoMe } from "../../../.storybook/withApp";
import { MfaPromptCard } from "./MfaPromptCard";

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

function mount(user: Partial<typeof demoMe>) {
  const refreshUser = vi.fn(async () => {});
  render(<AuthContext.Provider value={{ user: { ...demoMe, ...user }, loading: false, sessionUnverified: false, login: async () => null, completeTwofa: async () => {}, loginWithPasskey: async () => {}, logout: () => {}, refreshUser }}>
    <MemoryRouter><MfaPromptCard /></MemoryRouter>
  </AuthContext.Provider>);
  return { refreshUser };
}

it("joins the onboarding keys", () => {
  expect(ONBOARDING_KEYS).toContain("mfa_prompt");
});

it("shows the spec copy and sets up on the Security page", () => {
  mount({ mfa_enrolled: false });
  expect(screen.getByRole("region", { name: "Protect your health records" })).toBeTruthy();
  expect(screen.getByText("Add a passkey or authenticator app so a stolen password isn't enough.")).toBeTruthy();
  expect(screen.getByRole("link", { name: "Set up" }).getAttribute("href")).toBe("/security");
});

it.each([
  ["enrolled", { mfa_enrolled: true }],
  ["an older server", { mfa_enrolled: undefined }],
  ["the demo", { mfa_enrolled: false, is_demo: true }],
  ["skipped", { mfa_enrolled: false, onboarding: { mfa_prompt: "skipped" } }],
  ["done", { mfa_enrolled: false, onboarding: { mfa_prompt: "done" } }],
])("stays hidden for %s", (_name, user) => {
  mount(user);
  expect(screen.queryByText("Protect your health records")).toBeNull();
});

it("Not now persists skipped and goes away", async () => {
  const update = vi.spyOn(api, "updateProfile").mockResolvedValue(demoMe as never);
  const { refreshUser } = mount({ mfa_enrolled: false });
  await userEvent.click(screen.getByRole("button", { name: "Not now" }));
  expect(screen.queryByText("Protect your health records")).toBeNull();
  expect(update).toHaveBeenCalledWith({ onboarding: { mfa_prompt: "skipped" } });
  await waitFor(() => expect(refreshUser).toHaveBeenCalled());
});
