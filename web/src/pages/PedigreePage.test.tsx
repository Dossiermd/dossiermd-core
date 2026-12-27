import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
/**
 * The pedigree is the chart a user prints "for a genetic counsellor", so an
 * incomplete one must never look complete: a failed /tree read used to show "Add relatives and
 * relationships…", a failed records read left every symbol hollow with Print still enabled, and
 * the filled symbols came from the newest-first 2000-row records page, so an old hereditary
 * record past that page silently vanished from the chart.
 */
import { onlineManager, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { demoMembers, demoRecords, demoUnit } from "../../.storybook/withApp";
import { api } from "@/lib/api";
import type { MedicalRecord, TreeResponse } from "@/lib/types";
import { UnitContext } from "@/providers/UnitProvider";
import { PedigreePage } from "./PedigreePage";
import { clearPrivateOmitted, notePrivateOmitted, PRIVATE_OMITTED_MESSAGE } from "@/lib/privateOmitted";

vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  api: {
    tree: vi.fn(),
    listRecords: vi.fn(),
  },
}));

const FID = "fam_demo";

// Self + partner + child, as the page story draws it.
const TREE: TreeResponse = {
  root_member_id: "mem_self",
  nodes: [
    { ...demoMembers[0], degree: 0, generation: 0, relation: null },
    { ...demoMembers[1], degree: null, generation: 0, relation: "Partner" },
    { ...demoMembers[2], degree: 1, generation: 1, relation: "Daughter" },
  ],
  edges: [
    { from_member_id: "mem_self", to_member_id: "mem_partner", relation_type: "partner" },
    { from_member_id: "mem_self", to_member_id: "mem_child", relation_type: "parent" },
    { from_member_id: "mem_partner", to_member_id: "mem_child", relation_type: "parent" },
  ],
};

// An OLD, undated hereditary record on the partner — the kind a newest-first capped page drops.
const OLD_UNDATED: MedicalRecord = {
  ...demoRecords[0],
  id: "rec_old",
  member_id: "mem_partner",
  title: "Haemochromatosis",
  occurred_on: null,
  is_hereditary: true,
};

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const view = render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={["/pedigree"]}>
        <UnitContext.Provider
          value={{ units: [demoUnit], activeUnit: demoUnit, setActiveUnitId: () => {} }}
        >
          <ResolvedFlagFixture familyId="fam_demo"><PedigreePage /></ResolvedFlagFixture>
        </UnitContext.Provider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { ...view, qc };
}

const printButton = () => screen.getByRole("button", { name: /Print/ }) as HTMLButtonElement;
const chart = () => screen.findByRole("img", { name: /Pedigree chart/ });
const filledSymbol = () =>
  screen
    .getByRole("img", { name: /Pedigree chart/ })
    .querySelector('[aria-label*="hereditary condition recorded"]');
const LOADING_REASON = "Print is off until the hereditary conditions have loaded.";
const CAP_REASON = "Print is off because the chart may be missing some hereditary conditions.";

afterEach(() => {
  cleanup();
  onlineManager.setOnline(true);
});

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(api.tree).mockResolvedValue(TREE);
  vi.mocked(api.listRecords).mockResolvedValue([]);
});

it("won't print while private entries are left out, which may be hereditary ones", async () => {
  notePrivateOmitted(`/families/${FID}/records?is_hereditary=true`, true);
  try {
    renderPage();
    await chart();
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain(PRIVATE_OMITTED_MESSAGE);
    expect(printButton().disabled).toBe(true);
    expect(screen.getByText(CAP_REASON)).toBeTruthy();
  } finally {
    clearPrivateOmitted();
  }
});

it("prints when only another list left private records out", async () => {
  notePrivateOmitted(`/families/${FID}/records`, true);
  try {
    renderPage();
    await chart();
    await waitFor(() => expect(printButton().disabled).toBe(false));
    expect(screen.queryByText(PRIVATE_OMITTED_MESSAGE)).toBeNull();
  } finally {
    clearPrivateOmitted();
  }
});

describe("PedigreePage tree read", () => {
  it("says the tree couldn't load — never 'Add relatives' — and offers a retry", async () => {
    vi.mocked(api.tree).mockRejectedValue(new Error("boom"));
    renderPage();

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toMatch(/Couldn['’]t load your family tree/);
    expect(alert.textContent).toMatch(/Your relatives are safe — we just couldn['’]t fetch them\./);
    expect(alert.textContent).not.toMatch(/boom/);
    expect(screen.queryByText(/Add relatives and relationships/)).toBeNull();
    expect(screen.getByRole("heading", { name: /^Pedigree$/ })).toBeTruthy();

    vi.mocked(api.tree).mockResolvedValue(TREE);
    // "Keep diagnostics and button outside the live message."
    fireEvent.click(screen.getByRole("button", { name: /Try again/, description: alert.textContent! }));
    expect(await chart()).toBeTruthy();
  });

  it("keeps a chart that had loaded through a failed refresh, but won't print it", async () => {
    const { qc } = renderPage();
    await chart();
    await waitFor(() => expect(printButton().disabled).toBe(false));
    vi.mocked(api.tree).mockRejectedValue(new Error("boom"));
    await act(() => qc.refetchQueries({ queryKey: ["tree"] }));
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toMatch(/Couldn['’]t refresh your family tree/);
    expect(alert.closest(".print\\:hidden")).toBeNull();
    expect(await chart()).toBeTruthy();
    expect(printButton().disabled).toBe(true);
    expect(screen.getByText("Print is off because the family tree may be out of date.")).toBeTruthy();
  });

  it("never asks to add relatives for a tree it hasn't read yet — offline, the read waits", async () => {
    // Offline, TanStack pauses the read: pending but not fetching, so `isLoading` is false and
    // the page used to fall through to "Add relatives…" for a tree nobody had read.
    onlineManager.setOnline(false);
    try {
      renderPage();
      await act(async () => {});
      expect(api.tree).not.toHaveBeenCalled();
      expect(screen.queryByText(/Add relatives and relationships/)).toBeNull();
      expect(screen.getByRole("status").textContent).toMatch(/Loading/);

      // Back online, the paused read resumes and the chart draws.
      act(() => onlineManager.setOnline(true));
      expect(await chart()).toBeTruthy();
      expect(api.tree).toHaveBeenCalledWith(FID);
    } finally {
      onlineManager.setOnline(true);
    }
  });

  it("keeps the add-relatives prompt for a tree that loaded with only one person (guard)", async () => {
    vi.mocked(api.tree).mockResolvedValue({ ...TREE, nodes: [TREE.nodes[0]], edges: [] });
    renderPage();
    expect(await screen.findByText(/Add relatives and relationships/)).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });
});

describe("PedigreePage hereditary records", () => {
  it("reads only hereditary records, uncapped by the newest-first page, and fills their symbols", async () => {
    vi.mocked(api.listRecords).mockResolvedValue([OLD_UNDATED]);
    renderPage();

    const img = await chart();
    await waitFor(() =>
      expect(img.querySelector('[aria-label*="hereditary condition recorded"]')).toBeTruthy(),
    );
    expect(img.querySelector('[aria-label*="hereditary condition recorded"]')?.getAttribute("aria-label")).toMatch(
      /^John Doe/,
    );
    expect(api.listRecords).toHaveBeenCalledWith(FID, { is_hereditary: true, limit: 2000 }, expect.any(AbortSignal));
    expect(printButton().disabled).toBe(false);
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("won't print while the hereditary records are still loading", async () => {
    vi.mocked(api.listRecords).mockReturnValue(new Promise(() => {}));
    renderPage();
    await chart();
    expect(printButton().disabled).toBe(true);
    // Says what Print waits for — never "until the chart is complete", which reads as the
    // completeness meter's "add relatives" sense.
    expect(screen.getByText(LOADING_REASON)).toBeTruthy();
    expect(screen.queryByText(/chart is complete/)).toBeNull();
  });

  it("disables Print and marks the chart incomplete when the records read fails", async () => {
    vi.mocked(api.listRecords).mockRejectedValue(new Error("boom"));
    renderPage();
    await chart();

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toMatch(/Hereditary conditions couldn['’]t be loaded/);
    expect(alert.textContent).toMatch(/Don['’]t print or share this chart until it loads\./);
    expect(alert.textContent).not.toMatch(/boom/);
    // The notice must travel with a Ctrl+P printout, so nothing around it is print-hidden.
    expect(alert.closest(".print\\:hidden")).toBeNull();
    expect(printButton().disabled).toBe(true);

    vi.mocked(api.listRecords).mockResolvedValue([OLD_UNDATED]);
    // "Keep diagnostics and button outside the live message."
    fireEvent.click(screen.getByRole("button", { name: /Try again/, description: alert.textContent! }));
    await waitFor(() => expect(printButton().disabled).toBe(false));
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("still fills symbols from an earlier read after a failed refetch, but won't print them", async () => {
    vi.mocked(api.listRecords).mockResolvedValue([OLD_UNDATED]);
    const { qc } = renderPage();
    await chart();
    await waitFor(() => expect(printButton().disabled).toBe(false));
    expect(filledSymbol()).toBeTruthy();

    // The same query fails on refetch: its cached data stays, but the chart is no longer
    // known to be complete.
    vi.mocked(api.listRecords).mockRejectedValue(new Error("boom"));
    await act(() => qc.refetchQueries({ queryKey: ["records"] }));

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toMatch(/Hereditary conditions couldn['’]t be loaded/);
    expect(alert.closest(".print\\:hidden")).toBeNull();
    expect(printButton().disabled).toBe(true);
    expect(screen.getByText(LOADING_REASON)).toBeTruthy();
    expect(filledSymbol()).toBeTruthy();
  });

  it("says the chart may be incomplete and won't print when the records read hits its cap", async () => {
    const full = Array.from({ length: 2000 }, (_, i) => ({ ...OLD_UNDATED, id: `rec_${i}` }));
    vi.mocked(api.listRecords).mockResolvedValue(full);
    renderPage();
    await chart();

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toMatch(/This chart may be incomplete/);
    expect(alert.textContent).toMatch(
      /There are more hereditary records than the chart can load at once, so some filled symbols may be missing\./,
    );
    // Retrying can't help: the same read hits the same cap.
    expect(within(alert).queryByRole("button", { name: /Try again/ })).toBeNull();
    expect(alert.closest(".print\\:hidden")).toBeNull();
    expect(printButton().disabled).toBe(true);
    expect(screen.getByText(CAP_REASON)).toBeTruthy();
  });
});
