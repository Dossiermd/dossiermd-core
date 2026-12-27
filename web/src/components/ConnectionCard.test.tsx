import { vi } from "vitest";

// The shared setup Proxy-mocks every mutation-named api method ("accept…", "reject…"), so
// vi.spyOn can't reach them — spy on the real module instead.
vi.unmock("@/lib/api");

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { api, ApiError } from "@/lib/api";
import type { Connection } from "@/lib/types";
import { ConnectionCard } from "./ConnectionCard";

vi.mock("@/lib/roles", () => ({
  useUnitRole: () => ({ canManage: true, canEdit: true }),
}));

const incoming: Connection = {
  id: "c1",
  other_family_id: "f2",
  other_family_name: "Smith family",
  direction: "incoming",
  status: "pending",
  relationship_label: null,
  created_at: "2026-09-20T10:00:00Z",
};

function mount(connection: Connection = incoming) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  qc.setQueryData(["connections", "f1"], [connection]);
  const ui = (c: Connection) => (
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <ConnectionCard connection={c} familyId="f1" members={[]} />
      </MemoryRouter>
    </QueryClientProvider>
  );
  const { rerender } = render(ui(connection));
  return { qc, update: (c: Connection) => rerender(ui(c)) };
}

beforeEach(() => {
  vi.spyOn(api, "acceptConnection").mockResolvedValue({ ...incoming, status: "accepted" });
  vi.spyOn(api, "rejectConnection").mockResolvedValue({ ...incoming, status: "rejected" });
  // The card's settle step refetches the list; keep it off the network.
  vi.spyOn(api, "listConnections").mockResolvedValue([incoming]);
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

/**
 * Accepting a connection was one inline click with no
 * statement of what the other family would then see (their owners/admins get this family's
 * list of people). The accept path must disclose the scope first and only act on confirm.
 */
describe("ConnectionCard accept", () => {
  it("accept asks first: shows the connect scope and sends nothing until confirmed", async () => {
    const user = userEvent.setup();
    mount();
    await user.click(screen.getByRole("button", { name: /^accept$/i }));

    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("Connect with Smith family?")).toBeTruthy();
    expect(
      within(dialog).getByText(/can see the other family['’]s list of people/i),
    ).toBeTruthy();
    expect(api.acceptConnection).not.toHaveBeenCalled();

    await user.click(within(dialog).getByRole("button", { name: "Accept & connect" }));
    await waitFor(() => expect(api.acceptConnection).toHaveBeenCalledTimes(1));
    expect(api.acceptConnection).toHaveBeenCalledWith("c1", { stepUp: undefined });
  });

  it("cancelling the dialog accepts nothing", async () => {
    const user = userEvent.setup();
    mount();
    await user.click(screen.getByRole("button", { name: /^accept$/i }));
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(api.acceptConnection).not.toHaveBeenCalled();
  });

  // Guard: declining discloses nothing to anyone, so it stays one inline click.
  it("declines inline without a dialog", async () => {
    const user = userEvent.setup();
    mount();
    await user.click(screen.getByRole("button", { name: /^decline$/i }));
    await waitFor(() => expect(api.rejectConnection).toHaveBeenCalledWith("c1"));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(api.acceptConnection).not.toHaveBeenCalled();
  });
});

describe("ConnectionCard while the other family acts", () => {
  /** "Cancel" on a request the other family had just accepted disconnected the two families. */
  it("cancels only a request that is still pending, and re-reads the list when refused", async () => {
    vi.spyOn(api, "revokeConnection").mockRejectedValue(new ApiError(409, "This connection changed. Review it again."));
    const { qc } = mount({ ...incoming, direction: "outgoing" });
    await userEvent.setup().click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(api.revokeConnection).toHaveBeenCalledWith("f1", "c1", "pending"));
    await waitFor(() => expect(qc.getQueryState(["connections", "f1"])?.isInvalidated).toBe(true));
  });

  it("says the connection changed when it ends while the disconnect dialog is open", async () => {
    vi.spyOn(api, "listLinks").mockResolvedValue([]);
    const accepted: Connection = { ...incoming, status: "accepted" };
    const { update } = mount(accepted);
    await userEvent.setup().click(screen.getByRole("button", { name: "Disconnect from Smith family" }));
    expect(await screen.findByRole("dialog", { name: "Disconnect from Smith family?" })).toBeTruthy();
    update({ ...accepted, status: "revoked" });
    expect(await screen.findByRole("dialog", { name: "This connection changed" })).toBeTruthy();
  });
});

it("names the other family once, not again on its avatar", () => {
  mount();
  expect(screen.getByText("Smith family")).toBeTruthy();
  expect(screen.queryByRole("img", { name: "Smith family" })).toBeNull();
});
