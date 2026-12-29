import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { toast } from "sonner";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { demoMe, demoSupplements, demoUnit } from "../../.storybook/withApp";
import { api, ApiError, LOCAL_PHI_CLEARED_EVENT, NetworkError } from "@/lib/api";
import type { Schemas } from "@/lib/schema";
import { stockDialogDescription, removeStockEventLabel, stockEventLine, SUPPLY_COPY, supplyHistoryCaption, supplyLine } from "@/lib/supply";
import type { Role, Supplement } from "@/lib/types";
import { formatShortDay } from "@/lib/utils";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { SupplyPanel } from "./SupplyPanel";

// The stack card's supply block: the server's
// status worded by lib/supply.ts, Refilled / Count… for writers only, and a lazily-read history.

type SupplyOut = Schemas["SupplyOut"];
const SUPPLY: SupplyOut = {
  unit: "tablet", per_dose: 1, pack_size: 30, warn_days: 7, warn_left: 5, on_hand: 23, status: "ok",
  as_needed: false, runs_out_on: "2026-11-27", enough_until: "2026-11-26", days_left: 12,
  beyond_horizon: false, counted_at: "2026-11-01T09:00:00Z", last_refill_at: null, as_of: "2026-11-15",
};
const item = (supply: Partial<SupplyOut> = {}): Supplement => ({
  ...demoSupplements[0], id: "supp-1", member_id: "mem_self", name: "Metformin", kind: "medication",
  supply: { ...SUPPLY, ...supply },
});
const event = (patch: Partial<Schemas["StockEventOut"]>): Schemas["StockEventOut"] => ({
  id: "e1", kind: "count", quantity: 12, unit: "tablet", recorded_at: "2026-11-01T09:00:00Z", removable: false, ...patch,
});
const short = (iso: string) => formatShortDay(iso, Date.now());

function mount(supplement: Supplement, role: Role = "owner") {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  const auth = {
    user: demoMe, loading: false, sessionUnverified: false, login: async () => null, completeTwofa: async () => {},
    loginWithPasskey: async () => {}, logout: () => {}, refreshUser: async () => {},
  };
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <AuthContext.Provider value={auth}>
          <UnitContext.Provider value={{ units: [demoUnit], activeUnit: { ...demoUnit, role }, setActiveUnitId: () => {} }}>
            <SupplyPanel familyId="fam_demo" memberId="mem_self" supplement={supplement} />
          </UnitContext.Provider>
        </AuthContext.Provider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return qc;
}

beforeEach(() => {
  vi.spyOn(globalThis, "fetch").mockImplementation(() => new Promise(() => {}));
});
// The stock dialog's unresolved attempt outlives the panel for the session: end the session
// after each test so one test's attempt never reaches the next.
afterEach(() => { cleanup(); window.dispatchEvent(new Event(LOCAL_PHI_CLEARED_EVENT)); vi.restoreAllMocks(); });

describe("the status line", () => {
  it.each([
    ["ok", {}],
    ["ok beyond the horizon", { days_left: null, enough_until: null, runs_out_on: null, beyond_horizon: true, on_hand: 400 }],
    ["as-needed ok", { as_needed: true, days_left: null, enough_until: null, runs_out_on: null, on_hand: 18 }],
    ["low", { status: "low", days_left: 5, on_hand: 10 }],
    ["low today", { status: "low", days_left: 0, on_hand: 1 }],
    ["out", { status: "out", days_left: 0, on_hand: 0, enough_until: "2026-11-30" }],
    ["enough", { status: "enough", days_left: null, enough_until: null }],
    ["paused", { status: "paused", days_left: null, enough_until: null }],
    ["needs_count", { status: "needs_count", on_hand: null, days_left: null, enough_until: null }],
  ] as [string, Partial<SupplyOut>][])("words %s through supplyLine", (_name, patch) => {
    const s = item(patch).supply!;
    mount(item(patch));
    expect(screen.getByText(supplyLine(s, s.enough_until ? short(s.enough_until) : null))).toBeTruthy();
  });

  it("never dates an out-of-supply line", () => {
    mount(item({ status: "out", on_hand: 0, enough_until: "2026-11-30", days_left: 4 }));
    expect(screen.getByText("Out of supply · refill or update the count")).toBeTruthy();
  });

  it.each([
    ["ok", "text-muted-foreground"],
    ["low", "text-ochre"],
    ["out", "text-destructive"],
  ] as const)("tones a %s line %s", (status, tone) => {
    const s = item({ status, days_left: status === "ok" ? 12 : 0 }).supply!;
    mount(item({ status, days_left: status === "ok" ? 12 : 0 }));
    expect(screen.getByText(supplyLine(s, s.enough_until ? short(s.enough_until) : null)).className).toContain(tone);
  });

  it("captions the last refill, else the count", () => {
    mount(item({ last_refill_at: "2026-11-03T10:00:00Z" }));
    expect(screen.getByText(supplyHistoryCaption(short("2026-11-03T10:00:00Z"), short("2026-11-01T09:00:00Z"))!)).toBeTruthy();
    cleanup();
    mount(item());
    expect(screen.getByText(supplyHistoryCaption(null, short("2026-11-01T09:00:00Z"))!)).toBeTruthy();
  });
});

describe("the history", () => {
  const rows = [
    event({ id: "r2", kind: "refill", quantity: 30, recorded_at: "2026-11-03T10:00:00Z", removable: true }),
    event({ id: "c2", kind: "count", quantity: 12, recorded_at: "2026-11-01T09:00:00Z", removable: true }),
    event({ id: "d1", kind: "dose_size", quantity: 1, recorded_at: "2026-11-01T09:00:00Z", removable: false }),
    event({ id: "r1", kind: "refill", quantity: 30, recorded_at: "2026-10-20T09:00:00Z", removable: false }),
    event({ id: "b1", kind: "rebase", quantity: 40, recorded_at: "2026-10-01T09:00:00Z", removable: false }),
  ];

  it("is read only once opened, and offers ✕ only on removable rows", async () => {
    const list = vi.spyOn(api, "listSupplyStock").mockResolvedValue(rows);
    mount(item());
    expect(list).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: SUPPLY_COPY.action_history }));
    const history = await screen.findByRole("list", { name: SUPPLY_COPY.history_title });
    expect(list).toHaveBeenCalledWith("fam_demo", "supp-1");
    expect(within(history).getAllByRole("listitem")).toHaveLength(5);
    expect(within(history).getByText("Carried over · 40 tablets on hand")).toBeTruthy();
    const removes = within(history).getAllByRole("button");
    expect(removes.map((b) => b.getAttribute("aria-label"))).toEqual([
      removeStockEventLabel("refill", 30, "tablet", short("2026-11-03T10:00:00Z")),
      removeStockEventLabel("count", 12, "tablet", short("2026-11-01T09:00:00Z")),
    ]);
    expect(screen.getByText(SUPPLY_COPY.history_note)).toBeTruthy();
  });

  it("words each row in the unit it was recorded in, never the item's", async () => {
    // The item now counts millilitres; the rows before the change were tablets.
    vi.spyOn(api, "listSupplyStock").mockResolvedValue([
      event({ id: "c3", kind: "count", quantity: 200, unit: "ml", recorded_at: "2026-11-05T09:00:00Z" }),
      // Contrived (a removable row is always in the current unit): pins that ✕ reads the row.
      event({ id: "r2", kind: "refill", quantity: 30, recorded_at: "2026-11-03T10:00:00Z", removable: true }),
      event({ id: "b1", kind: "rebase", quantity: 40, recorded_at: "2026-10-01T09:00:00Z" }),
    ]);
    mount(item({ unit: "ml" }));
    fireEvent.click(screen.getByRole("button", { name: SUPPLY_COPY.action_history }));
    const history = await screen.findByRole("list", { name: SUPPLY_COPY.history_title });
    expect(within(history).getByText(stockEventLine("count", 200, "ml"))).toBeTruthy();
    expect(within(history).getByText(stockEventLine("refill", 30, "tablet"))).toBeTruthy();
    expect(within(history).getByText("Carried over · 40 tablets on hand")).toBeTruthy();
    expect(within(history).getByRole("button").getAttribute("aria-label")).toBe(
      removeStockEventLabel("refill", 30, "tablet", short("2026-11-03T10:00:00Z")),
    );
  });

  it("says when there is nothing yet", async () => {
    vi.spyOn(api, "listSupplyStock").mockResolvedValue([]);
    mount(item());
    fireEvent.click(screen.getByRole("button", { name: SUPPLY_COPY.action_history }));
    expect(await screen.findByText(SUPPLY_COPY.history_empty)).toBeTruthy();
  });

  it("removes an entry, and a 404 on the client's own retry counts as done", async () => {
    const list = vi.spyOn(api, "listSupplyStock").mockResolvedValue(rows);
    const remove = vi.spyOn(api, "deleteSupplyStock").mockRejectedValue(new ApiError(404, "Not found", undefined, true));
    const error = vi.spyOn(toast, "error");
    mount(item());
    fireEvent.click(screen.getByRole("button", { name: SUPPLY_COPY.action_history }));
    fireEvent.click(await screen.findByRole("button", { name: removeStockEventLabel("refill", 30, "tablet", short("2026-11-03T10:00:00Z")) }));
    await waitFor(() => expect(remove).toHaveBeenCalledWith("fam_demo", "supp-1", "r2"));
    await waitFor(() => expect(list).toHaveBeenCalledTimes(2));
    expect(error).not.toHaveBeenCalled();
  });

  it("shows a locked entry's refusal and re-reads the history", async () => {
    const list = vi.spyOn(api, "listSupplyStock").mockResolvedValue(rows);
    vi.spyOn(api, "deleteSupplyStock").mockRejectedValue(new ApiError(409, "That entry can't be removed.", { code: "supply_event_locked" }, true));
    const error = vi.spyOn(toast, "error");
    mount(item());
    fireEvent.click(screen.getByRole("button", { name: SUPPLY_COPY.action_history }));
    fireEvent.click(await screen.findByRole("button", { name: removeStockEventLabel("count", 12, "tablet", short("2026-11-01T09:00:00Z")) }));
    await waitFor(() => expect(error).toHaveBeenCalledWith("That entry can't be removed."));
    await waitFor(() => expect(list).toHaveBeenCalledTimes(2));
  });
});

describe("roles", () => {
  it("a viewer sees the line and the history, with no buttons that write", async () => {
    vi.spyOn(api, "listSupplyStock").mockResolvedValue([event({ id: "c1", removable: true })]);
    mount(item(), "viewer");
    expect(screen.getByText(supplyLine(item().supply!, short(SUPPLY.enough_until!)))).toBeTruthy();
    expect(screen.queryByRole("button", { name: SUPPLY_COPY.action_refill })).toBeNull();
    expect(screen.queryByRole("button", { name: SUPPLY_COPY.action_count })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: SUPPLY_COPY.action_history }));
    const history = await screen.findByRole("list", { name: SUPPLY_COPY.history_title });
    expect(within(history).queryAllByRole("button")).toEqual([]);
  });
});

describe("Refilled and Count…", () => {
  it("a refill posts {kind: refill, quantity: 30} with an Idempotency-Key, prefilled from the pack size", async () => {
    const record = vi.spyOn(api, "recordSupplyStock").mockResolvedValue(item({ on_hand: 53 }));
    mount(item());
    fireEvent.click(screen.getByRole("button", { name: SUPPLY_COPY.action_refill }));
    const dialog = await screen.findByRole("dialog", { name: SUPPLY_COPY.refill_title });
    expect((within(dialog).getByLabelText(SUPPLY_COPY.refill_field) as HTMLInputElement).value).toBe("30");
    fireEvent.click(within(dialog).getByRole("button", { name: SUPPLY_COPY.refill_button }));
    await waitFor(() => expect(record).toHaveBeenCalledOnce());
    expect(record.mock.calls[0].slice(0, 3)).toEqual(["fam_demo", "supp-1", { kind: "refill", quantity: 30, expected_unit: "tablet" }]);
    expect(record.mock.calls[0][3]?.idempotencyKey).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("a refill must add something; a count may be 0", async () => {
    const record = vi.spyOn(api, "recordSupplyStock").mockResolvedValue(item({ on_hand: 0 }));
    mount(item({ pack_size: null }));
    fireEvent.click(screen.getByRole("button", { name: SUPPLY_COPY.action_refill }));
    let dialog = await screen.findByRole("dialog", { name: SUPPLY_COPY.refill_title });
    const amount = within(dialog).getByLabelText(SUPPLY_COPY.refill_field) as HTMLInputElement;
    expect(amount.value).toBe("");
    fireEvent.change(amount, { target: { value: "0" } });
    expect(within(dialog).getByText(SUPPLY_COPY.err_refill)).toBeTruthy();
    expect((within(dialog).getByRole("button", { name: SUPPLY_COPY.refill_button }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.keyDown(dialog, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    fireEvent.click(screen.getByRole("button", { name: SUPPLY_COPY.action_count }));
    dialog = await screen.findByRole("dialog", { name: SUPPLY_COPY.count_title });
    fireEvent.change(within(dialog).getByLabelText(SUPPLY_COPY.count_field), { target: { value: "0" } });
    fireEvent.click(within(dialog).getByRole("button", { name: SUPPLY_COPY.count_button }));
    await waitFor(() => expect(record).toHaveBeenCalledOnce());
    expect(record.mock.calls[0][2]).toEqual({ kind: "count", quantity: 0, expected_unit: "tablet" });
  });

  it("a refill refused because tracking was switched off elsewhere says so, in the server's words", async () => {
    const message = "Supply tracking is off for this item.";
    vi.spyOn(api, "recordSupplyStock").mockRejectedValue(
      new ApiError(409, message, { code: "supply_not_tracked", message }, true),
    );
    mount(item());
    fireEvent.click(screen.getByRole("button", { name: SUPPLY_COPY.action_refill }));
    const dialog = await screen.findByRole("dialog", { name: SUPPLY_COPY.refill_title });
    fireEvent.click(within(dialog).getByRole("button", { name: SUPPLY_COPY.refill_button }));
    expect(await within(dialog).findByText((text) => text.startsWith(message))).toBeTruthy();
  });
});

// 30 typed as tablets must not be recorded as 30 ml. TWIN: Android SupplyPanelTest / iOS SupplyPanelTests.
describe("a unit changed on another device", () => {
  it("keeps the unit the amount was typed in, says it changed, and saves the checked amount in the new one", async () => {
    const message = "This item is now counted in another unit. Check the amount, then save again.";
    const record = vi.spyOn(api, "recordSupplyStock")
      .mockRejectedValueOnce(new ApiError(409, message, { code: "supply_unit_changed", message, unit: "ml" }, true))
      .mockResolvedValue(item({ unit: "ml" }));
    mount(item());
    fireEvent.click(screen.getByRole("button", { name: SUPPLY_COPY.action_refill }));
    const dialog = await screen.findByRole("dialog", { name: SUPPLY_COPY.refill_title });
    const name = item().name;
    expect(within(dialog).getByText(stockDialogDescription(name, "tablet"))).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: SUPPLY_COPY.refill_button }));
    expect(await within(dialog).findByText(message)).toBeTruthy();
    expect(within(dialog).getByText(stockDialogDescription(name, "ml"))).toBeTruthy();
    expect(within(dialog).queryByRole("button", { name: "Retry" })).toBeNull();
    fireEvent.change(within(dialog).getByLabelText(SUPPLY_COPY.refill_field), { target: { value: "200" } });
    fireEvent.click(within(dialog).getByRole("button", { name: SUPPLY_COPY.refill_button }));
    await waitFor(() => expect(record).toHaveBeenCalledTimes(2));
    expect(record.mock.calls.map((c) => c[2])).toEqual([
      { kind: "refill", quantity: 30, expected_unit: "tablet" }, { kind: "refill", quantity: 200, expected_unit: "ml" },
    ]);
    expect(record.mock.calls[1][3]?.idempotencyKey).toBe(record.mock.calls[0][3]?.idempotencyKey);
  });
});

// A refill whose answer was lost must not be recorded twice because the person left the page
// and came back. The attempt is held in memory for the session, per item (useFormWrite
// `retainAcrossUnmount`). TWIN: Android MainViewModel.supplyMemoryFor / iOS CreateSubmitStore.
describe("an unresolved refill outlives the panel", () => {
  const UNKNOWN = "We couldn't confirm whether this was saved. Your details are still here.";
  async function loseRefill(record: ReturnType<typeof vi.spyOn>, quantity = "28") {
    fireEvent.click(screen.getByRole("button", { name: SUPPLY_COPY.action_refill }));
    const dialog = await screen.findByRole("dialog", { name: SUPPLY_COPY.refill_title });
    fireEvent.change(within(dialog).getByLabelText(SUPPLY_COPY.refill_field), { target: { value: quantity } });
    fireEvent.click(within(dialog).getByRole("button", { name: SUPPLY_COPY.refill_button }));
    await waitFor(() => expect(record).toHaveBeenCalledOnce());
    expect(await within(dialog).findByText(UNKNOWN)).toBeTruthy();
  }

  it("back on the page, Refilled shows the attempt as sent and Retry sends the same key", async () => {
    const record = vi.spyOn(api, "recordSupplyStock")
      .mockRejectedValueOnce(new NetworkError()).mockResolvedValue(item({ on_hand: 51 }));
    mount(item());
    await loseRefill(record);
    cleanup(); // Navigation away: the whole panel unmounts.
    mount(item());
    // Count… opens the unresolved refill too: one attempt per item, whichever button.
    fireEvent.click(screen.getByRole("button", { name: SUPPLY_COPY.action_count }));
    const dialog = await screen.findByRole("dialog", { name: SUPPLY_COPY.refill_title });
    expect(within(dialog).getByText(UNKNOWN)).toBeTruthy();
    const amount = within(dialog).getByLabelText(SUPPLY_COPY.refill_field) as HTMLInputElement;
    expect(amount.value).toBe("28");
    expect(amount.closest("fieldset")?.disabled).toBe(true); // frozen: the attempt as it was sent
    fireEvent.click(within(dialog).getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(record).toHaveBeenCalledTimes(2));
    expect(record.mock.calls[1][2]).toEqual({ kind: "refill", quantity: 28, expected_unit: "tablet" });
    expect(record.mock.calls[1][3]?.idempotencyKey).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(record.mock.calls[1][3]?.idempotencyKey).toBe(record.mock.calls[0][3]?.idempotencyKey);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("a refused refill left with its page doesn't come back as the count", async () => {
    const message = "This item is now counted in another unit. Check the amount, then save again.";
    vi.spyOn(api, "recordSupplyStock")
      .mockRejectedValueOnce(new ApiError(409, message, { code: "supply_unit_changed", message, unit: "ml" }, true));
    mount(item());
    fireEvent.click(screen.getByRole("button", { name: SUPPLY_COPY.action_refill }));
    const refill = await screen.findByRole("dialog", { name: SUPPLY_COPY.refill_title });
    fireEvent.click(within(refill).getByRole("button", { name: SUPPLY_COPY.refill_button }));
    expect(await within(refill).findByText(message)).toBeTruthy();
    cleanup();
    mount(item({ unit: "ml" }));
    fireEvent.click(screen.getByRole("button", { name: SUPPLY_COPY.action_count }));
    const count = await screen.findByRole("dialog", { name: SUPPLY_COPY.count_title });
    expect((within(count).getByLabelText(SUPPLY_COPY.count_field) as HTMLInputElement).value).toBe("");
    expect(within(count).queryByText(message)).toBeNull();
  });

  it("is held per item: another item of the same person starts afresh", async () => {
    const record = vi.spyOn(api, "recordSupplyStock")
      .mockRejectedValueOnce(new NetworkError()).mockResolvedValue(item({ on_hand: 53 }));
    mount(item());
    await loseRefill(record);
    cleanup();
    mount({ ...item(), id: "supp-2", name: "Lisinopril" });
    fireEvent.click(screen.getByRole("button", { name: SUPPLY_COPY.action_refill }));
    const dialog = await screen.findByRole("dialog", { name: SUPPLY_COPY.refill_title });
    expect(within(dialog).queryByText(UNKNOWN)).toBeNull();
    expect((within(dialog).getByLabelText(SUPPLY_COPY.refill_field) as HTMLInputElement).value).toBe("30");
    fireEvent.click(within(dialog).getByRole("button", { name: SUPPLY_COPY.refill_button }));
    await waitFor(() => expect(record).toHaveBeenCalledTimes(2));
    expect(record.mock.calls[1].slice(1, 3)).toEqual(["supp-2", { kind: "refill", quantity: 30, expected_unit: "tablet" }]);
    expect(record.mock.calls[1][3]?.idempotencyKey).not.toBe(record.mock.calls[0][3]?.idempotencyKey);
  });

  it("ends with the session", async () => {
    const record = vi.spyOn(api, "recordSupplyStock").mockRejectedValueOnce(new NetworkError());
    mount(item());
    await loseRefill(record);
    cleanup();
    window.dispatchEvent(new Event(LOCAL_PHI_CLEARED_EVENT));
    mount(item());
    fireEvent.click(screen.getByRole("button", { name: SUPPLY_COPY.action_refill }));
    const dialog = await screen.findByRole("dialog", { name: SUPPLY_COPY.refill_title });
    expect(within(dialog).queryByText(UNKNOWN)).toBeNull();
    expect((within(dialog).getByLabelText(SUPPLY_COPY.refill_field) as HTMLInputElement).value).toBe("30");
  });
});
