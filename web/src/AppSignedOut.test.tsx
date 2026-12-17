import { vi } from "vitest";
vi.unmock("@/lib/api");
// Keep the real coordinator and the entire app; substitute browser primitives and HTTP only.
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

import { act, cleanup, render, screen } from "@testing-library/react";
import { StrictMode } from "react";
import { afterEach, expect, it } from "vitest";
import App from "./App";
import { api } from "@/lib/api";
import { browserSession } from "@/lib/browserSession";
import { access, CONTEXT, json, refusal } from "@/lib/browserSession.fixtures";
import { accountPolicy } from "@/components/AccountAcceptanceFields.fixtures";
import { eeWeb } from "#extension/web";

// The demo entrance is the hosted extension's slot: only a build with it reads instance-info.
const demoEntry = eeWeb.LoginDemoEntry !== null;

afterEach(() => { cleanup(); browserSession.dispose(); vi.unstubAllGlobals(); });

it("boots the signed-out patient app with only public reads, and sends no resource read on wake", async () => {
  let cookie = true;
  const http = vi.fn(async (url: RequestInfo | URL, _init?: RequestInit) => {
    switch (String(url)) {
      case "/api/auth/browser-context": return json({ context_id: CONTEXT, epoch: cookie ? 2 : 3 });
      case "/api/auth/refresh": return cookie ? json(access()) : refusal();
      case "/api/auth/logout": cookie = false; return new Response(null, { status: 204 });
      case "/api/instance-info": return json({ demo_enabled: true });
      case "/api/auth/account-policy": return json(accountPolicy);
      default: return refusal();
    }
  });
  vi.stubGlobal("fetch", http);
  await browserSession.bootstrap();
  expect(browserSession.snapshot()).not.toBeNull();
  await api.instanceInfo();
  expect(new Headers(http.mock.calls[http.mock.calls.length - 1][1]?.headers).has("authorization")).toBe(false);
  await browserSession.logout();
  expect(localStorage.getItem("dm-session-boundary")).not.toBeNull();
  expect(browserSession.state()).toBe("signed_out");
  http.mockClear();

  window.history.replaceState(null, "", "/");
  render(<StrictMode><App /></StrictMode>);
  if (demoEntry) await screen.findByRole("button", { name: "Open the demo" });
  expect(await screen.findByLabelText("Email")).toBeTruthy();
  expect(browserSession.snapshot()).toBeNull();
  const publicReads = [
    ...(demoEntry ? ["/api/instance-info"] : []),
    // The sign-in page asks whether this server takes new sign-ups (DM_SIGNUP_MODE).
    "/api/auth/account-policy",
  ];
  await vi.waitFor(() => expect(http.mock.calls.map(([url]) => String(url)))
    .toEqual(["/api/auth/browser-context", "/api/auth/refresh", ...publicReads]));
  for (const path of publicReads) {
    const publicRead = http.mock.calls.find(([url]) => url === path)!;
    expect(publicRead[1]?.method ?? "GET").toBe("GET");
    expect(new Headers(publicRead[1]?.headers).has("authorization")).toBe(false);
  }
  const count = http.mock.calls.length;
  await act(async () => {
    window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: true }));
    document.dispatchEvent(new Event("visibilitychange"));
    window.dispatchEvent(new Event("focus"));
    window.dispatchEvent(new Event("online"));
  });
  expect(http).toHaveBeenCalledTimes(count);
});
