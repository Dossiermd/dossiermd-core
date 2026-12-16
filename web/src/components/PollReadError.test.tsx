import { FeatureFlagProvider } from "@/lib/featureFlags";
import { sessionEpoch } from "@/lib/api";
import { QueryClientProvider, type QueryClient } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { demoMe, demoMembers, demoUnit } from "../../.storybook/withApp";
import { BackgroundExports } from "@/components/BackgroundExports";
import { BreakGlassPanel } from "@/components/BreakGlassPanel";
import { PollReadError } from "@/components/PollReadError";
import { api, NetworkError } from "@/lib/api";
import { createQueryClient } from "@/lib/queryClient";
import type { Schemas } from "@/lib/schema";
import type { Connection, ExportJob } from "@/lib/types";
import { ConnectionsPage, IncomingBreakGlassCard } from "@/pages/ConnectionsPage";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

/**
 * Web twin: a POLLED read that fails must be said on
 * screen, never collapsed into an empty list. Each empty list here is a claim — "no export is
 * being prepared", "nobody asked for emergency access", "you have not requested anything" — and
 * the old `data ?? []` made that claim about a read that never answered:
 *  - BackgroundExports read as "no jobs", inviting a second Prepare (POST /exports has no
 *    pending-job dedupe);
 *  - the veto card returned null, hiding the only Decline control while a veto window ran;
 *  - the grantee side returned null, hiding the released link and the pending countdown.
 * A failing poll also backs off to 30 s instead of hammering a dead server every 2.5 s.
 *
 * The api QUERY methods are real in this harness (.storybook/vitest.setup.ts echoes only
 * mutations), so each read is stubbed with vi.spyOn. jest-dom is not registered: plain checks.
 */

let qc: QueryClient | null = null;

function renderWithApp(ui: ReactNode, role: "owner" | "viewer" = "owner") {
  qc = createQueryClient();
  qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], {});
  const unit = { ...demoUnit, role };
  return render(
    <QueryClientProvider client={qc}>
      <AuthContext.Provider
        value={{
          user: demoMe,
          loading: false,
          sessionUnverified: false,
          login: async () => null,
          completeTwofa: async () => {},
          loginWithPasskey: async () => {},
          logout: () => {},
          refreshUser: async () => {},
        }}
      >
        <UnitContext.Provider value={{ units: [unit], activeUnit: unit, setActiveUnitId: () => {} }}><FeatureFlagProvider>
          {ui}
        </FeatureFlagProvider></UnitContext.Provider>
      </AuthContext.Provider>
    </QueryClientProvider>,
  );
}

/** Let fake time pass and every promise/notify it releases settle, inside act(). */
async function advance(ms: number) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

/** Render the answer to a poll that came due at the very end of the last advance(): TanStack
 *  publishes it through a setTimeout(0), and the fake clock makes a zero-delay timer set DURING
 *  a tick due 1 ms later (`clock.duringTick ? 1 : 0`), just past the window advance() covered. */
const settle = () => advance(1);

afterEach(() => {
  cleanup();
  qc?.clear();
  qc = null;
  vi.useRealTimers();
  vi.clearAllMocks();
  vi.restoreAllMocks();
});

const job = (overrides: Partial<ExportJob>): ExportJob => ({
  id: "job-1",
  kind: "archive",
  status: "running",
  filename: null,
  byte_size: null,
  result: null,
  error: null,
  created_at: "2026-09-24T08:00:00Z",
  expires_at: null,
  ...overrides,
});

const EXPORTS_FAILED = /Couldn't check your background exports/;

describe("BackgroundExports under a failing read", () => {
  it("says the read failed and offers Retry instead of rendering 'no jobs'", async () => {
    const list = vi
      .spyOn(api, "listExports")
      .mockRejectedValueOnce(new NetworkError())
      .mockResolvedValue([job({ status: "ready" })]);
    renderWithApp(<BackgroundExports familyId="fam_demo" />);

    expect(await screen.findByText(EXPORTS_FAILED)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));

    expect(await screen.findByRole("button", { name: /download/i })).toBeTruthy();
    expect(screen.queryByText(EXPORTS_FAILED)).toBeNull();
    expect(list).toHaveBeenCalledTimes(2);
  });

  it("does not offer Prepare while it cannot see what is already being prepared", async () => {
    vi.spyOn(api, "listExports").mockRejectedValue(new NetworkError());
    renderWithApp(<BackgroundExports familyId="fam_demo" />);

    await screen.findByText(EXPORTS_FAILED);
    expect(
      (screen.getByRole("button", { name: "Prepare archive" }) as HTMLButtonElement).disabled,
    ).toBe(true);
    expect(
      (screen.getByRole("button", { name: "Prepare backup" }) as HTMLButtonElement).disabled,
    ).toBe(true);
  });

  it("aFailingPollBacksOff", async () => {
    vi.useFakeTimers();
    const list = vi
      .spyOn(api, "listExports")
      .mockResolvedValueOnce([job({ status: "running" })])
      .mockRejectedValue(new NetworkError());
    renderWithApp(<BackgroundExports familyId="fam_demo" />);
    await advance(0);
    expect(list).toHaveBeenCalledTimes(1);

    await advance(2_500); // the running job's poll — and the server stops answering
    expect(list).toHaveBeenCalledTimes(2);
    await advance(29_000);
    expect(list).toHaveBeenCalledTimes(2); // not every 2.5 s against a dead server
    await advance(1_000);
    expect(list).toHaveBeenCalledTimes(3);

    // The retained row stays, and the failure is said with it.
    expect(screen.getByText(EXPORTS_FAILED)).toBeTruthy();
    expect(screen.getByLabelText("Working")).toBeTruthy();
  });

  it("aSlowPollDoesNotCancelItsOwnRead", async () => {
    vi.useFakeTimers();
    let answer!: (jobs: ExportJob[]) => void;
    const list = vi
      .spyOn(api, "listExports")
      .mockResolvedValueOnce([job({ status: "running" })])
      .mockImplementationOnce(() => new Promise<ExportJob[]>((resolve) => (answer = resolve)))
      .mockResolvedValue([job({ status: "ready" })]);
    renderWithApp(<BackgroundExports familyId="fam_demo" />);
    await advance(0);

    await advance(2_500); // the poll starts; its answer takes far longer than the interval
    expect(list).toHaveBeenCalledTimes(2);
    await advance(10_000); // four more intervals pass while it is still in flight
    expect(list).toHaveBeenCalledTimes(2); // joined, not cancelled and restarted

    await act(async () => {
      answer([job({ status: "ready" })]);
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(screen.getByRole("button", { name: /download/i })).toBeTruthy();
  });
});

const connection: Connection = {
  id: "conn-1",
  created_at: "2026-09-01T00:00:00Z",
  direction: "outgoing",
  other_family_id: "fam_other",
  other_family_name: "Smith family",
  relationship_label: null,
  status: "accepted",
};

const grant = (overrides: Partial<Schemas["BreakGlassGrantOut"]> = {}): Schemas["BreakGlassGrantOut"] => ({
  id: "grant-1",
  active: true,
  connection_id: "conn-1",
  created_at: "2026-09-01T00:00:00Z",
  delay_hours: 24,
  include_private: false,
  link_expires_days: 7,
  member_id: "mem_grandpa",
  member_name: "Grandpa Smith",
  sections: [],
  key_epoch: 0,
  rekey_required: false,
  can_set_keys: false,
  ...overrides,
});

const breakGlassRequest = (
  overrides: Partial<Schemas["BreakGlassRequestOut"]> = {},
): Schemas["BreakGlassRequestOut"] => ({
  id: "req-1",
  created_at: "2026-09-24T08:00:00Z",
  grant_id: "grant-1",
  include_private: false,
  member_id: "mem_self",
  member_name: "Jane Doe",
  requester_family_name: "Smith family",
  status: "pending",
  veto_deadline: "2026-09-25T08:00:00Z",
  ...overrides,
});

const GRANTEE_FAILED = /Couldn't check emergency access just now/;

describe("BreakGlassPanel (grantee side) under a failing read", () => {
  it("shows the failure instead of hiding the section", async () => {
    vi.spyOn(api, "listBreakGlassGrants").mockResolvedValue([]);
    vi.spyOn(api, "listAvailableBreakGlass").mockRejectedValue(new NetworkError());
    vi.spyOn(api, "listBreakGlassOutgoing").mockRejectedValue(new NetworkError());
    renderWithApp(<BreakGlassPanel connection={connection} familyId="fam_demo" members={demoMembers} />);

    expect(await screen.findByText(GRANTEE_FAILED)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Try again" })).toBeTruthy();
  });

  it("offers no Request while it cannot see whether one was already made", async () => {
    vi.spyOn(api, "listBreakGlassGrants").mockResolvedValue([]);
    vi.spyOn(api, "listAvailableBreakGlass").mockResolvedValue([grant()]);
    const outgoing = vi
      .spyOn(api, "listBreakGlassOutgoing")
      .mockRejectedValueOnce(new NetworkError())
      .mockResolvedValue([breakGlassRequest({ member_id: "mem_grandpa", member_name: "Grandpa Smith" })]);
    renderWithApp(<BreakGlassPanel connection={connection} familyId="fam_demo" members={demoMembers} />);

    expect(await screen.findByText(GRANTEE_FAILED)).toBeTruthy();
    expect(screen.getByText("Grandpa Smith")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Request" })).toBeNull();

    // Retry re-reads the list that failed — and the request that WAS there appears.
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText(/Pending until/)).toBeTruthy();
    expect(screen.queryByText(GRANTEE_FAILED)).toBeNull();
    expect(outgoing).toHaveBeenCalledTimes(2);
  });

  it("still offers a released report when only the grants read failed", async () => {
    // The rows hang off the grants list, so a failed grants read hid a request the requests
    // read DID return — the released report link, in an emergency, behind a Try again.
    vi.spyOn(api, "listBreakGlassGrants").mockResolvedValue([]);
    vi.spyOn(api, "listAvailableBreakGlass").mockRejectedValue(new NetworkError());
    vi.spyOn(api, "listBreakGlassOutgoing").mockResolvedValue([
      breakGlassRequest({
        id: "req-released",
        member_id: "mem_grandpa",
        member_name: "Grandpa Smith",
        status: "released",
        url: "https://app.example/r/abc",
      }),
      breakGlassRequest({ id: "req-pending", member_id: "mem_gran", member_name: "Granny Smith" }),
      breakGlassRequest({ id: "req-vetoed", member_id: "mem_aunt", member_name: "Aunt Smith", status: "vetoed" }),
    ]);
    renderWithApp(<BreakGlassPanel connection={connection} familyId="fam_demo" members={demoMembers} />);

    expect(await screen.findByText(GRANTEE_FAILED)).toBeTruthy();
    const link = await screen.findByRole("link", { name: "Open report" });
    expect(link.getAttribute("href")).toBe("https://app.example/r/abc");
    expect(screen.getByText("Grandpa Smith")).toBeTruthy();
    expect(screen.getByText("Granny Smith")).toBeTruthy();
    expect(screen.getByText(/Pending until/)).toBeTruthy();
    // Nothing to request against: which grants exist is what failed.
    expect(screen.queryByRole("button", { name: "Request" })).toBeNull();

    // While the grants are re-read they are still unknown — TanStack v5 puts a query with no
    // data back to pending with no error on a refetch — so the fallback rows must stay.
    const grants = vi.spyOn(api, "listAvailableBreakGlass").mockReturnValue(new Promise(() => {}));
    const before = grants.mock.calls.length;
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(grants.mock.calls.length).toBe(before + 1);
    // TanStack publishes the pending state through a setTimeout(0): wait for the notice to go.
    await waitFor(() => expect(screen.queryByText(GRANTEE_FAILED)).toBeNull());
    expect(screen.getByRole("link", { name: "Open report" }).getAttribute("href")).toBe("https://app.example/r/abc");
    expect(screen.queryByRole("button", { name: "Request" })).toBeNull();
  });

  it("never links a released report address that is not https", async () => {
    vi.spyOn(api, "listBreakGlassGrants").mockResolvedValue([]);
    vi.spyOn(api, "listAvailableBreakGlass").mockRejectedValue(new NetworkError());
    vi.spyOn(api, "listBreakGlassOutgoing").mockResolvedValue([
      breakGlassRequest({
        id: "req-released", member_id: "mem_grandpa", member_name: "Grandpa Smith",
        status: "released", url: "javascript:alert(1)",
      }),
    ]);
    renderWithApp(<BreakGlassPanel connection={connection} familyId="fam_demo" members={demoMembers} />);
    expect(await screen.findByText(GRANTEE_FAILED)).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Open report" })).toBeNull();
    expect(document.querySelector('a[href^="javascript:"]')).toBeNull();
  });
});

describe("BreakGlassPanel (owner side) under a failing read", () => {
  it("says the grants could not be checked instead of listing none", async () => {
    vi.spyOn(api, "listBreakGlassGrants").mockRejectedValue(new NetworkError());
    vi.spyOn(api, "listAvailableBreakGlass").mockResolvedValue([]);
    vi.spyOn(api, "listBreakGlassOutgoing").mockResolvedValue([]);
    renderWithApp(<BreakGlassPanel connection={connection} familyId="fam_demo" members={demoMembers} />);

    expect(await screen.findByText(/Couldn't check the emergency access you've granted/)).toBeTruthy();
  });
});

const VETO_FAILED = /Couldn't check for emergency-access requests/;

describe("IncomingBreakGlassCard (the veto card) under a failing read", () => {
  it("aFailedVetoReadIsShownNotHidden", async () => {
    const reqs = vi
      .spyOn(api, "listBreakGlassRequests")
      .mockRejectedValueOnce(new NetworkError())
      .mockResolvedValue([breakGlassRequest()]);
    renderWithApp(<IncomingBreakGlassCard familyId="fam_demo" />);

    expect(await screen.findByText(VETO_FAILED)).toBeTruthy();
    expect(screen.getByText(/its veto window is still running/)).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("button", { name: "Decline" })).toBeTruthy();
    expect(screen.queryByText(VETO_FAILED)).toBeNull();
    expect(reqs).toHaveBeenCalledTimes(2);
  });

  it("keeps a pending request's Decline under a failed poll, and says the poll failed", async () => {
    vi.useFakeTimers();
    vi.spyOn(api, "listBreakGlassRequests")
      .mockResolvedValueOnce([breakGlassRequest()])
      .mockRejectedValue(new NetworkError());
    renderWithApp(<IncomingBreakGlassCard familyId="fam_demo" />);
    await advance(0);
    expect(screen.getByRole("button", { name: "Decline" })).toBeTruthy();
    expect(screen.queryByText(VETO_FAILED)).toBeNull();

    await advance(30_000);
    await settle();
    expect(screen.getByText(VETO_FAILED)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Decline" })).toBeTruthy();
  });

  it("keeps checking, so a request that arrives while the page is open appears", async () => {
    vi.useFakeTimers();
    const reqs = vi
      .spyOn(api, "listBreakGlassRequests")
      .mockResolvedValueOnce([])
      .mockResolvedValue([breakGlassRequest()]);
    renderWithApp(<IncomingBreakGlassCard familyId="fam_demo" />);
    await advance(0);
    expect(screen.queryByRole("button", { name: "Decline" })).toBeNull();

    await advance(30_000);
    await settle();
    expect(reqs).toHaveBeenCalledTimes(2);
    expect(screen.getByRole("button", { name: "Decline" })).toBeTruthy();
  });
});

const CONNECTIONS_FAILED = /Couldn't load your connections/;

describe("ConnectionsPage under a failing connections read", () => {
  // The break-glass panels mount only inside the connections list, so a failed connections read
  // rendered as "No connections yet" also hid a released emergency report and its countdown.
  function stubPageReads() {
    vi.spyOn(api, "featureFlags").mockResolvedValue({});
    vi.spyOn(api, "listMembers").mockResolvedValue(demoMembers);
    vi.spyOn(api, "connectedTree").mockRejectedValue(new NetworkError());
    vi.spyOn(api, "listBreakGlassRequests").mockResolvedValue([]);
    vi.spyOn(api, "listBreakGlassGrants").mockResolvedValue([]);
    vi.spyOn(api, "listAvailableBreakGlass").mockResolvedValue([]);
    vi.spyOn(api, "listBreakGlassOutgoing").mockResolvedValue([]);
  }

  it("aFailedConnectionsReadIsNotNoConnections", async () => {
    stubPageReads();
    const list = vi
      .spyOn(api, "listConnections")
      .mockRejectedValueOnce(new NetworkError())
      .mockResolvedValue([connection]);
    renderWithApp(
      <MemoryRouter>
        <ConnectionsPage />
      </MemoryRouter>,
    );

    const failure = (await screen.findByText(CONNECTIONS_FAILED)).closest("[role=alert]") as HTMLElement;
    expect(screen.queryByText("No connections yet")).toBeNull();

    // The connected-family card below reads (and fails) on its own, with its own Try again.
    fireEvent.click(within(failure.parentElement!).getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("Smith family")).toBeTruthy();
    expect(screen.queryByText(CONNECTIONS_FAILED)).toBeNull();
    expect(list).toHaveBeenCalledTimes(2);
  });

  it("keeps the connections it last saw under a failed re-read, and says the re-read failed", async () => {
    stubPageReads();
    vi.spyOn(api, "listConnections")
      .mockResolvedValueOnce([connection])
      .mockRejectedValue(new NetworkError());
    renderWithApp(
      <MemoryRouter>
        <ConnectionsPage />
      </MemoryRouter>,
    );
    expect(await screen.findByText("Smith family")).toBeTruthy();

    await act(async () => {
      await qc!.refetchQueries({ queryKey: ["connections"] });
    });
    expect(screen.getByText(CONNECTIONS_FAILED)).toBeTruthy();
    expect(screen.getByText("Smith family")).toBeTruthy();
    expect(screen.queryByText("No connections yet")).toBeNull();
  });
});

describe("PollReadError", () => {
  it("aTryAgainIsDescribedByItsMessage", () => {
    // A page can hold several notices: a bare "Try again" does not say
    // which read it re-runs, so the button is described by its own message.
    render(<PollReadError message="X didn't load" onRetry={() => {}} checking={false} />);
    const btn = screen.getByRole("button", { name: "Try again" });
    const id = btn.getAttribute("aria-describedby");
    expect(id).toBeTruthy();
    expect(document.getElementById(id ?? "")?.textContent).toBe("X didn't load");
  });
});

it("keeps the designed poll's Checking label and disables repeated Retry without changing the alert", () => {
  const onRetry = vi.fn();
  const props = { message: "Couldn't check your readings", onRetry };
  const view = render(<PollReadError {...props} checking={false} />);
  const alert = screen.getByRole("alert");
  fireEvent.click(screen.getByRole("button", { name: "Try again", description: props.message }));
  view.rerender(<PollReadError {...props} checking />);
  const checking = screen.getByRole("button", { name: "Checking…", description: props.message }) as HTMLButtonElement;
  expect(checking.disabled).toBe(true);
  expect(checking.getAttribute("aria-busy")).toBe("true");
  expect(screen.getByRole("alert")).toBe(alert);
  expect(alert.textContent).toBe(props.message);
  expect(alert.contains(checking)).toBe(false);
  fireEvent.click(checking);
  expect(onRetry).toHaveBeenCalledTimes(1);
});

it("presents a typed stale poll with canonical Retry and no raw diagnostics in the alert", () => {
  const id = "c2959ed8-d071-45dd-970b-ad3570aeeae6";
  render(<PollReadError message="Couldn't check your readings" subject="your readings" stale
    checking={false} onRetry={() => {}} failure={{ kind: "server", requestId: id }} />);
  const alert = screen.getByRole("alert");
  expect(alert.textContent).toContain("Couldn't refresh your readings. Showing the last information that loaded.");
  const retry = screen.getByRole("button", { name: "Retry" });
  expect(alert.contains(retry)).toBe(false);
  expect(alert.contains(screen.getByText(`Reference: ${id}`))).toBe(false);
});
