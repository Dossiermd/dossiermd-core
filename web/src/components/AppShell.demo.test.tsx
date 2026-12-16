import { FeatureFlagProvider } from "@/lib/featureFlags";
import { establishSession as saveTokens } from "@/lib/browserSession.apiTestSupport";
// Leaving the demo is a sign-out the user asked for. It used to call clearTokens() itself,
// whose SESSION_ENDED event AuthProvider announces as an involuntary "You've been signed out"
// (and redirects) — flashed just before the banner's own hard navigation. It must go through
// logout(), which marks the sign-out as the user's own.
import { fireEvent, render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi, type Mock } from "vitest";
import { demoMe, demoUnit } from "../../.storybook/withApp";
import { AppShell } from "@/components/AppShell";

import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { AuthContext } from "@/providers/AuthProvider";
import { ThemeProvider } from "@/providers/ThemeProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { accents, paintedContrast, tokens } from "@/test/themeContrast";

const DEMO_USER = { ...demoMe, is_demo: true };

let assign: Mock<(url: string) => void>;

beforeEach(async () => {
  await saveTokens({ access_token: "demo-access", refresh_token: "demo-refresh", token_type: "bearer" });
  assign = vi.fn<(url: string) => void>();
  vi.stubGlobal("location", { ...window.location, assign });
  // The shell's badge/flag/member reads: an empty answer each, never the network.
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => ({
      ok: true,
      status: 200,
      statusText: "OK",
      headers: new Headers({ "content-type": "application/json" }),
      json: async () => (url.endsWith("/feature-flags") ? {} : []),
    })),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
  document.documentElement.className = "";
  document.documentElement.removeAttribute("data-accent");
});

function renderDemoShell(logout: () => void) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <ThemeProvider>
          <AuthContext.Provider
            value={{
              user: DEMO_USER,
              loading: false,
              sessionUnverified: false,
              login: async () => null,
              completeTwofa: async () => {},
              loginWithPasskey: async () => {},
              logout,
              refreshUser: async () => {},
            }}
          >
            <UnitContext.Provider
              value={{ units: [demoUnit], activeUnit: demoUnit, setActiveUnitId: () => {} }}
            ><FeatureFlagProvider>
              <ActiveMemberProvider>
                <AppShell>
                  <p>page</p>
                </AppShell>
              </ActiveMemberProvider>
            </FeatureFlagProvider></UnitContext.Provider>
          </AuthContext.Provider>
        </ThemeProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("AppShell demo banner", () => {
  for (const dark of [false, true]) {
    it.each(accents)(`keeps the primary link on the actual ${dark ? "dark" : "light"} high-contrast demo tint readable for %s`, (accent) => {
      localStorage.setItem("mm-theme", dark ? "dark" : "light");
      localStorage.setItem("mm-high-contrast", "1");
      localStorage.setItem("mm-accent", accent);
      renderDemoShell(vi.fn());
      const theme = tokens(dark, true, accent);
      expect(paintedContrast(screen.getByRole("button", { name: "Create your own account" }), theme))
        .toBeGreaterThanOrEqual(4.5);
    });
  }

  it("exitDemoUsesLogoutNotABareClear", async () => {
    const logout = vi.fn();
    renderDemoShell(logout);

    fireEvent.click(screen.getByRole("button", { name: "Exit demo" }));

    expect(logout).toHaveBeenCalledTimes(1);
    expect(assign).toHaveBeenCalledWith("/login");
  });

  it("createYourOwnAccountUsesLogoutNotABareClear", async () => {
    const logout = vi.fn();
    renderDemoShell(logout);

    fireEvent.click(screen.getByRole("button", { name: "Create your own account" }));

    expect(logout).toHaveBeenCalledTimes(1);
    expect(assign).toHaveBeenCalledWith("/register");
  });
});
