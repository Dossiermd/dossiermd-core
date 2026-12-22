import { vi } from "vitest";

// The shared setup Proxy-mocks every mutation-named api method (and "sharesOverview", which
// starts with "share"), so vi.spyOn can't reach them — spy on the real module instead.
vi.unmock("@/lib/api");
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

import { onlineManager, QueryClient, QueryClientProvider, type QueryKey } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { toast } from "sonner";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { api, ApiError, NetworkError } from "@/lib/api";
import { UNCONFIRMED_WRITE_MESSAGE } from "@/lib/writeOutcome";
import type { Connection } from "@/lib/types";
import { DisconnectDialog } from "./DisconnectDialog";

const connection = { id: "c1", other_family_name: "Smith family" };

function mount(seed: QueryKey[] = [], conn: Parameters<typeof DisconnectDialog>[0]["connection"] = connection) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  for (const key of seed) qc.setQueryData(key, []);
  const onOpenChange = vi.fn();
  render(
    <QueryClientProvider client={qc}>
      <DisconnectDialog connection={conn} familyId="f1" open onOpenChange={onOpenChange} />
    </QueryClientProvider>,
  );
  return { qc, onOpenChange };
}

const revokeSwitch = () =>
  screen.getByRole("switch", { name: /revoke records you shared/i });

beforeEach(() => {
  vi.spyOn(api, "revokeConnection").mockResolvedValue({
    id: "c1",
    other_family_name: "Smith family",
    status: "revoked",
  } as Connection);
});

afterEach(() => {
  cleanup();
  onlineManager.setOnline(true);
  vi.restoreAllMocks();
  vi.mocked(toast.success).mockClear();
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
      ["family-history", "f1"], ["members", "f1"], ["break-glass-grants", "f1"],
    ];
    const { qc, onOpenChange } = mount(keys, { ...connection, status });
    let reject!: (error: Error) => void;
    vi.mocked(api.revokeConnection).mockImplementationOnce(() => new Promise((_, fail) => { reject = fail; }));
    await user.click(screen.getByRole("button", { name: status === "pending" ? "Cancel request" : "Keep & disconnect" }));
    await waitFor(() => expect(api.revokeConnection).toHaveBeenCalledTimes(1));
    if (goOffline) onlineManager.setOnline(false);
    reject(new NetworkError(UNCONFIRMED_WRITE_MESSAGE));
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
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
    const { qc, onOpenChange } = mount([["shares-overview", "f1"]]);
    await userEvent.setup().click(screen.getByRole("button", { name: "Keep & disconnect" }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Invalid choice"));
    expect(onOpenChange).not.toHaveBeenCalled();
    expect(qc.getQueryState(["shares-overview", "f1"])?.isInvalidated).toBe(false);
  });

  it("offers the revoke switch in keep mode and sends it", async () => {
    const user = userEvent.setup();
    mount();
    await user.click(revokeSwitch());
    await user.click(screen.getByRole("button", { name: "Keep & disconnect" }));
    await waitFor(() =>
      expect(api.revokeConnection).toHaveBeenCalledWith("c1", "preserve", true),
    );
  });

  it("keeps the revoke choice when the tree choice changes", async () => {
    const user = userEvent.setup();
    mount();
    await user.click(revokeSwitch());
    await user.click(screen.getByRole("button", { name: /Remove from my tree/ }));
    expect(revokeSwitch().getAttribute("aria-checked")).toBe("true");
    await user.click(screen.getByRole("button", { name: "Disconnect" }));
    await waitFor(() => expect(api.revokeConnection).toHaveBeenCalledWith("c1", "remove", true));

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
    await waitFor(() => expect(api.revokeConnection).toHaveBeenCalledWith("c1", "remove", false));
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

  /** The Connections page keeps this dialog mounted between openings: a permanent "revoke"
   *  (or "remove") the user backed out of must not come back pre-selected. */
  it("starts from keep-people and no revoke every time it opens", async () => {
    const user = userEvent.setup();
    function Harness() {
      const [open, setOpen] = useState(true);
      return (
        <>
          <button type="button" onClick={() => setOpen(true)}>
            Open disconnect
          </button>
          <DisconnectDialog connection={connection} familyId="f1" open={open} onOpenChange={setOpen} />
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
    const { qc, onOpenChange } = mount(keys);
    await user.click(screen.getByRole("button", { name: "Keep & disconnect" }));
    await waitFor(() => {
      for (const key of keys) expect(qc.getQueryState(key)?.isInvalidated, String(key)).toBe(true);
    });
    expect(onOpenChange).toHaveBeenCalledWith(false);
    expect(api.revokeConnection).toHaveBeenCalledWith("c1", "preserve", false);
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
    const { qc, onOpenChange } = mount(keys, { ...connection, status: "pending" });

    const dialog = screen.getByRole("dialog", { name: "Cancel this connection request?" });
    expect(dialog.textContent).toContain(
      "You and Smith family haven't connected yet, so there's nothing to keep or remove. Cancelling the request doesn't change your tree or your records.",
    );
    expect(screen.queryByRole("button", { name: /Keep their people in my tree/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /Remove from my tree/ })).toBeNull();
    expect(screen.queryByRole("switch")).toBeNull();

    await user.click(screen.getByRole("button", { name: "Cancel request" }));
    await waitFor(() => expect(api.revokeConnection).toHaveBeenCalledWith("c1", "remove", false));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Request cancelled"));
    expect(vi.mocked(toast.success).mock.calls.flat().join(" ")).not.toMatch(/kept|Disconnected/);
    expect(onOpenChange).toHaveBeenCalledWith(false);
    await waitFor(() => {
      for (const key of keys) expect(qc.getQueryState(key)?.isInvalidated, String(key)).toBe(true);
    });
  });

  it("backs out of cancelling a pending request without sending anything", async () => {
    const user = userEvent.setup();
    const { onOpenChange } = mount([], { ...connection, status: "pending" });
    await user.click(screen.getByRole("button", { name: "Keep request" }));
    expect(onOpenChange).toHaveBeenCalledWith(false);
    expect(api.revokeConnection).not.toHaveBeenCalled();
  });

  /**
   * A request the other family declines while its cancel is open comes back "rejected" on the
   * next refresh. The dialog swapped to "Disconnect from Smith family?" with "Keep their people
   * in my tree" for a request that was never accepted, and confirming showed the server's raw
   * "connection is rejected". Anything not accepted stays a plain cancel, and says it has ended.
   */
  it("keeps a declined request a plain cancel and says plainly that it has ended", async () => {
    vi.mocked(api.revokeConnection).mockRejectedValue(new ApiError(409, "connection is rejected"));
    const user = userEvent.setup();
    const keys: QueryKey[] = [["connections", "f1"], ["shares-overview", "f1"]];
    const { qc, onOpenChange } = mount(keys, { ...connection, status: "rejected" });
    expect(screen.getByRole("dialog", { name: "Cancel this connection request?" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Keep their people in my tree/ })).toBeNull();
    expect(screen.queryByRole("switch")).toBeNull();

    await user.click(screen.getByRole("button", { name: "Cancel request" }));
    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith(
        "This request has already ended, so there's nothing to cancel.",
      ),
    );
    expect(api.revokeConnection).toHaveBeenCalledWith("c1", "remove", false);
    expect(onOpenChange).toHaveBeenCalledWith(false);
    // The lists re-read, so a row that still read "pending" doesn't offer the cancel again.
    await waitFor(() => {
      for (const key of keys) expect(qc.getQueryState(key)?.isInvalidated, String(key)).toBe(true);
    });
  });

  it("keeps the full disconnect choice for an accepted connection", async () => {
    const user = userEvent.setup();
    mount([], { ...connection, status: "accepted" });
    expect(screen.getByRole("dialog", { name: "Disconnect from Smith family?" })).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Keep & disconnect" }));
    await waitFor(() => expect(api.revokeConnection).toHaveBeenCalledWith("c1", "preserve", false));
    await waitFor(() =>
      expect(toast.success).toHaveBeenCalledWith(
        "Disconnected — Smith family's people kept in your tree",
      ),
    );
  });
});
