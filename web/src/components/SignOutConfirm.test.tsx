import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { FeatureFlagProvider } from "@/lib/featureFlags";
import { KEY_CHANGE_COPY, pendingKeyChange } from "@/lib/familyKeyChange";
import { AccountActions } from "@/pages/SettingsPage";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { demoMe, demoUnit } from "../../.storybook/withApp";
import { DevicesCard, EmailCard } from "./SecurityCards";

// A sign-out deletes a family's new recovery phrase, which only this page holds until it is saved.
// The account menu's case is in AppShell.test.tsx, the unlock prompt's in
// AuthProvider.vaultOpening.test.tsx.
vi.mock("@/lib/familyKeyChange", async (original) => ({
  ...await original<typeof import("@/lib/familyKeyChange")>(),
  pendingKeyChange: vi.fn(),
}));

const logout = vi.fn();
const unsaved = { familyId: "fam-1", attemptId: "a", recoveryPhrase: "alpha bravo", done: true };
beforeEach(() => { logout.mockClear(); vi.mocked(pendingKeyChange).mockReturnValue(unsaved); });
afterEach(cleanup);

function mount(node: React.ReactNode) {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <AuthContext.Provider value={{ user: demoMe, logout } as never}>
        <UnitContext.Provider value={{ units: [demoUnit], activeUnit: demoUnit, setActiveUnitId: vi.fn() }}>
          <FeatureFlagProvider><MemoryRouter>{node}</MemoryRouter></FeatureFlagProvider>
        </UnitContext.Provider>
      </AuthContext.Provider>
    </QueryClientProvider>,
  );
  return userEvent.setup();
}

it.each([true, false])("Settings asks before it signs out only while a phrase is unsaved (%s)", async (waiting) => {
  vi.mocked(pendingKeyChange).mockReturnValue(waiting ? unsaved : null);
  const user = mount(<AccountActions />);
  await user.click(screen.getByRole("button", { name: "Sign out" }));
  if (waiting) {
    const dialog = await screen.findByRole("dialog", { name: "Sign out?" });
    expect(within(dialog).getByText(KEY_CHANGE_COPY.sign_out)).toBeTruthy();
    expect(logout).not.toHaveBeenCalled();
    await user.click(within(dialog).getByRole("button", { name: "Sign out" }));
  }
  await waitFor(() => expect(logout).toHaveBeenCalledOnce());
});

it.each([true, false])("Sign out everywhere says so in its own question (%s)", async (waiting) => {
  vi.mocked(pendingKeyChange).mockReturnValue(waiting ? unsaved : null);
  const user = mount(<DevicesCard />);
  await user.click(await screen.findByRole("button", { name: "Sign out everywhere" }));
  const dialog = await screen.findByRole("dialog", { name: "Sign out everywhere?" });
  expect(dialog.textContent?.includes(KEY_CHANGE_COPY.sign_out)).toBe(waiting);
});

it.each([true, false])("changing the sign-in email says so before it signs out (%s)", (waiting) => {
  vi.mocked(pendingKeyChange).mockReturnValue(waiting ? unsaved : null);
  mount(<EmailCard />);
  expect(screen.queryAllByText(KEY_CHANGE_COPY.sign_out)).toHaveLength(waiting ? 1 : 0);
});
