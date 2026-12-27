import { vi } from "vitest";

// The shared setup Proxy-mocks every mutation-named api method (and "sharesOverview", which
// starts with "share"), so vi.spyOn can't reach them — spy on the real module instead.
vi.unmock("@/lib/api");
vi.mock("sonner", () => ({ toast: { success: vi.fn(), warning: vi.fn(), error: vi.fn() } }));

import { onlineManager, QueryClient, QueryClientProvider, type QueryKey } from "@tanstack/react-query";
import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { toast } from "sonner";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { api, ApiError, NetworkError } from "@/lib/api";
import { markOffline, resetOfflineState } from "@/lib/offlineState";
import { UNCONFIRMED_WRITE_MESSAGE } from "@/lib/writeOutcome";
import type { Connection } from "@/lib/types";
import { DisconnectDialog } from "./DisconnectDialog";

type Conn = Parameters<typeof DisconnectDialog>[0]["connection"];
const connection: Conn = {
  id: "c1", other_family_name: "Smith family", status: "accepted", direction: "outgoing",
};
const connectionChanged = () => new ApiError(
  409, "This connection changed. Review it again.",
  { code: "connection_changed", message: "This connection changed. Review it again." }, true,
);

function mount(seed: QueryKey[] = [], conn: Conn = connection) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  for (const key of seed) qc.setQueryData(key, []);
  const onClose = vi.fn();
  const ui = (c: Conn, stale = false) => (
    <QueryClientProvider client={qc}>
      <DisconnectDialog connection={c} familyId="f1" stale={stale} onClose={onClose} />
    </QueryClientProvider>
  );
  const { rerender } = render(ui(conn));
  return { qc, onClose, update: (c: Conn, stale?: boolean) => rerender(ui(c, stale)) };
}

const revokeSwitch = () =>
  screen.getByRole("switch", { name: /revoke records you shared/i });

beforeEach(() => {
  vi.spyOn(api, "revokeConnection").mockResolvedValue({
    id: "c1",
    other_family_name: "Smith family",
    status: "revoked",
    relationships_not_kept: 0,
  } as Awaited<ReturnType<typeof api.revokeConnection>>);
});

afterEach(() => {
  cleanup();
  onlineManager.setOnline(true);
  resetOfflineState();
  vi.restoreAllMocks();
  vi.mocked(toast.success).mockClear();
  vi.mocked(toast.warning).mockClear();
  vi.mocked(toast.error).mockClear();
});

/**
 * In keep-people mode the dialog hid the record-revocation
 * switch and forced `revoke_shares=false`; and its copy never said that records THEY shared stay,
 * or that emergency access ends. Tree retention and record revocation are independent choices.
 */
describe("DisconnectDialog", () => {
  it("names the question the two people choices answer", () => {
    mount();
    const group = screen.getByRole("group", { name: "Their people in your tree" });
    const pressed = within(group).getAllByRole("button").map((b) => b.getAttribute("aria-pressed"));
    expect(pressed).toEqual(["true", "false"]);
  });

  // Twins: Android SharingScheduleTest ↔ iOS StarterNavigationTests.
  it.each((["accepted", "pending"] as const).flatMap(status =>
    [false, true].map(goOffline => ({ status, goOffline })),
  ))("retires a $status confirmation after a lost response (offline: $goOffline)", async ({ status, goOffline }) => {
    const user = userEvent.setup();
    const keys: QueryKey[] = [
      ["connections", "f1"], ["shares-overview", "f1"], ["connected-tree", "f1"],
      ["family-history", "f1"], ["members", "f1"], ["relationships", "f1"], ["break-glass-grants", "f1"],
    ];
    const { qc, onClose } = mount(keys, { ...connection, status });
    let reject!: (error: Error) => void;
    vi.mocked(api.revokeConnection).mockImplementationOnce(() => new Promise((_, fail) => { reject = fail; }));
    await user.click(screen.getByRole("button", { name: status === "pending" ? "Cancel request" : "Keep & disconnect" }));
    await waitFor(() => expect(api.revokeConnection).toHaveBeenCalledTimes(1));
    if (goOffline) onlineManager.setOnline(false);
    reject(new NetworkError(UNCONFIRMED_WRITE_MESSAGE));
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    await waitFor(() => {
      for (const key of keys) expect(qc.getQueryState(key)?.isInvalidated, String(key)).toBe(true);
    });
    expect(toast.error).toHaveBeenCalledWith(UNCONFIRMED_WRITE_MESSAGE);
    expect(toast.success).not.toHaveBeenCalled();
    await waitFor(() => expect(qc.isMutating()).toBe(0));
    expect(onlineManager.isOnline()).toBe(!goOffline);
    onlineManager.setOnline(true);
    expect(api.revokeConnection).toHaveBeenCalledTimes(1);
  });

  it("keeps a refused disconnect available without treating it as committed", async () => {
    vi.mocked(api.revokeConnection).mockRejectedValueOnce(new ApiError(422, "Invalid choice"));
    const { qc, onClose } = mount([["shares-overview", "f1"]]);
    await userEvent.setup().click(screen.getByRole("button", { name: "Keep & disconnect" }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Invalid choice"));
    expect(onClose).not.toHaveBeenCalled();
    expect(qc.getQueryState(["shares-overview", "f1"])?.isInvalidated).toBe(false);
  });

  it("says which family links could not be kept", async () => {
    vi.mocked(api.revokeConnection).mockResolvedValueOnce({
      id: "c1", status: "revoked", relationships_not_kept: 2,
    } as Awaited<ReturnType<typeof api.revokeConnection>>);
    mount();
    expect(screen.getByText(/A name we can't read becomes "Relative from Smith family" until you change it\./)).toBeTruthy();
    await userEvent.setup().click(screen.getByRole("button", { name: "Keep & disconnect" }));
    await waitFor(() =>
      expect(toast.warning).toHaveBeenCalledWith(
        "Disconnected — Smith family's people kept in your tree",
        expect.objectContaining({
          description: "2 family links couldn't be kept. Check how the people in your tree are related.",
        }),
      ),
    );
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("offers the revoke switch in keep mode and sends it", async () => {
    const user = userEvent.setup();
    mount();
    await user.click(revokeSwitch());
    await user.click(screen.getByRole("button", { name: "Keep & disconnect" }));
    await waitFor(() =>
      expect(api.revokeConnection).toHaveBeenCalledWith("f1", "c1", "accepted", "preserve", true),
    );
  });

  it("keeps the revoke choice when the tree choice changes", async () => {
    const user = userEvent.setup();
    mount();
    await user.click(revokeSwitch());
    await user.click(screen.getByRole("button", { name: /Remove from my tree/ }));
    expect(revokeSwitch().getAttribute("aria-checked")).toBe("true");
    await user.click(screen.getByRole("button", { name: "Disconnect" }));
    await waitFor(() => expect(api.revokeConnection).toHaveBeenCalledWith("f1", "c1", "accepted", "remove", true));

    cleanup();
    vi.mocked(api.revokeConnection).mockClear();
    mount();
    await user.click(screen.getByRole("button", { name: /Remove from my tree/ }));
    await user.click(revokeSwitch());
    await user.click(screen.getByRole("button", { name: /Keep their people in my tree/ }));
    await user.click(revokeSwitch());
    await user.click(screen.getByRole("button", { name: /Remove from my tree/ }));
    expect(revokeSwitch().getAttribute("aria-checked")).toBe("false");
    await user.click(screen.getByRole("button", { name: "Disconnect" }));
    await waitFor(() => expect(api.revokeConnection).toHaveBeenCalledWith("f1", "c1", "accepted", "remove", false));
  });

  it("states what happens to incoming records and emergency access in both modes", async () => {
    const user = userEvent.setup();
    mount();
    const expectConsequences = () => {
      expect(
        screen.getByText(
          "You'll stop sharing a live family tree with Smith family. Choose what happens to their people in your tree and to the records you've shared with them.",
        ),
      ).toBeTruthy();
      expect(screen.getByText("Their people in your tree")).toBeTruthy();
      expect(screen.getByText("Records you shared with Smith family")).toBeTruthy();
      expect(screen.getByText("Emergency access")).toBeTruthy();
      expect(
        screen.getByText(
          /^Records Smith family shared with you aren['’]t affected — they stay until Smith family revokes them\.$/,
        ),
      ).toBeTruthy();
      expect(
        screen.getByText(
          /^If you['’]ve set up emergency access with Smith family, it ends in both directions: grants are switched off, pending requests are cancelled, and emergency report links already released stop working\.$/,
        ),
      ).toBeTruthy();
    };
    expectConsequences();
    await user.click(screen.getByRole("button", { name: /Remove from my tree/ }));
    expectConsequences();
  });

  it("warns that revoking is permanent and marks the confirm destructive", async () => {
    const user = userEvent.setup();
    mount();
    const confirm = screen.getByRole("button", { name: "Keep & disconnect" });
    expect(confirm.className).not.toMatch(/bg-destructive/);
    await user.click(revokeSwitch());
    expect(
      screen.getByText(
        /^This is permanent: Smith family loses access to every record you shared with them, and it can['’]t be restored even if you reconnect\. Leave this off to let them keep what you already shared\.$/,
      ),
    ).toBeTruthy();
    expect(confirm.className).toMatch(/bg-destructive/);
  });

  /** A permanent "revoke" (or "remove") the user backed out of must not come back pre-selected. */
  it("starts from keep-people and no revoke every time it opens", async () => {
    const user = userEvent.setup();
    function Harness() {
      const [open, setOpen] = useState(true);
      return (
        <>
          <button type="button" onClick={() => setOpen(true)}>
            Open disconnect
          </button>
          {open && <DisconnectDialog connection={connection} familyId="f1" onClose={() => setOpen(false)} />}
        </>
      );
    }
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <Harness />
      </QueryClientProvider>,
    );
    await user.click(revokeSwitch());
    await user.click(screen.getByRole("button", { name: /Remove from my tree/ }));
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    await user.click(screen.getByRole("button", { name: "Open disconnect" }));
    expect(revokeSwitch().getAttribute("aria-checked")).toBe("false");
    expect(
      screen
        .getByRole("button", { name: /Keep their people in my tree/ })
        .getAttribute("aria-pressed"),
    ).toBe("true");
    expect(api.revokeConnection).not.toHaveBeenCalled();
  });

  it("refreshes every view a disconnect changes", async () => {
    const user = userEvent.setup();
    const keys: QueryKey[] = [
      ["family-history", "f1"],
      ["shares-overview", "f1"],
      ["break-glass-grants", "f1"],
      ["members", "f1"],
      ["connected-tree", "f1"],
      ["connections", "f1"],
    ];
    const { qc, onClose } = mount(keys);
    await user.click(screen.getByRole("button", { name: "Keep & disconnect" }));
    await waitFor(() => {
      for (const key of keys) expect(qc.getQueryState(key)?.isInvalidated, String(key)).toBe(true);
    });
    expect(onClose).toHaveBeenCalled();
    expect(api.revokeConnection).toHaveBeenCalledWith("f1", "c1", "accepted", "preserve", false);
  });

  /**
   * A request that was never accepted has nothing to keep or take back (identity links, record
   * shares and emergency grants all need an accepted connection), yet the dialog offered "Keep
   * their people in my tree" and toasted "Disconnected — Smith family's people kept in your
   * tree" for it. A pending request gets a plain cancel that sends remove, and says so.
   */
  it("cancels a pending request plainly, with no keep/remove or revoke choice", async () => {
    const user = userEvent.setup();
    const keys: QueryKey[] = [["connections", "f1"], ["shares-overview", "f1"]];
    const { qc, onClose } = mount(keys, { ...connection, status: "pending" });

    const dialog = screen.getByRole("dialog", { name: "Cancel this connection request?" });
    expect(dialog.textContent).toContain(
      "You and Smith family haven't connected yet, so there's nothing to keep or remove. Cancelling the request doesn't change your tree or your records.",
    );
    expect(screen.queryByRole("button", { name: /Keep their people in my tree/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /Remove from my tree/ })).toBeNull();
    expect(screen.queryByRole("switch")).toBeNull();

    await user.click(screen.getByRole("button", { name: "Cancel request" }));
    await waitFor(() => expect(api.revokeConnection).toHaveBeenCalledWith("f1", "c1", "pending"));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Request cancelled"));
    expect(vi.mocked(toast.success).mock.calls.flat().join(" ")).not.toMatch(/kept|Disconnected/);
    expect(onClose).toHaveBeenCalled();
    await waitFor(() => {
      for (const key of keys) expect(qc.getQueryState(key)?.isInvalidated, String(key)).toBe(true);
    });
  });

  it("backs out of cancelling a pending request without sending anything", async () => {
    const user = userEvent.setup();
    const { onClose } = mount([], { ...connection, status: "pending" });
    await user.click(screen.getByRole("button", { name: "Keep request" }));
    expect(onClose).toHaveBeenCalled();
    expect(api.revokeConnection).not.toHaveBeenCalled();
  });

  /** Revoking a request this family RECEIVED told the other family "Disconnected". */
  it("declines a request the other family sent", async () => {
    vi.spyOn(api, "rejectConnection").mockResolvedValue({ id: "c1", status: "rejected" } as Connection);
    const user = userEvent.setup();
    const { onClose } = mount([], { ...connection, status: "pending", direction: "incoming" });
    expect(screen.getByRole("dialog", { name: "Decline this connection request?" })).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Decline" }));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Request declined"));
    expect(api.rejectConnection).toHaveBeenCalledWith("c1");
    expect(api.revokeConnection).not.toHaveBeenCalled();
    expect(onClose).toHaveBeenCalled();
  });

  /**
   * The dialog used to follow the live status: an accepted connection the other side ended
   * turned into "Cancel this connection request? You haven't connected yet", and an accepted
   * request turned into the full disconnect.
   */
  it.each([
    ["accepted", "revoked"], ["pending", "accepted"], ["pending", "rejected"],
  ] as const)("says a connection changed when it goes from %s to %s while open", async (from, to) => {
    const { update, onClose } = mount([], { ...connection, status: from });
    update({ ...connection, status: to });
    const dialog = screen.getByRole("dialog", { name: "This connection changed" });
    expect(dialog.textContent).not.toMatch(/haven't connected yet/);
    expect(within(dialog).queryByRole("button", { name: /disconnect|cancel request/i })).toBeNull();
    // "Close" is the footer button; the corner X has the same name.
    await userEvent.setup().click(within(dialog).getAllByRole("button", { name: "Close" })[0]);
    expect(onClose).toHaveBeenCalled();
    expect(api.revokeConnection).not.toHaveBeenCalled();
  });

  it.each(["accepted", "pending"] as const)("says a %s connection changed when the server refuses", async (status) => {
    vi.mocked(api.revokeConnection).mockRejectedValue(connectionChanged());
    const keys: QueryKey[] = [["connections", "f1"], ["shares-overview", "f1"]];
    const { qc } = mount(keys, { ...connection, status });
    await userEvent.setup().click(
      screen.getByRole("button", { name: status === "pending" ? "Cancel request" : "Keep & disconnect" }),
    );
    expect(await screen.findByRole("dialog", { name: "This connection changed" })).toBeTruthy();
    expect(toast.success).not.toHaveBeenCalled();
    await waitFor(() => {
      for (const key of keys) expect(qc.getQueryState(key)?.isInvalidated, String(key)).toBe(true);
    });
  });

  it("keeps the request open to cancel when another 409 refuses it", async () => {
    vi.mocked(api.revokeConnection).mockRejectedValue(
      new ApiError(409, "Connection is busy. Please try again.", undefined, true),
    );
    mount([], { ...connection, status: "pending" });
    await userEvent.setup().click(screen.getByRole("button", { name: "Cancel request" }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Connection is busy. Please try again."));
    expect(screen.getByRole("dialog", { name: "Cancel this connection request?" })).toBeTruthy();
  });

  /** The server publishes the new status before it answers the write that caused it. */
  it("doesn't call its own disconnect somebody else's change", async () => {
    vi.mocked(api.revokeConnection).mockReturnValue(new Promise(() => {}));
    const { update } = mount();
    await userEvent.setup().click(screen.getByRole("button", { name: "Keep & disconnect" }));
    await waitFor(() => expect(api.revokeConnection).toHaveBeenCalled());
    update({ ...connection, status: "revoked" });
    expect(screen.queryByRole("dialog", { name: "This connection changed" })).toBeNull();
  });

  it.each(["outgoing", "incoming"])("won't end an %s request from a cached status or offline", async (direction) => {
    const request: Conn = { ...connection, status: "pending", direction };
    const { update } = mount([], request);
    const confirm = () => screen.getByRole("button", { name: /^(Cancel request|Decline)$/ }) as HTMLButtonElement;
    expect(confirm().disabled).toBe(false);
    update(request, true);
    expect(confirm().disabled).toBe(true);
    expect(screen.getByRole("status").textContent).toMatch(/can't check right now/);
    update(request, false);
    expect(confirm().disabled).toBe(false);
    act(() => markOffline());
    expect(confirm().disabled).toBe(true);
  });

  it("keeps the full disconnect choice for an accepted connection", async () => {
    const user = userEvent.setup();
    mount([], { ...connection, status: "accepted" });
    expect(screen.getByRole("dialog", { name: "Disconnect from Smith family?" })).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Keep & disconnect" }));
    await waitFor(() => expect(api.revokeConnection).toHaveBeenCalledWith("f1", "c1", "accepted", "preserve", false));
    await waitFor(() =>
      expect(toast.success).toHaveBeenCalledWith(
        "Disconnected — Smith family's people kept in your tree",
      ),
    );
  });
});
