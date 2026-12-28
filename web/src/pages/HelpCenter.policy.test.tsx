import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { accountPolicy } from "@/components/AccountAcceptanceFields.fixtures";
import { HelpCenter } from "./HelpCenter";

const policy = vi.hoisted(() => ({ flags: {} as Record<string, boolean>, signedIn: true }));
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: policy.signedIn ? { id: "user-1" } : null }) }));
vi.mock("@/lib/featureFlags", () => ({ useOperatorFlag: () => (key: string) => policy.flags[key] === true }));
vi.mock("@/components/ThemeToggle", () => ({ ThemeToggle: () => null }));
vi.mock("@/components/AppShell", () => ({ AppShell: ({ children }: { children: ReactNode }) => <>{children}</> }));

afterEach(() => { cleanup(); policy.signedIn = true; vi.restoreAllMocks(); });

describe("authenticated Help receiving policy", () => {
  it.each<Record<string, boolean>>([{}, { email_in: false }])("keeps Inbox management guidance when receiving is unavailable: %j", async (flags) => {
    policy.flags = flags;
    render(<MemoryRouter initialEntries={["/help/email-in"]}><Routes>
      <Route path="/help/:slug" element={<HelpCenter />} />
      <Route path="/settings" element={<p>Email-in settings destination</p>} />
    </Routes></MemoryRouter>);
    expect(await screen.findByRole("heading", { name: "Forward emails into DossierMD" })).toBeTruthy();
    fireEvent.click(screen.getByRole("link", { name: "Settings → Email in" }));
    expect(screen.getByText("Email-in settings destination")).toBeTruthy();
  });

  it("still hides guidance for a feature whose read route is disabled", async () => {
    policy.flags = {};
    render(<MemoryRouter initialEntries={["/help/genetics"]}><Routes>
      <Route path="/help/:slug" element={<HelpCenter />} />
    </Routes></MemoryRouter>);
    expect(await screen.findByRole("heading", { name: "Article not found" })).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Record genetic test results" })).toBeNull();
  });
});

describe("signed-out Help header", () => {
  it.each([[null, true], ["By invitation only.", false]] as const)(
    "offers Create account only while sign-up is open (closed message %j)",
    async (closed, offered) => {
      policy.signedIn = false;
      vi.spyOn(api, "accountPolicy").mockResolvedValue({ ...accountPolicy, signup_closed_message: closed });
      render(<QueryClientProvider client={new QueryClient()}><MemoryRouter initialEntries={["/help"]}><Routes>
        <Route path="/help" element={<HelpCenter />} />
      </Routes></MemoryRouter></QueryClientProvider>);
      expect(await screen.findByRole("link", { name: "Sign in" })).toBeTruthy();
      await waitFor(() => expect(api.accountPolicy).toHaveBeenCalled());
      await waitFor(() => expect(screen.queryByRole("link", { name: "Create account" }) !== null).toBe(offered));
    },
  );
});
