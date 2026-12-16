import { cleanup, render } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, expect, it } from "vitest";
import { HelpCenterView, HelpChromeProvider } from "@dossiermd/shared/help";

afterEach(cleanup);
function renderHelp(slug: string) {
  render(<MemoryRouter initialEntries={[`/help/${slug}`]}>
    <HelpChromeProvider value={{ isAuthenticated: true, appBaseUrl: "" }}>
      <Routes><Route path="/help/:slug" element={<HelpCenterView />} /></Routes>
    </HelpChromeProvider>
  </MemoryRouter>);
  return document.body.textContent ?? "";
}
it("explains fresh inbox proof for new and existing invitees", () => {
  const text = renderHelp("members-and-seats");
  expect(text).toContain("They'll need a code sent to the invited email address before they can accept.");
  expect(text).toContain("Open the invitation in your browser, then enter the newest code sent to the invited email address. Already have an account? Sign in first; you still confirm your inbox before accepting.");
  expect(text).toContain("One account belongs to one family. If your account already belongs to a family, you cannot accept an invitation to another family.");
  expect(text).not.toContain("needs a fresh sign-up");
});
it("says invitation-created accounts are verified by the invitation code", () => {
  const text = renderHelp("change-email");
  expect(text).toContain("Accounts created through an invitation are verified when you confirm the invitation code.");
  expect(text).not.toContain("Accounts created through an invitation start Unverified too.");
});
it("puts graduation and phrase disclosure after inbox proof", () => {
  const text = renderHelp("own-account-move-out");
  expect(text).toContain("after they confirm the code sent to the invited email address and finish setting up their account.");
  expect(text).not.toContain("one step both creates");
  expect(text).not.toContain("right after they set their password");
});

it("keeps login-owned departures under the person's own control", () => {
  const text = renderHelp("own-account-move-out");
  expect(text).toContain("Only the person with that login can start their departure.");
  expect(text).toContain("Settings → Families");
  expect(text).not.toContain("owner/admin can start it");
  expect(text).not.toContain("When an owner or admin moves them out");
});
