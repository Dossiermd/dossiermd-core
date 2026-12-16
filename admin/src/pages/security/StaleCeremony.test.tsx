// A direct `useStepUp` caller's abandoned ceremony, on the real provider.
import "@testing-library/jest-dom/vitest";
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { OperatorStepUpProvider } from "@/components/OperatorStepUp";
import { ResponseTab } from "./ResponseTab";
import { SecureAccountDialog } from "./SecureAccountDialog";

const USER = "00000000-0000-4000-8000-000000000011";
const BLOCK = {
  id: "00000000-0000-4000-8000-0000000000b1",
  level: "network",
  network_key: "ab".repeat(32),
  label: "net-abababab",
  alert_id: null,
  created_at: "2026-11-05T14:03:22Z",
  expires_at: "2026-11-06T14:03:22Z",
  lifted_at: null,
  enforced: true,
};
const mocks = vi.hoisted(() => ({
  blocks: vi.fn(),
  liftBlock: vi.fn(),
  secureAccount: vi.fn(),
  lookupEntity: vi.fn(),
  blockPreview: vi.fn(),
  createBlock: vi.fn(),
  toast: vi.fn(),
  stepUpOptions: vi.fn(),
  stepUpComplete: vi.fn(),
  assert: vi.fn(),
}));
vi.mock("@/lib/secopsApi", () => ({ secopsApi: mocks }));
vi.mock("@/components/Toast", () => ({ toast: mocks.toast }));
vi.mock("@/lib/api", async (importActual) => {
  const real = await importActual<typeof import("@/lib/api")>();
  return {
    ...real,
    assertOperatorPasskey: mocks.assert,
    api: { ...real.api, stepUpOptions: mocks.stepUpOptions, stepUpComplete: mocks.stepUpComplete },
  };
});
afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});

const tick = () => new Promise((resolve) => setTimeout(resolve, 0));
const promptCancel = () =>
  userEvent.click(
    within(screen.getByRole("dialog", { name: "Confirm it's you" })).getByRole("button", { name: "Cancel" }),
  );

async function cancelledLift(withDialog: boolean) {
  mocks.blocks.mockResolvedValue({ items: [BLOCK], history: [] });
  mocks.stepUpOptions.mockResolvedValue({ challenge_id: "c" });
  mocks.stepUpComplete.mockResolvedValue("receipt-1");
  mocks.liftBlock.mockResolvedValue(true);
  let answer: (value: unknown) => void = () => {};
  mocks.assert.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)));
  render(
    <MemoryRouter>
      <OperatorStepUpProvider>
        <ResponseTab />
        {withDialog && <SecureAccountDialog open userId={USER} onClose={vi.fn()} onDone={vi.fn()} />}
      </OperatorStepUpProvider>
    </MemoryRouter>,
  );
  await userEvent.click(await screen.findByRole("button", { name: `Lift block on ${BLOCK.label}` }));
  await userEvent.click(await screen.findByRole("button", { name: "Use passkey" }));
  await promptCancel();
  return (value: unknown) => answer(value);
}

it("probe A: a cancelled direct ceremony sends nothing when the authenticator answers late", async () => {
  const answer = await cancelledLift(false);
  answer({ id: "credential" });
  await waitFor(() => expect(mocks.stepUpComplete).toHaveBeenCalledOnce());
  await tick();
  expect(mocks.liftBlock).not.toHaveBeenCalled();
});

it("probe B: a stale direct ceremony leaves a newer dialog's prompt open and its form alive", async () => {
  const answer = await cancelledLift(true);
  await userEvent.click(screen.getByRole("button", { name: "Secure account" }));
  await screen.findByRole("button", { name: "Use passkey" });
  answer({ id: "credential" });
  await waitFor(() => expect(mocks.stepUpComplete).toHaveBeenCalledOnce());
  await tick();
  await tick();
  expect(screen.getByRole("dialog", { name: "Confirm it's you" })).toBeInTheDocument();
  await promptCancel();
  await waitFor(() => expect(screen.getByRole("button", { name: "Secure account" })).toBeEnabled());
  expect(mocks.secureAccount).not.toHaveBeenCalled();
});
