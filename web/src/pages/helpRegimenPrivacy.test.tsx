import { cleanup, render } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, expect, it } from "vitest";
import { HelpCenterView, HelpChromeProvider } from "@dossiermd/shared/help";
import { REGIMEN_PRIVACY_COPY } from "@/lib/regimenDisplay";
afterEach(cleanup);
it("renders the same private-regimen scope as the add and edit forms", () => {
  render(<MemoryRouter initialEntries={["/help/data-tiers"]}>
    <HelpChromeProvider value={{ isAuthenticated: true, appBaseUrl: "" }}>
      <Routes><Route path="/help/:slug" element={<HelpCenterView />} /></Routes>
    </HelpChromeProvider>
  </MemoryRouter>);
  expect(document.body.textContent).toContain(REGIMEN_PRIVACY_COPY);
});
