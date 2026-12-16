import { cleanup, render } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, expect, it } from "vitest";
import { HelpCenterView, HelpChromeProvider } from "@dossiermd/shared/help";
import fixture from "../../../tests/fixtures/connection_codes_v1.json";

afterEach(cleanup);
it("explains explicit creation, expiry, replacement and consent in sharing help", () => {
  render(<MemoryRouter initialEntries={["/help/connect-families"]}>
    <HelpChromeProvider value={{ isAuthenticated: true, appBaseUrl: "" }}>
      <Routes><Route path="/help/:slug" element={<HelpCenterView />} /></Routes>
    </HelpChromeProvider>
  </MemoryRouter>);
  const text = document.body.textContent;
  expect(text).toContain("An owner or admin can create a connection code on the Connections page. It expires after 30 days. Replacing it or stopping sharing makes it stop working immediately. Existing connections and requests stay in place.");
  expect(text).toContain(fixture.copy.share);
  expect(text).not.toContain("Every family has a");
  expect(text).toContain("scan or type");
});
