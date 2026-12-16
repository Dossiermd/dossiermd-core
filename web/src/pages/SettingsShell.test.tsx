import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { AppShell } from "@/components/AppShell";
import { api, clearTokens, sessionEpoch } from "@/lib/api";
import { renderSettings } from "@/test/settingsHarness";
import { SettingsPage } from "./SettingsPage";

// Twins: Android SettingsSectionsTest ↔ iOS SettingsSectionsTests.
beforeEach(() => { vi.useFakeTimers({toFake: ["Date"]}); vi.setSystemTime(new Date("2026-10-19T12:00:00Z")); });
afterEach(() => { vi.useRealTimers(); });

const shellRoutes = [{path: "/settings", element: <AppShell><SettingsPage /></AppShell>}];
const shellReplies = {listRelationships: [], getMeasurementReference: {}};

it.each(["Display name", "Family name"])("guards header sign-out before retiring a dirty %s draft", async label => {
  const h = await renderSettings({}, {routes: shellRoutes, replies: shellReplies});
  const user = userEvent.setup();
  await h.edit(label, "Unsaved draft");
  const owner = h.auth().user;
  const epoch = sessionEpoch();
  const signOut = async () => {
    await user.click(screen.getByRole("button", {name: "Switch person and account menu"}));
    await user.click(await screen.findByRole("menuitem", {name: "Sign out"}));
  };
  await signOut();
  await screen.findByRole("dialog", {name: "Unsaved changes"});
  expect(h.auth().user).toBe(owner);
  expect(sessionEpoch()).toBe(epoch);
  expect(api.logout).not.toHaveBeenCalled();
  await user.click(screen.getByRole("button", {name: "Keep editing"}));
  expect(h.location()).toBe("/settings");
  expect((screen.getByLabelText(label) as HTMLInputElement).value).toBe("Unsaved draft");
  expect(api.logout).not.toHaveBeenCalled();
  await signOut();
  await user.click(screen.getByRole("button", {name: "Discard changes"}));
  await waitFor(() => expect(h.auth().user).toBeNull());
  expect(h.location()).toBe("/login");
  expect(api.logout).toHaveBeenCalledTimes(1);
  expect(api.updateProfile).not.toHaveBeenCalled();
  expect(api.updateUnit).not.toHaveBeenCalled();
});

it("does not let a dirty form defer forced session retirement", async () => {
  const h = await renderSettings({}, {routes: shellRoutes, replies: shellReplies});
  await h.edit("Display name", "Unsaved draft");
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", {name: "Switch person and account menu"}));
  await user.click(await screen.findByRole("menuitem", {name: "Sign out"}));
  await screen.findByRole("dialog", {name: "Unsaved changes"});
  await act(async () => { clearTokens(); });
  expect(h.auth().user).toBeNull();
  expect(screen.queryByRole("dialog", {name: "Unsaved changes"})).toBeNull();
  expect(screen.queryByLabelText("Display name")).toBeNull();
  expect(api.logout).not.toHaveBeenCalled();
});

it("signs out a pristine Settings form without a draft prompt", async () => {
  const h = await renderSettings({}, {routes: shellRoutes, replies: shellReplies});
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", {name: "Switch person and account menu"}));
  await user.click(await screen.findByRole("menuitem", {name: "Sign out"}));
  await waitFor(() => expect(h.auth().user).toBeNull());
  expect(h.location()).toBe("/login");
  expect(api.logout).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("dialog", {name: "Unsaved changes"})).toBeNull();
});

it.each(["Display name", "Family name"])("guards quick-add intimacy history with a dirty %s draft", async label => {
  const h = await renderSettings({}, {replies: shellReplies, routes: [
    ...shellRoutes, {path: "/intimacy/:memberId", element: <h1>Intimacy history destination</h1>},
  ]});
  const user = userEvent.setup();
  await h.edit(label, "Unsaved draft");
  const viewHistory = async () => {
    await user.click(screen.getByRole("button", {name: "Quick add"}));
    await user.click(await screen.findByRole("menuitem", {name: "Log intimacy"}));
    await user.click(await screen.findByRole("button", {name: "View intimacy history"}));
  };
  await viewHistory();
  await user.click(screen.getByRole("button", {name: "Keep editing"}));
  expect((screen.getByLabelText(label) as HTMLInputElement).value).toBe("Unsaved draft");
  expect(h.location()).toBe("/settings");
  await viewHistory();
  await user.click(screen.getByRole("button", {name: "Discard changes"}));
  await screen.findByRole("heading", {name: "Intimacy history destination"});
  expect(h.location()).toBe("/intimacy/mem_self");
  expect(h.selectedPerson()).toBe("mem_self");
  expect(api.logIntimacy).not.toHaveBeenCalled();
  expect(api.updateProfile).not.toHaveBeenCalled();
  expect(api.updateUnit).not.toHaveBeenCalled();
});

it.each([320, 390, 840])("reaches Plan & limits through the Settings section link at %ipx", async width => {
  const h = await renderSettings({}, {width, routes: [
    {path: "/settings", element: <SettingsPage />},
    {path: "/plan", element: <h1>Plan destination</h1>},
  ]});
  await h.click("Plan");
  expect(h.location()).toBe("/settings#plan");
  fireEvent.click(await screen.findByRole("link", {name: "Plan & limits"}));
  await screen.findByRole("heading", {name: "Plan destination"});
  expect(h.location()).toBe("/plan");
  expect(h.calls.every(call => !["updateProfile", "updateUnit", "billingCheckout", "billingPortal"].includes(call.name))).toBe(true);
});
