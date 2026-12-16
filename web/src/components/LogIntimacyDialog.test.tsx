import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router-dom";
import type { MouseEvent } from "react";
import { type Action, toast } from "sonner";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import type { Member } from "@/lib/types";
import { LogIntimacyDialog } from "./LogIntimacyDialog";

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/api", () => ({ sessionEpoch: () => 0, LOCAL_PHI_CLEARED_EVENT: "dm-local-phi-cleared", api: { logIntimacy: vi.fn() }, ApiError: class extends Error {} }));
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "u1" } }) }));
afterEach(() => { cleanup(); vi.clearAllMocks(); });

function Location() {
  const location = useLocation();
  return <output>{location.pathname}{location.search}</output>;
}
function show() {
  const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  render(<QueryClientProvider client={client}><MemoryRouter>
    <LogIntimacyDialog familyId="f1" member={{ id: "self" } as Member} open onOpenChange={vi.fn()} />
    <Location />
  </MemoryRouter></QueryClientProvider>);
}

it("names where intimacy was saved and offers a View action for the logged person", async () => {
  vi.mocked(api.logIntimacy).mockResolvedValue({ logged_on: "2026-10-01" } as never);
  show();
  await userEvent.click(screen.getByRole("button", { name: "Protected" }));
  await vi.waitFor(() => expect(toast.success).toHaveBeenCalledWith(
    "Saved in Intimacy", expect.objectContaining({ action: expect.objectContaining({ label: "View" }) }),
  ));
  const options = vi.mocked(toast.success).mock.calls[0][1]!;
  (options.action as Action).onClick({} as MouseEvent<HTMLButtonElement>);
  await screen.findByText("/intimacy/self");
});

it("says where an entry is kept and that reports and shares leave it out, before anything is logged", () => {
  show();
  expect(screen.getByText(/Saved in Intimacy, and never included in reports or\s+shares\./)).toBeTruthy();
});

it("says where an entry is kept and that reports and shares leave it out, before anything is logged", () => {
  show();
  expect(screen.getByText(/Saved in Intimacy, and never included in reports or\s+shares\./)).toBeTruthy();
});

it("offers a way back to intimacy history when the quick-log is reopened", async () => {
  show();
  await userEvent.click(screen.getByRole("button", { name: "View intimacy history" }));
  expect(await screen.findByText("/intimacy/self")).toBeTruthy();
});
