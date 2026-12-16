import "@testing-library/jest-dom/vitest";
import { useState } from "react";
import { createPortal } from "react-dom";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "./api";
import { FeatureAvailabilityNotice, FeatureFlagProvider, RequireFlag, useFeatureReadGate, useOperatorFlag } from "./featureFlags";
import { createQueryClient } from "./queryClient";
import { applyFamilyEvent } from "./realtime";
import { UnitProvider, useUnit } from "@/providers/UnitProvider";
import { Dialog, DialogContent, DialogDescription, DialogTitle, DialogTrigger } from "@/components/ui/dialog";

const account = vi.hoisted(() => ({
  user: { id: "login", country: "GB", hidden_features: [], units: [
    { id: "A", is_personal: true, role: "owner" }, { id: "B", role: "member" },
  ] },
}));
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: account.user }) }));
afterEach(() => { cleanup(); localStorage.clear(); vi.restoreAllMocks(); });

function Draft({ save }: { save: () => void }) {
  const [draft, setDraft] = useState("");
  const gate = useFeatureReadGate(["sleep"]);
  const submit = () => { void gate.guard(async () => save())().catch(() => {}); };
  return <form onSubmit={event => { event.preventDefault(); submit(); }}>
    <label>Sleep notes<input value={draft} onChange={event => setDraft(event.target.value)} /></label>
    <button disabled={!gate.canWrite}>Save draft</button>
    {createPortal(<button onClick={submit} disabled={!gate.canWrite}>Save from dialog</button>, document.body)}
  </form>;
}

function ModalDraft({ save }: { save: () => void }) {
  const [draft, setDraft] = useState("");
  const gate = useFeatureReadGate(["sleep"]);
  const submit = () => { void gate.guard(async () => save())().catch(() => {}); };
  return <Dialog>
    <DialogTrigger>Log sleep</DialogTrigger>
    <DialogContent>
      <DialogTitle>Log sleep</DialogTitle>
      <DialogDescription>Record your night.</DialogDescription>
      <FeatureAvailabilityNotice />
      <form onSubmit={event => { event.preventDefault(); submit(); }}>
        <label>Sleep notes<input value={draft} onChange={event => setDraft(event.target.value)} /></label>
        <button disabled={!gate.canWrite}>Save sleep</button>
      </form>
    </DialogContent>
  </Dialog>;
}

function Shell({ save, modal, nested }: { save: () => void; modal: boolean; nested: boolean }) {
  const { setActiveUnitId } = useUnit();
  const flag = useOperatorFlag();
  const draft = modal ? <ModalDraft save={save} /> : <Draft save={save} />;
  return <>
    <button onClick={() => setActiveUnitId("B")}>Select B</button>
    <output data-testid="live-policy">{String(flag("sleep"))}</output>
    <Routes>
      <Route path="/" element={<p>Home</p>} />
      <Route path="/sleep" element={<RequireFlag flag="sleep">
        {nested ? <RequireFlag flag="reports">{draft}</RequireFlag> : draft}
      </RequireFlag>} />
    </Routes>
  </>;
}

function setup(modal = false, nested = false) {
  const client = createQueryClient();
  const save = vi.fn();
  render(<QueryClientProvider client={client}><UnitProvider><FeatureFlagProvider>
    <MemoryRouter initialEntries={["/sleep"]}><Shell save={save} modal={modal} nested={nested} /></MemoryRouter>
  </FeatureFlagProvider></UnitProvider></QueryClientProvider>);
  return { client, save };
}

it("keeps the page and portals during a same-scope members refresh", async () => {
  const request = vi.spyOn(api, "featureFlags").mockResolvedValue({ sleep: true });
  const { client, save } = setup();
  fireEvent.change(await screen.findByLabelText("Sleep notes"), { target: { value: "Unsaved night" } });
  let release!: (flags: Record<string, boolean>) => void;
  request.mockImplementation(() => new Promise(resolve => { release = resolve; }));
  act(() => applyFamilyEvent(client, "A", "members"));
  await waitFor(() => expect(release).toBeDefined());
  expect(screen.getByTestId("live-policy").textContent).toBe("true");
  expect(screen.getByLabelText("Sleep notes")).toHaveValue("Unsaved night");
  fireEvent.click(screen.getByText("Save from dialog"));
  await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
  await act(async () => release({ sleep: true }));
  expect(screen.getByLabelText("Sleep notes")).toHaveValue("Unsaved night");
});

it("keeps a draft and blocks new writes after a failed refresh until retry succeeds", async () => {
  const request = vi.spyOn(api, "featureFlags").mockResolvedValue({ sleep: true });
  const { client, save } = setup();
  fireEvent.change(await screen.findByLabelText("Sleep notes"), { target: { value: "Keep after outage" } });
  request.mockRejectedValue(new Error("unreachable"));
  act(() => applyFamilyEvent(client, "A", "members"));
  const retry = await screen.findByRole("button", { name: "Try again" });
  const input = screen.getByLabelText("Sleep notes");
  expect(input).toHaveValue("Keep after outage");
  fireEvent.submit(input.closest("form")!);
  expect(screen.getByText("Save draft")).toBeDisabled();
  expect(save).not.toHaveBeenCalled();
  request.mockResolvedValue({ sleep: true });
  fireEvent.click(retry);
  await waitFor(() => expect(screen.getByText("Save draft")).toBeEnabled());
  expect(input).toHaveValue("Keep after outage");
});

it.each([
  { method: "pointer", nested: false }, { method: "keyboard", nested: false },
  { method: "pointer", nested: true }, { method: "keyboard", nested: true },
])("keeps modal draft and retry accessible via $method (nested guards: $nested)", async ({ method, nested }) => {
  const user = userEvent.setup();
  const request = vi.spyOn(api, "featureFlags").mockResolvedValue({ sleep: true, reports: true });
  const { client, save } = setup(true, nested);
  await user.click(await screen.findByRole("button", { name: "Log sleep" }));
  const input = screen.getByRole("textbox", { name: "Sleep notes" });
  await user.type(input, "Keep my modal draft");
  const saveButton = screen.getByRole("button", { name: "Save sleep" });
  request.mockRejectedValue(new Error("unreachable"));
  act(() => applyFamilyEvent(client, "A", "members"));

  // Keep Retry inside the real Radix modal's focus/aria boundary (as the lab form does).
  const retry = await screen.findByRole("button", { name: "Try again" });
  expect(retry.closest("[inert], [aria-hidden=true]")).toBeNull();
  expect(input).toHaveValue("Keep my modal draft");
  expect(saveButton).toBeDisabled();
  fireEvent.submit(input.closest("form")!);
  expect(save).not.toHaveBeenCalled();
  let release!: (flags: Record<string, boolean>) => void;
  request.mockImplementation(() => new Promise(resolve => { release = resolve; }));
  if (method === "keyboard") {
    retry.focus();
    expect(document.activeElement).toBe(retry);
    await user.keyboard("{Enter}");
  } else {
    await user.click(retry);
  }
  await waitFor(() => expect(release).toBeDefined());
  expect(input).toHaveValue("Keep my modal draft");
  expect(saveButton).toBeDisabled(); // Failed availability stays blocked during its retry.
  await act(async () => release({ sleep: true, reports: true }));
  await waitFor(() => expect(saveButton).toBeEnabled());
  expect(input).toHaveValue("Keep my modal draft");
  await user.click(saveButton);
  expect(save).toHaveBeenCalledTimes(1);
});

it("removes the mounted draft when refreshed policy denies the feature", async () => {
  const request = vi.spyOn(api, "featureFlags").mockResolvedValue({ sleep: true });
  const { client } = setup();
  await screen.findByLabelText("Sleep notes");
  request.mockResolvedValue({ sleep: false });
  act(() => applyFamilyEvent(client, "A", "members"));
  await screen.findByText("Home");
  expect(screen.queryByLabelText("Sleep notes")).toBeNull();
  expect(screen.queryByText("Save from dialog")).toBeNull();
});

it("never carries A's mounted draft into B while B resolves", async () => {
  let release!: (flags: Record<string, boolean>) => void;
  vi.spyOn(api, "featureFlags").mockImplementation(family => family === "A"
    ? Promise.resolve({ sleep: true }) : new Promise(resolve => { release = resolve; }));
  setup();
  fireEvent.change(await screen.findByLabelText("Sleep notes"), { target: { value: "Family A draft" } });
  fireEvent.click(screen.getByText("Select B"));
  await waitFor(() => expect(release).toBeDefined());
  expect(screen.queryByLabelText("Sleep notes")).toBeNull();
  expect(screen.queryByText("Save from dialog")).toBeNull();
  await act(async () => release({ sleep: true }));
  expect((await screen.findByLabelText("Sleep notes") as HTMLInputElement).value).toBe("");
});
