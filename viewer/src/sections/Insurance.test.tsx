import { cleanup, fireEvent, screen } from "@testing-library/react";
import { matchPath } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { ingest } from "~/data/loader";
import { SECTIONS } from "~/registry";
import { deliverFixtureArchive, resetArchive } from "~/test/archive";
import { expectNoAxeViolations } from "~/test/axe";
import { FIXTURES, THEO } from "~/test/fixtures";
import { renderSection, showMember } from "~/test/render";
import { Insurance } from "./Insurance";

beforeEach(() => {
  resetArchive();
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  resetArchive();
});

const show = () => renderSection(<Insurance />, { route: "/insurance" });

describe("insurance", () => {
  it("shows the policy with its money formatted in its own currency", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getByText("Helvetia Health")).toBeTruthy();
    expect(screen.getByText("HH-4471902")).toBeTruthy();
    // `formatMoney` renders a 3-letter code through Intl (whose space is non-breaking).
    expect(screen.getByText(/CHF\s2,500\.00/)).toBeTruthy();
  });

  it("lists claims with the insurer's split and the app's status word", () => {
    deliverFixtureArchive();
    show();
    const claim = screen.getByText("Lipid panel").closest("tr");
    expect(claim?.textContent).toContain("City Labs");
    expect(claim?.textContent).toMatch(/CHF\s180\.00/);
    expect(claim?.textContent).toContain("Paid");
  });

  it("totals expenses per calendar year, since an archive has no running year", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getByText(/2026: CHF\s30\.00/)).toBeTruthy();
    expect(screen.getByText(/still marked reimbursable but unclaimed/)).toBeTruthy();
  });

  it("says so plainly when the archive holds none", () => {
    deliverFixtureArchive({}, ["insurance_policies", "insurance_claims", "medical_expenses"]);
    show();
    expect(screen.getByText("No insurance in this archive")).toBeTruthy();
  });

  it("shows only the selected person's", () => {
    deliverFixtureArchive();
    showMember(THEO);
    show();
    expect(screen.getByText("No insurance in this archive")).toBeTruthy();
  });
});

/**
 * A claim or expense with an attached file links it, labelled "Attached file" as in the
 * app. Offline there is no server to fetch a file from, so only one this archive carries is
 * linked.
 */
describe("the attached file", () => {
  const [CLAIM] = FIXTURES.insurance_claims;
  const [EXPENSE] = FIXTURES.medical_expenses;
  const PDF = FIXTURES.documents[0];
  const NOT_IN_ARCHIVE = "0a0b02ff-0000-4000-8000-0000000002ff";
  const attachedLinks = () => screen.queryAllByRole("link", { name: "Open attached file" });
  // Re-delivering part 0 REPLACES the fixture rows rather than adding to them.
  const withClaims = (...rows: (typeof CLAIM)[]) => ingest(["insurance_claims", 0, { rows }]);
  const withExpenses = (...rows: (typeof EXPENSE)[]) =>
    ingest(["medical_expenses", 0, { rows }]);

  beforeEach(() => deliverFixtureArchive());

  it("links a claim to its file, at the viewer's own document address", async () => {
    // The fixture claim was filed with the lipid-panel PDF; its co-pay expense has no file.
    expect(CLAIM.document_id).toBe(PDF.id);
    expect(EXPENSE.document_id).toBeNull();
    const { container } = show();

    const links = attachedLinks();
    expect(links).toHaveLength(1);
    const [link] = links;
    expect(link.textContent?.trim()).toBe("Attached file");
    expect(screen.getByText("Lipid panel").closest("tr")?.contains(link)).toBe(true);
    const href = link.getAttribute("href") ?? "";
    expect(href).toBe(`/documents/${PDF.id}`);
    const documentRoute = SECTIONS.find((s) => s.id === "document")?.path ?? "";
    expect(matchPath(documentRoute, href)?.params.id).toBe(PDF.id);
    await expectNoAxeViolations(container);

    // A router link, so the hash router opens it; a bare href would leave the archive.
    fireEvent.click(link);
    expect(screen.getByTestId("route").textContent).toBe(`/documents/${PDF.id}`);
  });

  it("links an expense to its file", () => {
    withClaims({ ...CLAIM, document_id: null });
    withExpenses({ ...EXPENSE, document_id: PDF.id });
    show();
    const links = attachedLinks();
    expect(links).toHaveLength(1);
    expect(screen.getByText("Lipid panel co-pay").closest("tr")?.contains(links[0])).toBe(true);
    expect(links[0].getAttribute("href")).toBe(`/documents/${PDF.id}`);
  });

  it("links nothing when this archive doesn't carry the file", () => {
    withClaims({ ...CLAIM, document_id: NOT_IN_ARCHIVE });
    withExpenses({ ...EXPENSE, document_id: NOT_IN_ARCHIVE });
    show();
    expect(screen.getByText("Lipid panel")).toBeTruthy();
    expect(screen.getByText("Lipid panel co-pay")).toBeTruthy();
    expect(attachedLinks()).toHaveLength(0);
    expect(screen.queryByText("Attached file")).toBeNull();
  });

  it("finds the file whoever the picker is on, as a family-wide claim needs", () => {
    // The PDF is Maya's; the family-wide claim still shows (and links it) under Theo.
    withClaims({ ...CLAIM, member_id: null });
    showMember(THEO);
    show();
    expect(attachedLinks().map((link) => link.getAttribute("href"))).toEqual([
      `/documents/${PDF.id}`,
    ]);
  });
});
