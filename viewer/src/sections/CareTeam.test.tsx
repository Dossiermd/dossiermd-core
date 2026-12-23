import { cleanup, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { generatedAvatar } from "@/lib/avatar";
import { ingest } from "~/data/loader";
import { deliverFixtureArchive, resetArchive } from "~/test/archive";
import { FIXTURES, THEO } from "~/test/fixtures";
import { renderSection, showMember } from "~/test/render";
import { CareTeam } from "./CareTeam";

beforeEach(() => {
  resetArchive();
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  resetArchive();
});

const show = () => renderSection(<CareTeam />, { route: "/care-team" });

describe("the care team", () => {
  it("shows a provider with their contact details", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getByText("Dr Anwar Hassan")).toBeTruthy();
    expect(screen.getByText("+44 20 7946 0100")).toBeTruthy();
    expect(screen.getByText("Bergstrasse 4, 8001 Zürich")).toBeTruthy();
  });

  it("resolves the linked record ids to the conditions they name", () => {
    deliverFixtureArchive();
    show();
    // "Linked to: Asthma" — not "1 linked record".
    expect(screen.getByText("Linked to: Asthma")).toBeTruthy();
  });

  it("marks an emergency contact and shows their relationship", () => {
    deliverFixtureArchive();
    const [provider] = FIXTURES.care_providers;
    ingest(["care_providers", 0, { rows: [
      provider,
      { ...provider, id: "prov-2", name: "Maya Lee", specialty: null, roles: ["emergency_contact"], contact_relationship: "Daughter" },
    ] }]);
    show();
    expect(screen.getAllByText("Emergency contact")).toHaveLength(1);
    expect(screen.getByText("Daughter")).toBeTruthy();
    expect(screen.getByText("Relationship")).toBeTruthy();
  });

  it("says so plainly when the archive holds none", () => {
    deliverFixtureArchive({}, ["care_providers"]);
    show();
    expect(screen.getByText("No care team in this archive")).toBeTruthy();
  });

  it("draws the app's provider avatar: no title initials, the full name as its seed, and no second reading of the name", () => {
    deliverFixtureArchive();
    const [provider] = FIXTURES.care_providers;
    ingest(["care_providers", 0, { rows: [provider, { ...provider, id: "prov-2", name: "pRoF. DR. Élodie Noël" }] }]);
    show();
    const avatar = (name: string) => screen.getByText(name).parentElement!.querySelector("svg")!;
    expect(screen.queryByRole("img", { name: "Dr Anwar Hassan" })).toBeNull();
    expect(avatar("Dr Anwar Hassan").textContent).toBe("AH");
    expect(avatar("pRoF. DR. Élodie Noël").textContent).toBe("ÉN");
    // The colour seed is the unmodified full name — the same gradient the app draws.
    const stop = avatar("Dr Anwar Hassan").querySelector("stop");
    expect(stop?.getAttribute("stop-color")).toBe(generatedAvatar("Dr Anwar Hassan").from);
  });

  it("shows only the selected person's", () => {
    deliverFixtureArchive();
    showMember(THEO);
    show();
    expect(screen.getByText("No care team in this archive")).toBeTruthy();
  });
});
