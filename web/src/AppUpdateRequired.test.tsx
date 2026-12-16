import { vi } from "vitest";
vi.unmock("@/lib/api");
// The real coordinator and the entire app; browser primitives and HTTP only are substituted.
vi.mock("@/lib/browserSession", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/browserSession")>();
  const { browserPrimitives } = await import("@/lib/browserSession.primitives");
  const browser = browserPrimitives(localStorage);
  return {
    ...actual,
    browserSession: actual.createPatientBrowserSession({
      ...browser.tab(), events: window, locks: browser.locks, createChannel: browser.channel,
      fetch: (url, init) => fetch(url, init),
    }),
  };
});

import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it } from "vitest";
import App from "./App";
import { browserSession } from "@/lib/browserSession";
import { access, CONTEXT, json } from "@/lib/browserSession.fixtures";
import { UPDATE_REQUIRED_CHECK_AGAIN, UPDATE_REQUIRED_TITLE } from "@/lib/clientSignal";
import { clearUpgradeRequired, upgradeRequired } from "@/lib/clientUpgrade";

afterEach(() => { cleanup(); browserSession.dispose(); vi.unstubAllGlobals(); clearUpgradeRequired(); });

it("a floored signed-in browser sees Update required instead of the app, stays signed in, and comes back on Check again", async () => {
  let floored = false;
  const refused = () => json({ detail: { code: "client_upgrade_required", message: "Update", minimum_version: "9" } }, 426);
  const http = vi.fn(async (url: RequestInfo | URL, _init?: RequestInit) => {
    const path = String(url);
    if (path === "/api/client-policy") return json({ minimum_versions: { web: null, android: null, ios: null } });
    if (path === "/api/auth/browser-context") return json({ context_id: CONTEXT, epoch: 2 });
    if (floored) return refused();
    if (path === "/api/auth/refresh") return json(access());
    return json({ detail: "Not Found" }, 404);
  });
  vi.stubGlobal("fetch", http);
  await browserSession.bootstrap();
  const token = browserSession.snapshot()!.access_token;
  localStorage.setItem("kept", "1");
  const stored = () => JSON.stringify(Object.entries(localStorage).filter(([key]) => !key.startsWith("mm-device")).sort());
  const before = stored();

  floored = true;
  window.history.replaceState(null, "", "/");
  render(<App />);
  // The app's own first reads are refused with 426: the one screen, whatever the route.
  await screen.findByRole("heading", { level: 1, name: UPDATE_REQUIRED_TITLE });
  expect(upgradeRequired()).toBe(true);
  expect(browserSession.snapshot()?.access_token).toBe(token);
  expect(stored()).toBe(before);

  floored = false;
  await userEvent.click(screen.getByRole("button", { name: UPDATE_REQUIRED_CHECK_AGAIN }));
  await waitFor(() => expect(screen.queryByRole("heading", { name: UPDATE_REQUIRED_TITLE })).toBeNull());
  expect(upgradeRequired()).toBe(false);
  expect(browserSession.snapshot()?.access_token).toBe(token);
  localStorage.removeItem("kept");
});
