// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { RecordDialog, useRecordDialog } from "@/components/RecordDialog";
import { LOCAL_PHI_CLEARED_EVENT, NetworkError } from "@/lib/api";

vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "u1" } }) }));
afterEach(cleanup);

type Body = { name: string };

function Host({ create, update, existing, familyId = "f1" }: {
  create: (body: Body, key: string) => Promise<Body>;
  update?: (body: Body) => Promise<Body>;
  existing?: string;
  familyId?: string;
}) {
  const [name, setName] = useState(existing ?? "");
  const [open, setOpen] = useState(!!existing);
  const dialog = useRecordDialog<Body, Body>({
    familyId,
    endpoint: "things",
    editing: !!existing,
    open,
    onOpenChange: setOpen,
    send: async (snapshot) => ({ outcome: "confirmed", result: await create(snapshot.body, snapshot.key) }),
    update: (body) => update!(body),
    reset: () => setName(""),
    refresh: [["things", familyId]],
    messages: { added: "Added", updated: "Updated", updateFailed: "Not saved." },
  });
  return (
    <RecordDialog dialog={dialog} trigger={<button>Add thing</button>} title="A thing" description="About it."
      valid={name !== ""} submitLabel="Save thing" onSubmit={() => dialog.save({ name })}>
      <input aria-label="Name" value={name} onChange={(e) => setName(e.target.value)} />
    </RecordDialog>
  );
}

const show = (props: Parameters<typeof Host>[0]) => {
  const client = new QueryClient();
  const ui = (p: Parameters<typeof Host>[0]) => <QueryClientProvider client={client}><Host {...p} /></QueryClientProvider>;
  const view = render(ui(props));
  return { update: (p: Partial<Parameters<typeof Host>[0]>) => view.rerender(ui({ ...props, ...p })) };
};
const nameField = () => screen.getByLabelText<HTMLInputElement>("Name");
const startCreate = () => {
  fireEvent.click(screen.getByRole("button", { name: "Add thing" }));
  fireEvent.change(nameField(), { target: { value: "Alex" } });
  fireEvent.click(screen.getByRole("button", { name: "Save thing" }));
};

it("retries a create whose answer was lost with the same body and key", async () => {
  const create = vi.fn<(body: Body, key: string) => Promise<Body>>()
    .mockRejectedValueOnce(new NetworkError("offline")).mockResolvedValueOnce({ name: "Alex" });
  show({ create });
  startCreate();
  expect(await screen.findByRole("alert")).toBeTruthy();
  expect(nameField().closest("fieldset")!.disabled).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  await waitFor(() => expect(screen.queryByLabelText("Name")).toBeNull());
  expect(create.mock.calls[1]).toEqual(create.mock.calls[0]);
  // The next record starts empty.
  fireEvent.click(screen.getByRole("button", { name: "Add thing" }));
  expect(nameField().value).toBe("");
});

it("asks before it closes over an unconfirmed create, and keeps the fields for the return", async () => {
  show({ create: () => Promise.reject(new NetworkError("offline")) });
  startCreate();
  await screen.findByRole("alert");
  fireEvent.keyDown(nameField(), { key: "Escape" });
  fireEvent.click(await screen.findByRole("button", { name: "Leave form" }));
  await waitFor(() => expect(screen.queryByLabelText("Name")).toBeNull());
  fireEvent.click(screen.getByRole("button", { name: "Add thing" }));
  expect(nameField().value).toBe("Alex");
  expect(screen.getByRole("button", { name: "Retry" })).toBeTruthy();
});

it("stays open while a save is in flight", async () => {
  show({ create: () => new Promise(() => {}) });
  startCreate();
  fireEvent.keyDown(nameField(), { key: "Escape" });
  expect(screen.queryByRole("button", { name: "Leave form" })).toBeNull();
  expect(nameField().value).toBe("Alex");
});

it("saves an edit through its update, never a create, and shows no trigger", async () => {
  const create = vi.fn(), update = vi.fn().mockResolvedValue({ name: "Sam" });
  show({ create, update, existing: "Alex" });
  expect(screen.queryByText("Add thing")).toBeNull();
  fireEvent.change(nameField(), { target: { value: "Sam" } });
  fireEvent.click(screen.getByRole("button", { name: "Save thing" }));
  await waitFor(() => expect(screen.queryByLabelText("Name")).toBeNull());
  expect(update).toHaveBeenCalledWith({ name: "Sam" });
  expect(create).not.toHaveBeenCalled();
});

it.each(["family change", "local health data clear"])("clears what was typed on a %s", (event) => {
  const view = show({ create: vi.fn() });
  fireEvent.click(screen.getByRole("button", { name: "Add thing" }));
  fireEvent.change(nameField(), { target: { value: "Alex" } });
  if (event === "family change") view.update({ familyId: "f2" });
  else act(() => { window.dispatchEvent(new Event(LOCAL_PHI_CLEARED_EVENT)); });
  expect(nameField().value).toBe("");
});
