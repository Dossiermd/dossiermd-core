import "@testing-library/jest-dom/vitest";
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ApiError } from "@/lib/api";
import { formatLocal } from "@/lib/secopsLabels";
import { BlockDialog } from "./BlockDialog";

const KEY = "ab".repeat(32);
const ALERT = "00000000-0000-4000-8000-000000000031";
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const mocks = vi.hoisted(() => ({ stepUp: vi.fn(), blockPreview: vi.fn(), createBlock: vi.fn(), toast: vi.fn() }));
vi.mock("@/lib/secopsApi", () => ({
  secopsApi: { blockPreview: mocks.blockPreview, createBlock: mocks.createBlock },
}));
vi.mock("@/components/OperatorStepUp", () => ({ useStepUp: () => mocks.stepUp }));
vi.mock("@/components/Toast", () => ({ toast: mocks.toast }));

const COMPLETE = {
  level: "network",
  network_key: KEY,
  label: "net-abababab",
  accounts_seen_lower_bound: 4,
  coverage_days: 9,
  coverage_complete: true,
  confirmation_phrase: null,
};
const SHORT = { ...COMPLETE, coverage_days: 2, coverage_complete: false, confirmation_phrase: "block with no data" };
const BLOCK = {
  id: "00000000-0000-4000-8000-000000000032",
  level: "network",
  network_key: KEY,
  label: "net-abababab",
  alert_id: ALERT,
  created_at: "2026-11-05T14:03:22Z",
  expires_at: "2026-11-05T15:03:22Z",
  lifted_at: null,
  enforced: true,
};

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

async function open(preview: unknown, alertId?: string, level: "network" | "coarse" = "network") {
  mocks.blockPreview.mockResolvedValue(preview);
  const onClose = vi.fn();
  const onDone = vi.fn();
  render(<BlockDialog open level={level} networkKey={KEY} alertId={alertId} onClose={onClose} onDone={onDone} />);
  await screen.findByText("net-abababab");
  return { onClose, onDone };
}

const confirmButton = () => screen.getByRole("button", { name: "Block network" });

it("previews this level's key, with lower-bound copy and the IPv6 note", async () => {
  await open(COMPLETE, ALERT, "coarse");
  expect(mocks.blockPreview).toHaveBeenCalledWith("coarse", KEY);
  expect(screen.getByText("4")).toBeInTheDocument();
  expect(screen.getByText("This count is a lower bound.")).toBeInTheDocument();
  expect(screen.getByText("An IPv6 /64 is easy to step around.")).toBeInTheDocument();
});

it("says a key does not carry across levels and identity-blind installs refuse nobody", async () => {
  await open(COMPLETE);
  expect(screen.getByText(/can't be used for a block at the other level/)).toBeInTheDocument();
  expect(screen.getByText(/can't verify client addresses, a block refuses nobody/)).toBeInTheDocument();
});

it("offers three durations only, with no permanent option", async () => {
  await open(COMPLETE);
  const options = within(screen.getByLabelText("Duration")).getAllByRole("option");
  expect(options.map((o) => (o as HTMLOptionElement).value)).toEqual(["1h", "24h", "7d"]);
  expect(screen.queryByText(/permanent/i)).not.toBeInTheDocument();
});

it("under-coverage requires typing the phrase", async () => {
  mocks.stepUp.mockImplementation((_p, _t, _a, mutate) => mutate("receipt-1"));
  mocks.createBlock.mockResolvedValue(BLOCK);
  await open(SHORT, ALERT);
  expect(screen.getByText(/No data yet/)).toBeInTheDocument();
  expect(confirmButton()).toBeDisabled();
  await userEvent.type(screen.getByLabelText(/Type "block with no data"/), "block with no dat");
  expect(confirmButton()).toBeDisabled();
  await userEvent.type(screen.getByLabelText(/Type "block with no data"/), "a");
  expect(confirmButton()).toBeEnabled();
  await userEvent.click(confirmButton());
  expect(mocks.createBlock).toHaveBeenCalledWith(
    {
      target: ALERT,
      alert_id: ALERT,
      level: "network",
      network_key: KEY,
      duration: "1h",
      confirmation: "block with no data",
    },
    "receipt-1",
  );
});

it("a key no event carried shows as the warning", async () => {
  await open({ ...SHORT, coverage_days: 0, accounts_seen_lower_bound: 0 });
  expect(screen.getByText(/No data yet.*no event has carried this key/)).toBeInTheDocument();
  expect(screen.getByLabelText(/Type "block with no data"/)).toBeInTheDocument();
});

it("an unknown account count never reads as a number", async () => {
  await open({ ...SHORT, coverage_days: 9, accounts_seen_lower_bound: null });
  expect(screen.getByText("Unknown")).toBeInTheDocument();
  expect(screen.getByText(/No data yet.*account count is unavailable/)).toBeInTheDocument();
});

it("a complete preview sends no confirmation", async () => {
  mocks.stepUp.mockImplementation((_p, _t, _a, mutate) => mutate("receipt-1"));
  mocks.createBlock.mockResolvedValue(BLOCK);
  const { onClose, onDone } = await open(COMPLETE, ALERT);
  await userEvent.selectOptions(screen.getByLabelText("Duration"), "24h");
  await userEvent.click(confirmButton());
  expect(mocks.stepUp).toHaveBeenCalledWith("security_response", ALERT, "block this network", expect.any(Function));
  expect(mocks.createBlock).toHaveBeenCalledWith(
    { target: ALERT, alert_id: ALERT, level: "network", network_key: KEY, duration: "24h", confirmation: null },
    "receipt-1",
  );
  await waitFor(() => expect(onDone).toHaveBeenCalledOnce());
  expect(onClose).toHaveBeenCalledOnce();
  expect(mocks.toast).toHaveBeenCalledWith(`Blocked until 2026-11-05 15:03:22 UTC (${formatLocal("2026-11-05T15:03:22Z")}).`);
});

it("step-up target is a minted UUID with no alert", async () => {
  mocks.stepUp.mockImplementation((_p, _t, _a, mutate) => mutate("receipt-1"));
  mocks.createBlock.mockResolvedValue(BLOCK);
  await open(COMPLETE);
  await userEvent.click(confirmButton());
  const target = mocks.stepUp.mock.calls[0][1];
  expect(target).toMatch(UUID);
  expect(mocks.createBlock.mock.calls[0][0]).toMatchObject({ target, alert_id: null });
});

it("cancelling step-up changes nothing", async () => {
  mocks.stepUp.mockResolvedValue(undefined);
  const { onClose, onDone } = await open(COMPLETE, ALERT);
  await userEvent.click(confirmButton());
  await waitFor(() => expect(confirmButton()).toBeEnabled());
  expect(mocks.createBlock).not.toHaveBeenCalled();
  expect(onDone).not.toHaveBeenCalled();
  expect(onClose).not.toHaveBeenCalled();
});

it("a refusal shows its refusalMessage", async () => {
  mocks.stepUp.mockRejectedValue(new ApiError(409, "block_active", true));
  const { onDone } = await open(COMPLETE, ALERT);
  await userEvent.click(confirmButton());
  expect(await screen.findByRole("alert")).toHaveTextContent("This network is already blocked.");
  expect(onDone).not.toHaveBeenCalled();
});

it("coverage lost since the preview brings up the phrase", async () => {
  mocks.stepUp.mockRejectedValue(new ApiError(422, "coverage_confirmation_required", true));
  await open(COMPLETE, ALERT);
  mocks.blockPreview.mockResolvedValue(SHORT);
  await userEvent.click(confirmButton());
  expect(await screen.findByLabelText(/Type "block with no data"/)).toBeInTheDocument();
});

it("a failed preview offers no block", async () => {
  mocks.blockPreview.mockRejectedValue(new ApiError(503, "Request failed (503)", true));
  render(<BlockDialog open level="network" networkKey={KEY} onClose={vi.fn()} onDone={vi.fn()} />);
  expect(await screen.findByRole("alert")).toHaveTextContent("Request failed (503)");
  expect(screen.queryByRole("button", { name: "Block network" })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
});

it("stays open while step-up is being prepared, so a finished action keeps its result", async () => {
  let finish: (value: unknown) => void = () => {};
  mocks.stepUp.mockReturnValue(new Promise((resolve) => (finish = resolve)));
  const { onClose } = await open(COMPLETE, ALERT);
  await userEvent.click(screen.getByRole("button", { name: "Block network" }));
  const cancel = screen.getByRole("button", { name: "Cancel" });
  expect(cancel).toBeDisabled();
  await userEvent.click(screen.getByRole("button", { name: "Close" }));
  await userEvent.keyboard("{Escape}");
  fireEvent.click(screen.getByRole("dialog").parentElement as HTMLElement);
  expect(onClose).not.toHaveBeenCalled();
  finish(BLOCK);
  await waitFor(() => expect(onClose).toHaveBeenCalledOnce());
  expect(mocks.toast).toHaveBeenCalledOnce();
});

it("can be dismissed again once step-up is cancelled", async () => {
  mocks.stepUp.mockResolvedValue(undefined);
  const { onClose } = await open(COMPLETE, ALERT);
  await userEvent.click(screen.getByRole("button", { name: "Block network" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Cancel" })).toBeEnabled());
  await userEvent.keyboard("{Escape}");
  expect(onClose).toHaveBeenCalledOnce();
});
