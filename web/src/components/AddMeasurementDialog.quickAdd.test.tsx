import { pickedMeasurement } from "@/test/pickMeasurement";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { toast } from "sonner";
import type { Measurement, Member } from "@/lib/types";
import { AddMeasurementDialog } from "./AddMeasurementDialog";

const state = vi.hoisted(() => ({
  createMeasurement: vi.fn(),
  listMeasurements: vi.fn(),
  listLatestMeasurements: vi.fn(),
  navigate: vi.fn(),
  epoch: 1,
}));

vi.mock("@/lib/api", () => ({
  ApiError: class ApiError extends Error {},
  sessionEpoch: () => state.epoch,
  LOCAL_PHI_CLEARED_EVENT: "dm-local-phi-cleared",
  api: {
    createMeasurement: state.createMeasurement,
    listMeasurements: state.listMeasurements,
    listLatestMeasurements: state.listLatestMeasurements,
    getMeasurementBounds: async () => [],
  },
}));
vi.mock("@/providers/AuthProvider", () => ({
  useAuth: () => ({ user: { id: "u1", unit_system: "metric" } }),
}));
vi.mock("react-router-dom", async (orig) => ({
  ...(await orig<typeof import("react-router-dom")>()),
  useNavigate: () => state.navigate,
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

// A quick-add reading silently went to
// the caller's own person while the Measurements page showed someone else, offered no custom
// names, and its toast gave no way to find the reading.

const mia = { id: "m1", display_name: "Mia" } as Member;
const sam = { id: "m2", display_name: "Sam" } as Member;

const reading = (member_id: string, custom_metric: string) =>
  ({ id: `r-${custom_metric}`, member_id, metric_type: "other", custom_metric }) as Measurement;

function open(props: Partial<Parameters<typeof AddMeasurementDialog>[0]> = {}) {
  const qc = new QueryClient({
    defaultOptions: { mutations: { retry: false }, queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={qc}>
      <AddMeasurementDialog
        familyId="f1"
        member={mia}
        open
        hideTrigger
        onOpenChange={() => {}}
        {...props}
      />
    </QueryClientProvider>,
  );
  return screen.getByRole("dialog");
}

const person = () => screen.getByLabelText("Person") as HTMLSelectElement;
const save = (dialog: HTMLElement) =>
  fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

/** The success toast's text, its action, and where that action went once clicked. */
async function successToast() {
  await waitFor(() => expect(toast.success).toHaveBeenCalledTimes(1));
  const [text, opts] = vi.mocked(toast.success).mock.calls[0];
  const { action } = opts as { action: { label: string; onClick: () => void } };
  action.onClick();
  return { text, label: action.label, to: new URL(state.navigate.mock.calls[0][0], "http://x") };
}

beforeEach(() => {
  state.epoch = 1;
  state.createMeasurement.mockImplementation(async (_f: string, body: Record<string, unknown>) => ({
    id: "new",
    ...body,
  }));
  state.listMeasurements.mockResolvedValue([]);
  state.listLatestMeasurements.mockImplementation(async (_f: string, p: { member_id: string }) =>
    p.member_id === "m2" ? [reading("m2", "Peak flow")] : [reading("m1", "keytones")],
  );
});

afterEach(() => {
  cleanup();
  localStorage.clear();
  state.createMeasurement.mockReset();
  state.listMeasurements.mockReset();
  state.listLatestMeasurements.mockReset();
  state.navigate.mockReset();
  vi.mocked(toast.success).mockReset();
  vi.mocked(toast.error).mockReset();
});

describe("AddMeasurementDialog", () => {
  it("clears quick-add details on session teardown and ignores the old save's answer", async () => {
    let resolve!: (value: unknown) => void;
    state.createMeasurement.mockImplementation(() => new Promise((done) => { resolve = done; }));
    const onOpenChange = vi.fn();
    const dialog = open({ members: [mia, sam], onOpenChange });
    fireEvent.change(person(), { target: { value: "m2" } });
    fireEvent.change(within(dialog).getByLabelText("Value"), { target: { value: "72" } });
    save(dialog);
    await waitFor(() => expect(state.createMeasurement).toHaveBeenCalledTimes(1));

    state.epoch++;
    fireEvent(window, new Event("dm-local-phi-cleared"));
    expect((within(dialog).getByLabelText("Value") as HTMLInputElement).value).toBe("");
    await act(async () => resolve({ id: "saved", ...state.createMeasurement.mock.calls[0][1] }));
    expect(toast.success).not.toHaveBeenCalled();
    expect(onOpenChange).not.toHaveBeenCalled();
    expect(state.navigate).not.toHaveBeenCalled();
  });

  it("names the person when there is no person picker", () => {
    const dialog = open();
    expect(within(dialog).queryByLabelText("Person")).toBeNull();
    expect(within(dialog).getByText(/For Mia\./)).toBeTruthy();
  });

  it("defaults the person picker to the passed member and logs for the one chosen", async () => {
    const dialog = open({ members: [mia, sam] });
    expect(person().value).toBe("m1");
    fireEvent.change(person(), { target: { value: "m2" } });
    fireEvent.change(within(dialog).getByLabelText("Value"), { target: { value: "72" } });
    save(dialog);

    await waitFor(() => expect(state.createMeasurement).toHaveBeenCalledTimes(1));
    expect(state.createMeasurement.mock.calls[0][1]).toMatchObject({ member_id: "m2" });
  });

  it("suggests the chosen person's existing custom names", async () => {
    const dialog = open({ members: [mia, sam], defaultMetric: "other" });
    const name = within(dialog).getByLabelText("Measurement name");
    fireEvent.change(name, { target: { value: "ke" } });
    expect(await screen.findByRole("option", { name: "keytones" })).toBeTruthy();
    expect(state.listLatestMeasurements).toHaveBeenCalledWith("f1", { member_id: "m1", active_days: 3650 });

    fireEvent.change(person(), { target: { value: "m2" } });
    fireEvent.change(name, { target: { value: "pe" } });
    expect(await screen.findByRole("option", { name: "Peak flow" })).toBeTruthy();
    fireEvent.change(name, { target: { value: "ke" } });
    expect(screen.queryByRole("option", { name: "keytones" })).toBeNull();
  });

  it("opens on the page's current series, even one chosen while it was closed", () => {
    // The Measurements page keeps the dialog mounted in its header while the user switches
    // tabs, so the defaults it was FIRST rendered with are stale by the time it opens.
    const qc = new QueryClient();
    const ui = (props: Partial<Parameters<typeof AddMeasurementDialog>[0]>) => (
      <QueryClientProvider client={qc}>
        <AddMeasurementDialog familyId="f1" member={mia} hideTrigger {...props} />
      </QueryClientProvider>
    );
    const { rerender } = render(ui({ open: false, defaultMetric: "weight" }));
    rerender(ui({ open: true, defaultMetric: "other", defaultCustom: "keytones" }));
    const dialog = screen.getByRole("dialog");
    expect(pickedMeasurement()).toBe("other:keytones");
    expect(within(dialog).queryByLabelText("Measurement name")).toBeNull();
  });

  it("toasts the person and series, with a View link to that chart", async () => {
    const dialog = open({ members: [mia, sam], defaultMetric: "other" });
    fireEvent.change(within(dialog).getByLabelText("Measurement name"), {
      target: { value: "keytones" },
    });
    fireEvent.change(within(dialog).getByLabelText("Value"), { target: { value: "1.2" } });
    save(dialog);

    const { text, label, to } = await successToast();
    expect(text).toBe("Keytones logged for Mia");
    expect(label).toBe("View");
    expect(to.pathname).toBe("/measurements/m1");
    expect(to.searchParams.get("metric")).toBe("other:keytones");
  });

  it("links to the spelling the server stored, not the one typed", async () => {
    // The server folds "ketones " onto an existing "Ketones" series.
    state.createMeasurement.mockResolvedValue({
      ...reading("m1", "Ketones"),
      id: "new",
    });
    const dialog = open({ defaultMetric: "other" });
    fireEvent.change(within(dialog).getByLabelText("Measurement name"), {
      target: { value: "ketones " },
    });
    fireEvent.change(within(dialog).getByLabelText("Value"), { target: { value: "1.2" } });
    save(dialog);

    const { text, to } = await successToast();
    expect(text).toBe("Ketones logged for Mia");
    expect(to.searchParams.get("metric")).toBe("other:Ketones");
  });

  it("measures a big jump against the PICKED person's own previous reading", async () => {
    // The dialog's previous-reading lookup follows the person picker, so
    // Sam's "44" is read against Sam's 20 kg (a likely lb slip), never against Mia's 82.5 kg.
    const at = new Date().toISOString();
    state.listMeasurements.mockImplementation(async (_f: string, p: { member_id: string; metric_type?: string }) =>
      p.metric_type === "weight"
        ? [
            {
              id: `w-${p.member_id}`,
              member_id: p.member_id,
              metric_type: "weight",
              value: p.member_id === "m2" ? 20 : 82.5,
              canonical_value:p.member_id === "m2" ? 20 : 82.5,canonical_value2:null,canonical_unit:"kg",canonical_status:"ready",canonical_version:1,
              unit: "kg",
              measured_at: at,
            } as Measurement,
          ]
        : [],
    );
    const dialog = open({ members: [mia, sam] });
    fireEvent.change(person(), { target: { value: "m2" } });
    fireEvent.change(within(dialog).getByLabelText("Value"), { target: { value: "44" } });

    expect(await within(dialog).findByText(/Did you mean 44 lb\?/)).toBeTruthy();
    expect(state.listMeasurements).toHaveBeenCalledWith("f1", {
      member_id: "m2",
      metric_type: "weight",
      limit: 1,
    });
    save(dialog); // acknowledges only
    expect(state.createMeasurement).not.toHaveBeenCalled();
  });
});
