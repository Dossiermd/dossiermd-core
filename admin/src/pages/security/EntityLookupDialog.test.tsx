import "@testing-library/jest-dom/vitest";
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { EntityLookupDialog } from "./EntityLookupDialog";

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const mocks = vi.hoisted(() => ({ stepUp: vi.fn(), lookupEntity: vi.fn() }));
vi.mock("@/lib/secopsApi", () => ({ secopsApi: { lookupEntity: mocks.lookupEntity } }));
vi.mock("@/components/OperatorStepUp", () => ({ useStepUp: () => mocks.stepUp }));

const ENTITY = { entity_type: "network", entity_key: "ab", label: "net-ab", account: null, network: null, token_id: null, open_alerts: [] };

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function open() {
  const onClose = vi.fn();
  const onResult = vi.fn();
  render(<EntityLookupDialog open onClose={onClose} onResult={onResult} />);
  return { onClose, onResult };
}

const submit = () => screen.getByRole("button", { name: "Look up" });

it("needs a value and a closed reason", async () => {
  open();
  expect(submit()).toBeDisabled();
  await userEvent.type(screen.getByLabelText("Email address"), "a@example.test");
  expect(submit()).toBeDisabled();
  const reasons = within(screen.getByLabelText("Reason")).getAllByRole("option");
  expect(reasons.map((o) => (o as HTMLOptionElement).value)).toEqual([
    "",
    "user_report",
    "incident",
    "support_ticket",
    "legal_request",
  ]);
  await userEvent.selectOptions(screen.getByLabelText("Reason"), "incident");
  expect(submit()).toBeEnabled();
  expect(screen.queryByRole("textbox", { name: /note/i })).not.toBeInTheDocument();
});

it("steps up against a client-minted target, and onResult receives the entity", async () => {
  mocks.stepUp.mockImplementation((_p, _t, _a, mutate) => mutate("receipt-1"));
  mocks.lookupEntity.mockResolvedValue(ENTITY);
  const { onResult } = open();
  await userEvent.selectOptions(screen.getByLabelText("Look up by"), "ip");
  await userEvent.type(screen.getByLabelText("IP address"), " 203.0.113.9 ");
  await userEvent.selectOptions(screen.getByLabelText("Reason"), "user_report");
  await userEvent.click(submit());
  const [purpose, target] = mocks.stepUp.mock.calls[0];
  expect(purpose).toBe("security_response");
  expect(target).toMatch(UUID);
  expect(mocks.lookupEntity).toHaveBeenCalledWith(
    { target, kind: "ip", value: "203.0.113.9", reason: "user_report" },
    "receipt-1",
  );
  await waitFor(() => expect(onResult).toHaveBeenCalledWith(ENTITY));
});

it("cancelling step-up looks nothing up", async () => {
  mocks.stepUp.mockResolvedValue(undefined);
  const { onResult } = open();
  await userEvent.type(screen.getByLabelText("Email address"), "a@example.test");
  await userEvent.selectOptions(screen.getByLabelText("Reason"), "incident");
  await userEvent.click(submit());
  await waitFor(() => expect(submit()).toBeEnabled());
  expect(mocks.lookupEntity).not.toHaveBeenCalled();
  expect(onResult).not.toHaveBeenCalled();
});

it("a refusal shows its refusalMessage", async () => {
  mocks.stepUp.mockRejectedValue(new Error("invalid_lookup"));
  const { onResult } = open();
  await userEvent.type(screen.getByLabelText("Email address"), "nope");
  await userEvent.selectOptions(screen.getByLabelText("Reason"), "incident");
  await userEvent.click(submit());
  expect(await screen.findByRole("alert")).toHaveTextContent("Enter a valid email address or IP address.");
  expect(onResult).not.toHaveBeenCalled();
});
