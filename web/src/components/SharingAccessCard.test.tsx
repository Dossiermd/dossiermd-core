import { vi } from "vitest";

// The shared setup Proxy-mocks every mutation-named api method (and "sharesOverview", which
// starts with "share"), so vi.spyOn can't reach them — spy on the real module instead.
vi.unmock("@/lib/api");
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

import { onlineManager, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { toast } from "sonner";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { api } from "@/lib/api";
import { createQueryClient } from "@/lib/queryClient";
import type { Schemas } from "@/lib/schema";
import type { Connection, ShareOverviewItem } from "@/lib/types";
import { SharingAccessCard } from "./SharingAccessCard";

const unit = vi.hoisted(() => ({ id: "f1" }));
vi.mock("@/providers/UnitProvider", () => ({
  useUnit: () => ({ activeUnit: { id: unit.id } }),
}));
const permissions = vi.hoisted(() => ({ canManage: true, canEdit: true }));
vi.mock("@/lib/roles", () => ({
  useUnitRole: () => permissions,
}));

const item = (over: Partial<ShareOverviewItem>): ShareOverviewItem => ({
  kind: "connection",
  id: "c1",
  title: "Smith family",
  subtitle: "Connected family",
  status: "active",
  created_at: "2026-09-01T10:00:00Z",
  password_protected: false,
  review_required: false,
  can_revoke: true,
  ...over,
});

const schedule = (
  over: Partial<Schemas["ReportScheduleOverviewItem"]> = {},
): Schemas["ReportScheduleOverviewItem"] => ({
  id: "s1",
  title: "Alex",
  created_at: "2026-09-01T10:00:00Z",
  password_protected: false,
  created_by_name: "Jamie",
  recipient_email: "gp@example.com",
  cadence: "weekly",
  member_id: "p1",
  template_id: "t1",
  active: true,
  last_status: "",
  ...over,
});

/** The Connections list's row for the overview's connection item "c1". */
const connection = (status: Connection["status"], direction = "outgoing"): Connection => ({
  id: "c1",
  status,
  direction,
  other_family_id: "f2",
  other_family_name: "Smith family",
  relationship_label: null,
  created_at: "2026-09-01T10:00:00Z",
});

function mount(
  items: ShareOverviewItem[],
  qc = new QueryClient({ defaultOptions: { queries: { retry: false } } }),
  reportSchedules?: Schemas["ReportScheduleOverviewItem"][],
) {
  vi.spyOn(api, "sharesOverview").mockResolvedValue(
    reportSchedules ? { items, report_schedules: reportSchedules } : { items },
  );
  render(
    <QueryClientProvider client={qc}>
      <SharingAccessCard />
    </QueryClientProvider>,
  );
  return qc;
}

/** A connection row's Revoke waits for the Connections list (it tells a request from a
 *  connection), so click it only once it's enabled. */
async function clickRevoke(user: ReturnType<typeof userEvent.setup>) {
  const button = await screen.findByRole("button", { name: "Revoke" });
  await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
  await user.click(button);
}

beforeEach(() => {
  unit.id = "f1";
  permissions.canManage = true;
  permissions.canEdit = true;
  vi.spyOn(api, "listConnections").mockResolvedValue([connection("accepted")]);
  vi.spyOn(api, "revokeConnection").mockResolvedValue({
    id: "c1", status: "revoked", relationships_not_kept: 0,
  } as Awaited<ReturnType<typeof api.revokeConnection>>);
  vi.spyOn(api, "revokeRecordShare").mockResolvedValue(undefined);
});

afterEach(() => {
  cleanup();
  onlineManager.setOnline(true);
  vi.restoreAllMocks();
  vi.mocked(toast.success).mockClear();
});

describe("SharingAccessCard", () => {
  /**
   * The overview disconnected with a fixed "remove people +
   * revoke every share" under copy that only said "removes data shared with them" — a second
   * disconnect UI that offered neither choice. It must open the one canonical dialog.
   */
  it("offers keep/remove and the revoke switch when disconnecting a family", async () => {
    const user = userEvent.setup();
    mount([item({})]);
    await clickRevoke(user);

    const dialog = await screen.findByRole("dialog", { name: "Disconnect from Smith family?" });
    const inDialog = within(dialog);
    expect(inDialog.getByRole("button", { name: /Keep their people in my tree/ })).toBeTruthy();
    expect(inDialog.getByRole("button", { name: /Remove from my tree/ })).toBeTruthy();
    expect(
      inDialog
        .getByRole("switch", { name: "Also revoke records you shared with Smith family" })
        .getAttribute("aria-checked"),
    ).toBe("false");
    expect(
      inDialog.getByText(/it ends in both directions: grants are switched off/),
    ).toBeTruthy();
    expect(api.revokeConnection).not.toHaveBeenCalled();

    await user.click(inDialog.getByRole("button", { name: "Keep & disconnect" }));
    await waitFor(() =>
      expect(api.revokeConnection).toHaveBeenCalledWith("f1", "c1", "accepted", "preserve", false),
    );
  });

  /**
   * The overview lists connection REQUESTS too ("Connection pending"), and their Revoke opened
   * the full disconnect dialog: "Keep their people in my tree" by default, then "Disconnected —
   * Smith family's people kept in your tree" for a request nobody ever accepted. A pending
   * request is only cancelled.
   */
  it("cancels a pending connection request without the keep/remove choice", async () => {
    vi.mocked(api.listConnections).mockResolvedValue([connection("pending")]);
    const user = userEvent.setup();
    mount([item({ subtitle: "Connection pending" })]);
    await clickRevoke(user);

    const dialog = await screen.findByRole("dialog", { name: "Cancel this connection request?" });
    const inDialog = within(dialog);
    expect(inDialog.queryByRole("button", { name: /Keep their people in my tree/ })).toBeNull();
    expect(inDialog.queryByRole("button", { name: /Remove from my tree/ })).toBeNull();
    expect(inDialog.queryByRole("switch")).toBeNull();

    await user.click(inDialog.getByRole("button", { name: "Cancel request" }));
    await waitFor(() => expect(api.revokeConnection).toHaveBeenCalledWith("f1", "c1", "pending"));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Request cancelled"));
    expect(vi.mocked(toast.success).mock.calls.flat().join(" ")).not.toMatch(/kept/);
  });

  it("declines a request the other family sent instead of revoking it", async () => {
    vi.mocked(api.listConnections).mockResolvedValue([connection("pending", "incoming")]);
    vi.spyOn(api, "rejectConnection").mockResolvedValue({ id: "c1", status: "rejected" } as Connection);
    const user = userEvent.setup();
    mount([item({ subtitle: "Connection pending" })]);
    await user.click(await screen.findByRole("button", { name: "Decline" }));
    const dialog = await screen.findByRole("dialog", { name: "Decline this connection request?" });
    await user.click(within(dialog).getByRole("button", { name: "Decline" }));
    await waitFor(() => expect(api.rejectConnection).toHaveBeenCalledWith("c1"));
    expect(api.revokeConnection).not.toHaveBeenCalled();
  });

  it("says an accepted connection changed when the other side disconnects meanwhile", async () => {
    const user = userEvent.setup();
    const qc = mount([item({})]);
    await clickRevoke(user);
    await screen.findByRole("dialog", { name: "Disconnect from Smith family?" });
    vi.mocked(api.listConnections).mockResolvedValue([connection("revoked")]);
    await act(() => qc.invalidateQueries({ queryKey: ["connections", "f1"] }));
    const dialog = await screen.findByRole("dialog", { name: "This connection changed" });
    expect(dialog.textContent).not.toMatch(/haven't connected yet/);
    expect(api.revokeConnection).not.toHaveBeenCalled();
  });

  /** A cached overview can still list a connection that is over. The notice alone left the row
   *  there, so every Revoke led straight back to it. */
  it("drops a row whose connection had already ended", async () => {
    vi.mocked(api.listConnections).mockResolvedValue([connection("revoked")]);
    const user = userEvent.setup();
    mount([item({})]);
    const button = await screen.findByRole("button", { name: "Revoke" });
    await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
    vi.mocked(api.sharesOverview).mockResolvedValue({ items: [] });
    await user.click(button);
    expect(await screen.findByRole("dialog", { name: "This connection changed" })).toBeTruthy();
    await waitFor(() => expect(screen.queryByText("Smith family")).toBeNull());
    expect(api.revokeConnection).not.toHaveBeenCalled();
  });

  /** Without the Connections list a request and a connection look alike, so neither can be ended
   *  until the list is read. */
  it("holds Revoke and offers a retry when the connection's status can't be read", async () => {
    vi.mocked(api.listConnections).mockRejectedValueOnce(new Error("offline"));
    const user = userEvent.setup();
    mount([item({})]);
    expect(await screen.findByText(/Couldn't check your connections/)).toBeTruthy();
    expect((screen.getByRole("button", { name: "Revoke" }) as HTMLButtonElement).disabled).toBe(true);
    await user.click(screen.getByRole("button", { name: "Try again" }));
    await clickRevoke(user);
    expect(await screen.findByRole("dialog", { name: "Disconnect from Smith family?" })).toBeTruthy();
    expect(screen.queryByText(/Couldn't check your connections/)).toBeNull();
  });

  /** Guard: Revoke on a connection waits for the Connections list — clicked before it lands,
   *  a request would open the full dialog and toast "people kept" for it. */
  it("keeps a connection's Revoke disabled while the Connections list loads", async () => {
    vi.mocked(api.listConnections).mockReturnValue(new Promise(() => {}));
    mount([item({ subtitle: "Connection pending" })]);
    const button = await screen.findByRole("button", { name: "Revoke" });
    await waitFor(() => expect(api.listConnections).toHaveBeenCalledWith("f1"));
    expect((button as HTMLButtonElement).disabled).toBe(true);
  });

  /**
   * The status came from whatever the Connections page last cached (the app keeps a read fresh
   * for 15 s), so a request the other family has since accepted still read "pending": Revoke was
   * clickable at once, and "Cancel request" sent remove — a disconnect nobody chose. The card
   * re-reads the list when it opens and holds Revoke until that read lands.
   */
  it("re-reads a cached connection status before offering to cancel it", async () => {
    let answer: (rows: Connection[]) => void = () => {};
    vi.mocked(api.listConnections).mockReturnValue(new Promise((r) => (answer = r)));
    const qc = createQueryClient();
    qc.setQueryData(["connections", "f1"], [connection("pending")]);
    const user = userEvent.setup();
    mount([item({ subtitle: "Connection pending" })], qc);

    const button = await screen.findByRole("button", { name: "Revoke" });
    await waitFor(() => expect(api.listConnections).toHaveBeenCalledWith("f1"));
    expect((button as HTMLButtonElement).disabled).toBe(true);

    answer([connection("accepted")]);
    await clickRevoke(user);
    const dialog = await screen.findByRole("dialog", { name: "Disconnect from Smith family?" });
    expect(within(dialog).getByRole("button", { name: /Keep their people in my tree/ })).toBeTruthy();
    expect(screen.queryByRole("dialog", { name: "Cancel this connection request?" })).toBeNull();
  });

  /** A re-read that fails, or that never starts because the browser is offline, leaves the old
   *  cached list in place; that stale "pending" must not end anything. */
  it.each([true, false])("holds Revoke on a status that is only cached (online: %s)", async (online) => {
    onlineManager.setOnline(online);
    vi.mocked(api.listConnections).mockRejectedValue(new Error("offline"));
    const qc = createQueryClient();
    qc.setQueryData(["connections", "f1"], [connection("pending")]);
    qc.setQueryData(["shares-overview", "f1"], { items: [item({ subtitle: "Connection pending" })] });
    mount([item({ subtitle: "Connection pending" })], qc);
    expect(await screen.findByText(/Couldn't check your connections/)).toBeTruthy();
    expect((screen.getByRole("button", { name: "Revoke" }) as HTMLButtonElement).disabled).toBe(true);
  });

  /** Revoking a record share must refresh every view built from shares, not just the
   *  overview (the family-history timeline reads the same shares). */
  it("refreshes shared-record views after revoking a record share", async () => {
    const user = userEvent.setup();
    const qc = mount([item({ kind: "record_share", id: "s1", title: "Asthma", subtitle: "Shared with Smith family" })]);
    qc.setQueryData(["family-history", "f1"], { entries: [] });
    await user.click(await screen.findByRole("button", { name: "Revoke" }));
    const dialog = await screen.findByRole("dialog", { name: /Revoke access\?/ });
    await user.click(within(dialog).getByRole("button", { name: "Revoke" }));
    await waitFor(() => expect(api.revokeRecordShare).toHaveBeenCalledWith("f1", "s1"));
    await waitFor(() =>
      expect(qc.getQueryState(["family-history", "f1"])?.isInvalidated).toBe(true),
    );
    expect(api.revokeConnection).not.toHaveBeenCalled();
  });
});

it("shows a scheduled report's creator, person and recipient and pauses future emails", async () => {
  permissions.canManage = false;
  const user = userEvent.setup();
  vi.spyOn(api, "updateReportSchedule").mockResolvedValue({} as Awaited<ReturnType<typeof api.updateReportSchedule>>);
  const sentLink = item({ kind: "report_link", id: "l1", title: "Previously sent report" });
  mount([sentLink], undefined, [schedule()]);
  expect(await screen.findByText("Alex")).toBeTruthy();
  expect(screen.getByText("Scheduled report · Weekly · To gp@example.com · Set up by Jamie")).toBeTruthy();
  await user.click(screen.getByRole("button", { name: "Pause" }));
  const dialog = await screen.findByRole("dialog", { name: "Pause scheduled reports?" });
  expect(within(dialog).getByText(/Previously sent links remain active/)).toBeTruthy();
  vi.mocked(api.sharesOverview).mockResolvedValue({ items: [sentLink], report_schedules: [] });
  await user.click(within(dialog).getByRole("button", { name: "Pause" }));
  await waitFor(() => expect(api.updateReportSchedule).toHaveBeenCalledWith("f1", "s1", { active: false }));
  await waitFor(() => expect(screen.queryByText("Alex")).toBeNull());
  expect(screen.getByText("Previously sent report")).toBeTruthy();
});


it("lets a viewer review scheduled reports without a pause action", async () => {
  permissions.canManage = false;
  permissions.canEdit = false;
  mount([], undefined, [schedule()]);
  expect(await screen.findByText("Alex")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Pause" })).toBeNull();
});

it("shows a review-paused schedule with its reason", async () => {
  const reason = "Review this report’s sections before scheduled sending resumes.";
  mount([], undefined, [schedule({ active: false, last_status: reason })]);
  expect(await screen.findByText("Alex")).toBeTruthy();
  expect(
    screen.getByText(`Scheduled report · Weekly · To gp@example.com · Set up by Jamie · ${reason}`),
  ).toBeTruthy();
});

it("shows a policy-paused schedule with the policy-denied copy, never the raw code", async () => {
  mount([], undefined, [schedule({ active: false, last_status: "policy_denied" })]);
  expect(await screen.findByText("Alex")).toBeTruthy();
  expect(screen.getByText(
    "Scheduled report · Weekly · To gp@example.com · Set up by Jamie · This action is no longer available for this family.",
  )).toBeTruthy();
  expect(screen.queryByText(/policy_denied/)).toBeNull();
});

it("renders a legacy overview without the additive schedules field", async () => {
  mount([item({ kind: "document_link", title: "Scan", subtitle: "Public document link" })]);
  expect(await screen.findByText("Scan")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Revoke" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Pause" })).toBeNull();
});

// A member revokes only the links they created; an owner/admin any. The server says
// which per caller (`can_revoke`), and the card offers Revoke only where it is true.
describe("SharingAccessCard — link revoke ownership", () => {
  it("hides Revoke on another person's link for a member", async () => {
    permissions.canManage = false;
    mount([
      item({ kind: "document_link", id: "d1", title: "Their scan", subtitle: "Public document link", can_revoke: false }),
      item({ kind: "report_link", id: "l1", title: "Their report", subtitle: "Report link", can_revoke: false }),
    ]);
    expect(await screen.findByText("Their scan")).toBeTruthy();
    expect(screen.getByText("Their report")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Revoke" })).toBeNull();
  });

  it("keeps Revoke on the member's own link", async () => {
    permissions.canManage = false;
    mount([item({ kind: "report_link", id: "l1", title: "My report", subtitle: "Report link", can_revoke: true })]);
    expect(await screen.findByText("My report")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Revoke" })).toBeTruthy();
  });

  it("keeps Revoke when an older server omits can_revoke", async () => {
    const legacy: Partial<ShareOverviewItem> = item({ kind: "document_link", id: "d1", title: "Scan", subtitle: "Public document link" });
    delete legacy.can_revoke;
    mount([legacy as ShareOverviewItem]);
    expect(await screen.findByText("Scan")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Revoke" })).toBeTruthy();
  });
});

// Legacy link review copy, and a failed read never says "nothing shared".
describe("SharingAccessCard — report review state", () => {
  it("marks a legacy report link for review and keeps Revoke", async () => {
    mount([item({ kind: "report_link", id: "l1", title: "Alex", subtitle: "Report link", review_required: true })]);
    expect(await screen.findByText("Review this link’s sections")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Revoke" })).toBeTruthy();
  });

  it("shows a load error, never the empty state, when the overview read fails", async () => {
    vi.spyOn(api, "sharesOverview").mockRejectedValue(new Error("offline"));
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <SharingAccessCard />
      </QueryClientProvider>,
    );
    expect(await screen.findByText("Couldn't load what you're sharing")).toBeTruthy();
    expect(screen.queryByText(/No links, connections, shared records or scheduled reports/)).toBeNull();
  });
});

// Truthful read states and every grant category on the Sharing inventory.
describe("SharingAccessCard — access inventory", () => {
  const NO_GRANTS =
    "No links, connections, shared records or scheduled reports are active right now. Logins to this family are listed separately.";

  // The four kinds of access introduce the Sharing PAGE once (pages/SharingPage.test.tsx asserts
  // them against the fixture); the card itself does not repeat them.
  it("does not repeat the page's access introduction", async () => {
    mount([]);
    expect(screen.queryByText("Users and logins")).toBeNull();
  });

  it("lists every grant category, including a review-paused schedule and history", async () => {
    const user = userEvent.setup();
    mount(
      [
        item({ kind: "document_link", id: "d1", title: "Scan", subtitle: "Public document link" }),
        item({ kind: "report_link", id: "l1", title: "Report for Alex", subtitle: "Report link" }),
        item({ kind: "connection", id: "c1", title: "Smith family" }),
        item({ kind: "record_share", id: "r1", title: "Asthma", subtitle: "Shared with Smith family" }),
        item({ kind: "report_link", id: "l0", title: "Old report", subtitle: "Report link", status: "revoked" }),
      ],
      undefined,
      [
        schedule({ id: "s1", title: "Alex weekly" }),
        schedule({ id: "s2", title: "Alex paused", active: false, last_status: "Review this report’s sections before scheduled sending resumes." }),
      ],
    );
    for (const title of ["Scan", "Report for Alex", "Smith family", "Asthma", "Alex weekly", "Alex paused"]) {
      expect(await screen.findByText(title)).toBeTruthy();
    }
    expect(screen.getByText("Paused")).toBeTruthy();
    // A paused schedule offers no Pause (resume needs a fresh review on Reports); the active one does.
    expect(screen.getAllByRole("button", { name: "Pause" })).toHaveLength(1);
    expect(screen.queryByText(NO_GRANTS)).toBeNull();
    await user.click(screen.getByRole("button", { name: /Past shares \(1\)/ }));
    expect(screen.getByText("Old report")).toBeTruthy();
  });

  it("never invents an active schedule from a legacy row without a status", async () => {
    const legacy = schedule({ title: "Legacy schedule" }) as Partial<Schemas["ReportScheduleOverviewItem"]>;
    delete legacy.active;
    mount([], undefined, [legacy as Schemas["ReportScheduleOverviewItem"]]);
    expect(await screen.findByText("Legacy schedule")).toBeTruthy();
    expect(screen.getByText("Status unknown")).toBeTruthy();
    expect(screen.queryByText("Paused")).toBeNull();
    expect(screen.queryByRole("button", { name: /Resume/ })).toBeNull();
  });

  it("says no external grants only from a read that answered", async () => {
    mount([], undefined, []);
    expect(await screen.findByText(NO_GRANTS)).toBeTruthy();
  });

  it("keeps stale rows and says the refresh failed", async () => {
    const qc = mount([item({ kind: "document_link", id: "d1", title: "Scan", subtitle: "Public document link" })]);
    expect(await screen.findByText("Scan")).toBeTruthy();
    vi.mocked(api.sharesOverview).mockRejectedValue(new Error("offline"));
    await qc.refetchQueries({ queryKey: ["shares-overview", "f1"] });
    expect(await screen.findByText("Couldn't refresh what you're sharing. Showing the last information that loaded.")).toBeTruthy();
    expect(screen.getByText("Scan")).toBeTruthy();
    expect(screen.queryByText(NO_GRANTS)).toBeNull();
  });
});

// A confirm opened for one family's grant must not survive a family switch —
// confirming it would revoke the old family's item id against the new family.
it("drops an open revoke confirm when the family changes", async () => {
  const user = userEvent.setup();
  vi.spyOn(api, "revokeReportLink").mockResolvedValue(undefined);
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  vi.spyOn(api, "sharesOverview").mockImplementation(async (fid: string) =>
    fid === "f1"
      ? { items: [item({ kind: "report_link", id: "l1", title: "Alex report" })] }
      : { items: [item({ kind: "report_link", id: "l2", title: "Sam report" })] },
  );
  const tree = () => (
    <QueryClientProvider client={qc}>
      <SharingAccessCard />
    </QueryClientProvider>
  );
  const view = render(tree());
  expect(await screen.findByText("Alex report")).toBeTruthy();
  await user.click(screen.getByRole("button", { name: "Revoke" }));
  expect(await screen.findByRole("dialog", { name: /Revoke access\?/ })).toBeTruthy();
  unit.id = "f2";
  view.rerender(tree());
  expect(await screen.findByText("Sam report")).toBeTruthy();
  await waitFor(() => expect(screen.queryByRole("dialog", { name: /Revoke access\?/ })).toBeNull());
  expect(api.revokeReportLink).not.toHaveBeenCalled();
});
