import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import type { MedicalRecord, Member, Supplement } from "@/lib/types";
import { EmergencyCardPage } from "@/pages/EmergencyCardPage";
import { EmergencyCard, emergencyRead } from "./EmergencyCard";

/**
 * The Emergency (ICE) card is the one surface in this app designed to be read by someone who
 * cannot ask the patient. A persona's 8-year-old, on two inhalers and an adrenaline
 * auto-injector, had the Android card say "Current medications: None recorded" -- and both web
 * ICE surfaces carried the same defect, `(query.data ?? [])` turning a FAILED read into an
 * empty list and printing it as a fact.
 *
 * Two rules, pinned together because they pull in opposite directions:
 *   1. "We couldn't read this" and "there is none of this" must never render the same way --
 *      on screen, on the printed sheet, or in the QR a paramedic scans.
 *   2. A section that WAS read is still shown. Gating the whole card on one read trades a false
 *      assertion for a withheld fact, and here that fact can be the auto-injector.
 */

vi.mock("@/providers/UnitProvider", async original => ({
  ...await original<typeof import("@/providers/UnitProvider")>(),
  useUnit: () => ({ activeUnit: { id: "family-1" } }),
}));

vi.mock("@/lib/api", async original => ({
  ...await original<typeof import("@/lib/api")>(),
  api: { listRecords: vi.fn(), listSupplements: vi.fn(), listMembers: vi.fn() },
}));

const qrText = vi.fn();
vi.mock("qrcode", () => ({
  default: {
    toDataURL: (text: string) => {
      qrText(text);
      return Promise.resolve("data:image/png;base64,stub");
    },
  },
}));

const member = {
  id: "person-1",
  display_name: "Leo Whitaker",
  birth_year: 2018,
  blood_type: "O+",
} as Member;

const allergy = {
  id: "rec-1",
  member_id: member.id,
  record_type: "allergy",
  title: "Peanuts",
  // The treatment — the most actionable line on the card, and the one every client used
  // to drop.
  body: "Carries adrenaline auto-injector.",
  details: { severity: "severe", reaction: "anaphylaxis" },
} as unknown as MedicalRecord;

const condition = {
  id: "rec-2",
  member_id: member.id,
  record_type: "condition",
  title: "Asthma",
} as unknown as MedicalRecord;

const salbutamol = {
  id: "sup-1",
  member_id: member.id,
  name: "Salbutamol",
  active: true,
  course_complete: false,
  frequency: "as_needed",
} as unknown as Supplement;

function client() {
  return new QueryClient({ defaultOptions: { queries: { retry: false } } });
}

/** The QR is re-encoded as the reads land; only the latest payload is the one a paramedic scans. */
const lastQr = () => (qrText.mock.calls[qrText.mock.calls.length - 1]?.[0] ?? "") as string;

/** jest-dom is not registered in this suite, so read the DOM property directly. */
const printButton = (name: RegExp = /print/i) =>
  screen.getByRole("button", { name }) as HTMLButtonElement;

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(api.listMembers).mockResolvedValue([member]);
});

describe("emergencyRead", () => {
  it("is pending before anything lands, and unavailable once the read fails", () => {
    expect(emergencyRead({ isError: false, data: undefined }, (x) => x).state).toBe("pending");
    expect(emergencyRead({ isError: true, data: undefined }, (x) => x).state).toBe("unavailable");
  });

  // A background refetch failing over a populated cache leaves isError true WITH data still
  // present. Blanking the card there loses information we already hold, which on this card is
  // the more expensive mistake.
  it("keeps showing stale data when a refetch fails over a populated cache", () => {
    const read = emergencyRead({ isError: true, data: [allergy] }, (rows) => rows);
    expect(read.state).toBe("known");
    expect(read.state === "known" && read.value).toHaveLength(1);
  });
});

describe("EmergencyCard (the inline card on the person page)", () => {
  function renderCard() {
    render(
      <QueryClientProvider client={client()}><ResolvedFlagFixture familyId="family-1" userId="user-a">
        <MemoryRouter>
          <EmergencyCard familyId="family-1" member={member} />
        </MemoryRouter>
      </ResolvedFlagFixture></QueryClientProvider>,
    );
  }

  it("does not assert an absence when the medications query failed", async () => {
    vi.mocked(api.listRecords).mockResolvedValue([allergy, condition]);
    vi.mocked(api.listSupplements).mockRejectedValue(new Error("offline"));
    renderCard();
    await waitFor(() =>
      expect(screen.getByText(/can't tell you about this person's medications/i)).toBeTruthy(),
    );
    expect(screen.queryAllByText("None recorded")).toHaveLength(0);
    // ...and the sections that DID land are still on screen. That is the whole point.
    expect(screen.getByText(/Carries adrenaline auto-injector\./)).toBeTruthy();
    expect(screen.getByText("Asthma")).toBeTruthy();
    // The card promises a retry, so it has to offer one.
    expect(screen.getByRole("button", { name: "Try again" })).toBeTruthy();
    // Shareable: the sheet names the section that could not be read.
    expect(printButton().disabled).toBe(false);
  });

  it("withholds the printed sheet when nothing at all has landed", async () => {
    vi.mocked(api.listRecords).mockRejectedValue(new Error("offline"));
    vi.mocked(api.listSupplements).mockRejectedValue(new Error("offline"));
    renderCard();
    await waitFor(() =>
      expect(screen.getByText(/can't tell you about this person's allergies/i)).toBeTruthy(),
    );
    expect(printButton().disabled).toBe(true);
  });

  it("still says None recorded when the query succeeded and there is nothing", async () => {
    vi.mocked(api.listRecords).mockResolvedValue([]);
    vi.mocked(api.listSupplements).mockResolvedValue([]);
    renderCard();
    await waitFor(() => expect(screen.queryAllByText("None recorded").length).toBeGreaterThan(0));
    expect(screen.queryByText(/can't tell you about/i)).toBeNull();
  });

  it("keeps the printed sheet and the rendered card telling the same story", async () => {
    vi.mocked(api.listRecords).mockResolvedValue([allergy, condition]);
    vi.mocked(api.listSupplements).mockRejectedValue(new Error("offline"));
    let printed = "";
    const doc = { write: (html: string) => (printed += html), close: () => {} };
    vi.spyOn(window, "open").mockReturnValue({ document: doc } as unknown as Window);
    renderCard();
    await waitFor(() =>
      expect(screen.getByText(/can't tell you about this person's medications/i)).toBeTruthy(),
    );
    screen.getByRole("button", { name: /print/i }).click();
    expect(printed).toContain("could not be read");
    expect(printed).not.toContain("None recorded");
    expect(printed).toContain("Carries adrenaline auto-injector.");
    expect(printed).toContain("verify anything critical");
  });

  // The printed sheet is generated HTML, so every value goes through the
  // shared text encoder (escapeMarkupText) and reads back as literal text.
  it("prints hostile names and titles as text, never as markup", async () => {
    const hostileTitle = `<img src=x onerror="alert(1)"> it's & </li><script>bad()</script>`;
    const hostileName = `Leo </title><script>x()</script> "W"`;
    vi.mocked(api.listRecords).mockResolvedValue([allergy, { ...condition, title: hostileTitle }]);
    vi.mocked(api.listSupplements).mockResolvedValue([]);
    let printed = "";
    const doc = { write: (html: string) => (printed += html), close: () => {} };
    vi.spyOn(window, "open").mockReturnValue({ document: doc } as unknown as Window);
    render(
      <QueryClientProvider client={client()}><ResolvedFlagFixture familyId="family-1" userId="user-a">
        <MemoryRouter>
          <EmergencyCard familyId="family-1" member={{ ...member, display_name: hostileName }} />
        </MemoryRouter>
      </ResolvedFlagFixture></QueryClientProvider>,
    );
    await waitFor(() => expect(screen.getByText(hostileTitle)).toBeTruthy());
    screen.getByRole("button", { name: /print/i }).click();
    const sheet = new DOMParser().parseFromString(printed, "text/html");
    expect(sheet.querySelectorAll("img")).toHaveLength(0);
    // The sheet's own print call is the only script.
    expect(Array.from(sheet.querySelectorAll("script")).map((s) => s.textContent)).toEqual([
      "window.print()",
    ]);
    expect(sheet.title).toBe(`Emergency card — ${hostileName}`);
    expect(Array.from(sheet.querySelectorAll("li")).map((li) => li.textContent)).toContain(
      hostileTitle,
    );
    expect(sheet.querySelector("h1")?.textContent).toBe(`In case of emergency — ${hostileName}`);
  });
});

describe("EmergencyCardPage (the standalone print/QR route)", () => {
  function renderPage() {
    render(
      <QueryClientProvider client={client()}><ResolvedFlagFixture familyId="family-1" userId="user-a">
        <MemoryRouter initialEntries={["/people/person-1/emergency"]}>
          <Routes>
            <Route path="/people/:memberId/emergency" element={<EmergencyCardPage />} />
          </Routes>
        </MemoryRouter>
      </ResolvedFlagFixture></QueryClientProvider>,
    );
  }

  it("does not assert an absence when the medications query failed", async () => {
    vi.mocked(api.listRecords).mockResolvedValue([allergy, condition]);
    vi.mocked(api.listSupplements).mockRejectedValue(new Error("offline"));
    renderPage();
    await waitFor(() =>
      expect(screen.getByText(/can't tell you about this person's medications/i)).toBeTruthy(),
    );
    expect(screen.queryAllByText("None recorded")).toHaveLength(0);
    expect(screen.getByText(/Carries adrenaline auto-injector\./)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Try again" })).toBeTruthy();
  });

  // A paramedic scanning the QR cannot tell "absent" from "not asserted", so the payload has to
  // say which it is. Silence is what the old code offered, and silence reads as "nothing to say".
  it("says so in the QR when a section could not be read", async () => {
    vi.mocked(api.listRecords).mockResolvedValue([allergy, condition]);
    vi.mocked(api.listSupplements).mockRejectedValue(new Error("offline"));
    renderPage();
    await waitFor(() => expect(lastQr()).toContain("Leo Whitaker"));
    await waitFor(() => expect(lastQr()).toContain("MEDS: could not be read"));
    // The allergy that WAS read still reaches the QR.
    expect(lastQr()).toContain("ALLERGIES: Peanuts (anaphylaxis)");
    expect(lastQr().toLowerCase()).not.toContain("none recorded");
  });

  it("still reports a verified absence as an absence", async () => {
    vi.mocked(api.listRecords).mockResolvedValue([]);
    vi.mocked(api.listSupplements).mockResolvedValue([salbutamol]);
    renderPage();
    await waitFor(() => expect(screen.queryAllByText("None recorded").length).toBeGreaterThan(0));
    await waitFor(() => expect(lastQr()).toContain("MEDS: Salbutamol"));
    expect(lastQr()).toContain("ALLERGIES: none recorded");
  });

  // The page filtered "Current medications" on `active` alone and kept ended allergies, so a
  // finished antibiotic course and an outgrown allergy printed as CURRENT on the wallet card and
  // in its QR — unlike the inline card, Android and iOS (two ICE implementations; tracked as an issue).
  // A "Keep private" medication stays: the ICE card is where it must not be hidden.
  it("lists neither a finished course nor a resolved allergy, but keeps a private medication", async () => {
    const resolvedAllergy = {
      ...allergy,
      id: "rec-3",
      title: "Egg",
      body: null,
      details: { severity: "mild" },
      ended_on: "2022-01-01",
    } as unknown as MedicalRecord;
    const finishedCourse = {
      ...salbutamol,
      id: "sup-2",
      name: "Amoxicillin",
      is_course: true,
      course_complete: true,
    } as unknown as Supplement;
    const privateMed = {
      ...salbutamol,
      id: "sup-3",
      name: "Sertraline",
      exclude_from_processing: true,
    } as unknown as Supplement;
    vi.mocked(api.listRecords).mockResolvedValue([allergy, resolvedAllergy, condition]);
    vi.mocked(api.listSupplements).mockResolvedValue([salbutamol, finishedCourse, privateMed]);
    renderPage();
    await waitFor(() => expect(lastQr()).toContain("MEDS: Salbutamol; Sertraline"));
    expect(lastQr()).toContain("ALLERGIES: Peanuts (anaphylaxis)");
    expect(lastQr()).not.toContain("Egg");
    expect(lastQr()).not.toContain("Amoxicillin");
    expect(screen.getByText("Peanuts")).toBeTruthy();
    expect(screen.queryByText("Egg")).toBeNull();
    expect(screen.queryByText(/Amoxicillin/)).toBeNull();
    expect(screen.getByText(/Sertraline/)).toBeTruthy();
  });

  it("withholds the print control when nothing at all has landed", async () => {
    vi.mocked(api.listRecords).mockRejectedValue(new Error("offline"));
    vi.mocked(api.listSupplements).mockRejectedValue(new Error("offline"));
    renderPage();
    await waitFor(() =>
      expect(screen.getByText(/can't tell you about this person's allergies/i)).toBeTruthy(),
    );
    expect(printButton(/print card/i).disabled).toBe(true);
  });
});
