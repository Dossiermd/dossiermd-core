import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, describe, expect, it } from "vitest";
import { HelpCenterView, HelpChromeProvider } from "@dossiermd/shared/help";

/**
 * The help center shipped two claims that were simply untrue.
 *
 * 1. "The Import data page lets you register where readings come from" — it never did.
 *    web's API client does not even expose `registerHealthSource` (see web/src/lib/api.ts) — the
 *    mobile clients call it automatically to create a source on first Health Connect / CGM sync,
 *    but no UI on any client lets a USER register one by hand. Health data sources are created
 *    FOR you, either by a sync or by an import, one per (person, format).
 * 2. "Live on-device sync is planned and not yet shipped" — the Android app ships
 *    HealthConnectManager and the iOS app ships HealthKitManager. Both sync on-device today.
 *
 * Rendered through HelpCenterView (not asserted against the source file) so the test fails the
 * same way a reader would experience it — same approach as HelpCenter.test.tsx. jest-dom is not
 * registered in this project's vitest setup, so assertions read document.body.textContent.
 */
function CurrentPath() {
  return <output data-testid="current-path">{useLocation().pathname}</output>;
}
function renderHelp(path: string, isAuthenticated = true, isRouteEnabled?: (route: string) => boolean) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <HelpChromeProvider value={{ isAuthenticated, appBaseUrl: "", isRouteEnabled }}>
        <Routes>
          <Route path="/help/:slug" element={<HelpCenterView />} />
          <Route path="*" element={null} />
        </Routes>
        <CurrentPath />
      </HelpChromeProvider>
    </MemoryRouter>,
  );
}

afterEach(cleanup);

describe("help copy: importing health data", () => {
  it("no longer claims you can register a health data source by hand", () => {
    renderHelp("/help/import-measurements");
    expect(document.body.textContent).not.toContain("lets you register where readings come from");
  });

  it("says a source is created for you on import instead", () => {
    renderHelp("/help/import-measurements");
    expect(document.body.textContent).toContain("created for you");
  });

  it("names all seven supported export formats, not three", () => {
    renderHelp("/help/import-measurements");
    const text = document.body.textContent ?? "";
    for (const format of [
      "Apple Health",
      "Google Fit",
      "Fitbit",
      "Garmin",
      "Dexcom",
      "LibreView",
      "CSV",
    ]) {
      expect(text, `help article does not mention ${format}`).toContain(format);
    }
  });

  it("does not describe the phone apps as a future companion", () => {
    renderHelp("/help/import-measurements");
    expect(document.body.textContent).not.toContain("future companion");
  });
});

describe("help copy: portability and recovery", () => {
  it("names actual archive and backup actions and the supported recovery route", () => {
    renderHelp("/help/portable-archive");
    expect(document.body.textContent).toContain("Download my archive");
    expect(document.body.textContent).not.toContain("Download .zip");
    fireEvent.click(screen.getByRole("button", { name: "Open Your data" }));
    expect(screen.getByTestId("current-path").textContent).toBe("/your-data");
    cleanup();
    renderHelp("/help/backup-restore");
    expect(document.body.textContent).toContain("Download encrypted backup");
    expect(document.body.textContent).toContain("the recovery phrase that matches that backup");
    expect(document.body.textContent).toContain("You cannot upload a backup to restore it yourself.");
    expect(document.body.textContent).toContain("requires an instance operator");
    expect(document.body.textContent).toContain("It does not contain login accounts.");
  });

  it("documents JSON and FHIR contents separately without promising UI controls", () => {
    renderHelp("/help/export-import");
    for (const sentence of [
      "Your archive includes structured JSON files and a FHIR bundle. For a simpler feed without original files, self-hosters and developers can use the export API or CLI.",
      "JSON includes people, relationships, medical records and document metadata, without original file bytes.",
      "FHIR includes Patient resources and mapped medical records. It does not include the relationship graph, uploaded-document metadata or original file bytes.",
      "not a guarantee that every domain maps to FHIR",
      "GET /families/{id}/export?fmt=json|fhir",
      "dossiermd export --family <id> --format json",
      "dossiermd export --family <id> --format fhir",
      "X-Step-Up-Token",
      "DocumentReference",
    ]) expect(document.body.textContent).toContain(sentence);
    expect(screen.queryByRole("button", { name: /Download (JSON|FHIR)/ })).toBeNull();
  });

  it("keeps public help conditional and distinguishes passphrase, merge and restore", () => {
    renderHelp("/help/portable-archive", false);
    for (const sentence of [
      "Your server's operator may enable archive upload after the required security checks. It appears only when available to your account.",
      "Archive merge is additive and is not encrypted-backup restore.",
      "An optional archive passphrase protects the downloaded archive; it is separate from your recovery phrase. A forgotten archive passphrase cannot be recovered.",
      "The protected download is an encrypted .enc file. To open it, use the unlock page on a computer: it gives you back the ZIP, with no internet and no DossierMD server. Save the page from Your data and keep it with the file.",
    ]) expect(document.body.textContent).toContain(sentence);
  });

  it("directs recovery questions to support without requesting secrets or medical files", () => {
    renderHelp("/help/backup-restore", true, () => true);
    expect(document.body.textContent).toContain("Do not send recovery phrases, archive passphrases or medical files in a support ticket.");
    fireEvent.click(screen.getByRole("button", { name: "Open Support" }));
    expect(screen.getByTestId("current-path").textContent).toBe("/support");
  });

  it("keeps recovery guidance but hides its new support action when support is unavailable", () => {
    renderHelp("/help/backup-restore");
    expect(screen.queryByRole("button", { name: "Open Support" })).toBeNull();
    cleanup();
    renderHelp("/help/backup-restore", true, route => route !== "/support");
    expect(document.body.textContent).toContain("the recovery phrase that matches that backup");
    expect(screen.getByRole("button", { name: "Open Your data" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Open Support" })).toBeNull();
  });

  it("links members help to Plan & limits without an unconditional billing promise", () => {
    renderHelp("/help/members-and-seats", false);
    expect(screen.getByRole("link", { name: "Plan & limits" }).getAttribute("href")).toBe("/register");
    expect(document.body.textContent).toContain("Where it is not, your server's operator sets the limits.");
    expect(document.body.textContent).toContain("Backup and export remain available on every plan and when billing is off.");
    expect(document.body.textContent).not.toContain("Owners manage billing");
    cleanup();
    renderHelp("/help/members-and-seats");
    fireEvent.click(screen.getByRole("button", { name: "Plan & limits" }));
    expect(screen.getByTestId("current-path").textContent).toBe("/plan");
  });
});

describe("help copy: Apple Health and Health Connect", () => {
  it("no longer calls on-device sync unshipped", () => {
    renderHelp("/help/health-connect");
    const text = document.body.textContent ?? "";
    expect(text).not.toContain("planned and not yet shipped");
    expect(text).not.toContain("The plan is a mobile companion app");
  });
});
