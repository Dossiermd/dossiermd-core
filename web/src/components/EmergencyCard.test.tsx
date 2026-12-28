import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { api, ApiError } from "@/lib/api";
import { historyPageOf } from "@/lib/historyPage";
import { clearPrivateOmitted, notePrivateOmitted, PRIVATE_OMITTED_MESSAGE } from "@/lib/privateOmitted";
import type { MedicalRecord, Member, Supplement } from "@/lib/types";
import { EmergencyCardPage } from "@/pages/EmergencyCardPage";
import { EmergencyCard } from "./EmergencyCard";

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
  api: { listRecords: vi.fn(), listSupplements: vi.fn(), listMembers: vi.fn(), listCareProviders: vi.fn() },
}));

const qrText = vi.fn();
const qrImage = vi.fn(async () => "data:image/png;base64,stub");
vi.mock("qrcode", () => ({
  default: {
    toDataURL: (text: string) => {
      qrText(text);
      return qrImage();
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
  kind: "medication",
  name: "Salbutamol",
  active: true,
  course_complete: false,
  frequency: "as_needed",
} as unknown as Supplement;

const sister = {
  id: "cp-1", member_id: member.id, name: "Mina Whitaker", phone: "+44 (0)20 7946 0123",
  contact_relationship: "Aunt", roles: ["emergency_contact"], notes: "SECRET notes", email: "SECRET@example.com",
  created_at: "2026-01-01T00:00:00Z",
} as never;

/** The printed sheet, as the popup receives it. */
function printedSheet() {
  let html = "";
  const print = vi.fn();
  const doc = { write: (text: string) => { html += text; }, close: () => {} };
  vi.spyOn(window, "open").mockReturnValue({ document: doc, print } as unknown as Window);
  return { html: () => html, print };
}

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
  qrImage.mockResolvedValue("data:image/png;base64,stub");
  vi.mocked(api.listMembers).mockResolvedValue([member]);
  vi.mocked(api.listCareProviders).mockResolvedValue(historyPageOf([sister]));
});

describe("EmergencyCard (the inline card on the person page)", () => {
  function renderCard(flags: Record<string, boolean> = { care_team: true }, qc = client()) {
    render(
      <QueryClientProvider client={qc}><ResolvedFlagFixture familyId="family-1" userId="user-a" flags={flags}>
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
    expect(screen.queryAllByText("None recorded in DossierMD")).toHaveLength(0);
    // ...and the sections that DID land are still on screen. That is the whole point.
    expect(screen.getByText(/Carries adrenaline auto-injector\./)).toBeTruthy();
    expect(screen.getByText("Asthma")).toBeTruthy();
    // The card promises a retry, so it has to offer one.
    expect(screen.getByRole("button", { name: "Try again" })).toBeTruthy();
    // Shareable: the sheet names the section that could not be read.
    expect(printButton().disabled).toBe(false);
  });

  it("withholds the printed sheet when nothing at all has landed", async () => {
    vi.mocked(api.listCareProviders).mockRejectedValue(new Error("offline"));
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
    await waitFor(() => expect(screen.queryAllByText("None recorded in DossierMD").length).toBeGreaterThan(0));
    expect(screen.queryByText(/can't tell you about/i)).toBeNull();
  });

  it("keeps the printed sheet and the rendered card telling the same story", async () => {
    vi.mocked(api.listRecords).mockResolvedValue([allergy, condition]);
    vi.mocked(api.listSupplements).mockRejectedValue(new Error("offline"));
    const sheetOf = printedSheet();
    renderCard();
    await waitFor(() =>
      expect(screen.getByText(/can't tell you about this person's medications/i)).toBeTruthy(),
    );
    screen.getByRole("button", { name: /print/i }).click();
    const printed = sheetOf.html();
    expect(sheetOf.print).toHaveBeenCalledTimes(1);
    expect(printed).toContain("Current medications could not be read");
    expect(printed).toContain("Mina Whitaker (Aunt) · +44 (0)20 7946 0123");
    expect(printed).not.toContain("SECRET");
    expect(printed).not.toContain("None recorded in DossierMD");
    expect(printed).toContain("Carries adrenaline auto-injector.");
    expect(printed).toContain("verify anything critical");
  });

  it("reads every page, so an allergy past the first 2,000 records is on the card", async () => {
    const rows = Array.from({ length: 2_000 }, (_, i) => ({ ...condition, id: `c${i}`, ended_on: "2020-01-01" }));
    const all = [...rows, allergy] as MedicalRecord[];
    vi.mocked(api.listSupplements).mockResolvedValue([]);
    vi.mocked(api.listRecords).mockImplementation(async (_family, params) =>
      all.slice(params?.offset, (params?.offset ?? 0) + (params?.limit ?? 0)));
    renderCard();
    expect(await screen.findByText(/^Peanuts/)).toBeTruthy();
    expect(vi.mocked(api.listRecords).mock.calls.map(([, params]) => params)).toEqual([
      { member_id: member.id, limit: 2_000, offset: 0 },
      { member_id: member.id, limit: 2_000, offset: 1_999 },
    ]);
  });

  it("claims no absence, and keeps saying so, until rows read without the private key are read again", async () => {
    vi.mocked(api.listSupplements).mockResolvedValue([]);
    vi.mocked(api.listRecords).mockImplementation(async (family, params) => {
      notePrivateOmitted(`/families/${family}/records?member_id=${member.id}&offset=${params?.offset}`, !params?.offset);
      return [];
    });
    renderCard();
    expect(await screen.findByText(PRIVATE_OMITTED_MESSAGE)).toBeTruthy();
    expect(screen.getAllByText("None shown. Private entries are left out.")).toHaveLength(3);
    expect(screen.queryByText(/None recorded/)).toBeNull();
    act(() => clearPrivateOmitted("family-1"));
    expect(screen.getByText(PRIVATE_OMITTED_MESSAGE)).toBeTruthy();
  });

  it("does not show part of the list when a later page fails", async () => {
    vi.mocked(api.listSupplements).mockResolvedValue([]);
    vi.mocked(api.listRecords).mockImplementation(async (_family, params) => {
      if (params?.offset) throw new Error("offline");
      return Array.from({ length: 2_000 }, (_, i) => ({ ...allergy, id: `a${i}` }));
    });
    renderCard();
    expect(await screen.findByText(/can't tell you about this person's allergies/i)).toBeTruthy();
    expect(screen.queryByText(/^Peanuts/)).toBeNull();
  });

  it("lists emergency contacts with a number a phone can dial", async () => {
    vi.mocked(api.listRecords).mockResolvedValue([]);
    vi.mocked(api.listSupplements).mockResolvedValue([]);
    renderCard();
    const link = await screen.findByRole("link", { name: "Call Mina Whitaker, +44 (0)20 7946 0123" });
    expect(link.getAttribute("href")).toBe("tel:+442079460123");
    expect(screen.getByText(/Mina Whitaker \(Aunt\)/)).toBeTruthy();
    expect(screen.queryByText(/SECRET/)).toBeNull();
  });

  it("says there is no emergency contact only when the contacts were read", async () => {
    vi.mocked(api.listRecords).mockResolvedValue([]);
    vi.mocked(api.listSupplements).mockResolvedValue([]);
    vi.mocked(api.listCareProviders).mockRejectedValue(new Error("offline"));
    renderCard();
    expect(await screen.findByText(/can't tell you about this person's emergency contacts/i)).toBeTruthy();
    expect(screen.queryByText("No emergency contact recorded")).toBeNull();
    vi.mocked(api.listCareProviders).mockResolvedValue(historyPageOf([]));
    act(() => { screen.getByRole("button", { name: "Try again" }).click(); });
    expect(await screen.findByText("No emergency contact recorded")).toBeTruthy();
  });

  it("says nothing about contacts when the care team is turned off", async () => {
    vi.mocked(api.listRecords).mockResolvedValue([allergy]);
    vi.mocked(api.listSupplements).mockResolvedValue([]);
    renderCard({ care_team: false });
    expect(await screen.findByText(/^Peanuts/)).toBeTruthy();
    expect(screen.queryByText(/emergency contact/i)).toBeNull();
    expect(api.listCareProviders).not.toHaveBeenCalled();
  });

  it("marks facts kept after a failed refresh as a saved copy, and drops them on a refusal", async () => {
    vi.mocked(api.listRecords).mockResolvedValue([allergy]);
    vi.mocked(api.listSupplements).mockResolvedValue([]);
    const qc = client();
    renderCard(undefined, qc);
    expect(await screen.findByText(/^Peanuts/)).toBeTruthy();
    expect(screen.queryByText(/Saved copy/)).toBeNull();
    vi.mocked(api.listRecords).mockRejectedValue(new ApiError(503, "down"));
    await act(async () => { await qc.refetchQueries({ queryKey: ["records"] }); });
    expect(await screen.findByText(/^Saved copy — .*\d/)).toBeTruthy();
    expect(screen.getByText(/^Peanuts/)).toBeTruthy();
    vi.mocked(api.listRecords).mockRejectedValue(new ApiError(403, "no", undefined, true));
    await act(async () => { await qc.refetchQueries({ queryKey: ["records"] }); });
    await waitFor(() => expect(screen.queryByText(/^Peanuts/)).toBeNull());
  });

  // The printed sheet is generated HTML, so every value goes through the
  // shared text encoder (escapeMarkupText) and reads back as literal text.
  it("prints hostile names and titles as text, never as markup", async () => {
    const hostileTitle = `<img src=x onerror="alert(1)"> it's & </li><script>bad()</script>`;
    const hostileName = `Leo </title><script>x()</script> "W"`;
    vi.mocked(api.listRecords).mockResolvedValue([allergy, { ...condition, title: hostileTitle }]);
    vi.mocked(api.listSupplements).mockResolvedValue([]);
    const sheetOf = printedSheet();
    render(
      <QueryClientProvider client={client()}><ResolvedFlagFixture familyId="family-1" userId="user-a">
        <MemoryRouter>
          <EmergencyCard familyId="family-1" member={{ ...member, display_name: hostileName }} />
        </MemoryRouter>
      </ResolvedFlagFixture></QueryClientProvider>,
    );
    await waitFor(() => expect(screen.getByText(hostileTitle)).toBeTruthy());
    screen.getByRole("button", { name: /print/i }).click();
    const sheet = new DOMParser().parseFromString(sheetOf.html(), "text/html");
    expect(sheet.querySelectorAll("img")).toHaveLength(0);
    // The sheet carries no script at all: the page asks the window to print.
    expect(sheet.querySelectorAll("script")).toHaveLength(0);
    expect(sheet.title).toBe(`Emergency card — ${hostileName}`);
    expect(Array.from(sheet.querySelectorAll("li")).map((li) => li.textContent)).toContain(
      hostileTitle,
    );
    expect(sheet.querySelector("h1")?.textContent).toBe(`In case of emergency — ${hostileName}`);
  });
});

describe("EmergencyCardPage (the standalone print/QR route)", () => {
  function renderPage(flags: Record<string, boolean> = { care_team: true }) {
    render(
      <QueryClientProvider client={client()}><ResolvedFlagFixture familyId="family-1" userId="user-a" flags={flags}>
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
    expect(screen.queryAllByText("None recorded in DossierMD")).toHaveLength(0);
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
    await waitFor(() => expect(lastQr()).toContain("Current medications could not be read"));
    // The allergy that WAS read still reaches the QR.
    expect(lastQr()).toContain("- Peanuts · Severe · anaphylaxis · Carries adrenaline auto-injector.");
    expect(lastQr()).not.toContain("None recorded");
  });

  it("still reports a verified absence as an absence", async () => {
    vi.mocked(api.listRecords).mockResolvedValue([]);
    vi.mocked(api.listSupplements).mockResolvedValue([salbutamol]);
    renderPage();
    await waitFor(() => expect(screen.queryAllByText("None recorded in DossierMD").length).toBeGreaterThan(0));
    await waitFor(() => expect(lastQr()).toContain("- Salbutamol · As needed"));
    expect(lastQr()).toContain("Allergies:\nNone recorded in DossierMD");
  });

  it("leaves out a finished course, keeps a resolved allergy apart, and keeps a private medication", async () => {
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
    await waitFor(() => expect(lastQr()).toContain("- Salbutamol · As needed\n- Sertraline · As needed"));
    expect(lastQr()).toContain("- Peanuts · Severe · anaphylaxis · Carries adrenaline auto-injector.");
    expect(lastQr()).toContain("Recorded as resolved — verify status:\n- Egg · Mild\nEmergency contacts:");
    expect(lastQr()).not.toContain("Amoxicillin");
    expect(screen.getByText(/^Peanuts/)).toBeTruthy();
    expect(within(screen.getByText("Recorded as resolved — verify status").parentElement!).getByText("Egg · Mild")).toBeTruthy();
    expect(screen.getByText("Includes entries marked Keep private.")).toBeTruthy();
    expect(screen.queryByText(/Amoxicillin/)).toBeNull();
    expect(screen.getByText(/Sertraline/)).toBeTruthy();
  });

  it("draws no code rather than one that leaves something out", async () => {
    vi.mocked(api.listSupplements).mockResolvedValue([]);
    vi.mocked(api.listRecords).mockResolvedValue([{ ...allergy, body: "é".repeat(700) }]);
    renderPage();
    expect(await screen.findByText(/too long for a scan code/)).toBeTruthy();
    expect(screen.queryByRole("img", { name: /scannable/i })).toBeNull();
    expect(qrText.mock.calls.some(([text]) => text.includes("ééé"))).toBe(false);
  });

  it("takes the code away when a new one can't be drawn", async () => {
    vi.mocked(api.listRecords).mockResolvedValue([allergy]);
    vi.mocked(api.listCareProviders).mockReturnValue(new Promise(() => {}));
    let meds!: (rows: Supplement[]) => void;
    vi.mocked(api.listSupplements).mockReturnValue(new Promise((resolve) => { meds = resolve; }));
    renderPage();
    expect(await screen.findByRole("img", { name: /scannable/i })).toBeTruthy();
    qrImage.mockRejectedValue(new Error("no canvas"));
    await act(async () => { meds([salbutamol]); });
    await waitFor(() => expect(lastQr()).toContain("Salbutamol"));
    await waitFor(() => expect(screen.queryByRole("img", { name: /scannable/i })).toBeNull());
  });

  it("shows the recorded birth and no age, even for someone who has died", async () => {
    vi.mocked(api.listRecords).mockResolvedValue([]);
    vi.mocked(api.listSupplements).mockResolvedValue([]);
    vi.mocked(api.listMembers).mockResolvedValue([{ ...member, birth_year: 1938, is_deceased: true, deceased_on: "2020-05-01" }]);
    renderPage();
    expect(await screen.findByText("Born in 1938 · Blood type: O+")).toBeTruthy();
    expect(screen.queryByText(/82|1938–2020/)).toBeNull();
  });

  it("withholds the print control when nothing at all has landed", async () => {
    vi.mocked(api.listCareProviders).mockRejectedValue(new Error("offline"));
    vi.mocked(api.listRecords).mockRejectedValue(new Error("offline"));
    vi.mocked(api.listSupplements).mockRejectedValue(new Error("offline"));
    renderPage();
    await waitFor(() =>
      expect(screen.getByText(/can't tell you about this person's allergies/i)).toBeTruthy(),
    );
    expect(printButton(/print card/i).disabled).toBe(true);
  });

  it("says a linked person's records are kept elsewhere, and never that there are none", async () => {
    vi.mocked(api.listMembers).mockResolvedValue([{ ...member, linked_unit_name: "Other family" }]);
    renderPage();
    expect(await screen.findByText(/records are kept in Other family/)).toBeTruthy();
    expect(screen.queryByText(/None recorded/)).toBeNull();
    expect(qrText).not.toHaveBeenCalled();
  });
});
