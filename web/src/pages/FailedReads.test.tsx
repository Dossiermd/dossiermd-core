// A failed read rendered the page's empty state: "No people yet", "No activity", "Request not
// found". Each case fails the read and asserts the page says so, offers Try again, and never
// shows its empty copy; a failed refresh keeps what had loaded.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { historyPageOf } from "@/lib/historyPage";
import { api, NetworkError } from "@/lib/api";
import type { Connection, Member } from "@/lib/types";
import { AuditPage } from "./AuditPage";
import { ConnectionReviewPage } from "./ConnectionReviewPage";
import { ConnectionsPage } from "./ConnectionsPage";
import { PeoplePage } from "./PeoplePage";

vi.mock("@/providers/AuthProvider", async () => {
  const { createContext } = await import("react");
  const auth = { user: { id: "u", is_demo: false, hidden_features: [] } };
  return { useAuth: () => auth, AuthContext: createContext(auth) };
});
vi.mock("@/providers/UnitProvider", async () => {
  const { createContext } = await import("react");
  const unit = { activeUnit: { id: "f", name: "Fictional family", role: "owner" }, units: [] };
  return { useUnit: () => unit, UnitContext: createContext(unit) };
});
vi.mock("@/lib/roles", () => ({ useUnitRole: () => ({ canEdit: true, canManage: true }) }));
vi.mock("@/lib/featureFlags", async (original) => ({
  ...await original<typeof import("@/lib/featureFlags")>(),
  useFeatureFlags: () => () => true,
}));

const EMPTY_AUDIT = "No activity yet.";
const maya = { id: "m", user_id: "u", display_name: "Maya", is_self: true } as Member;
const connection = {
  id: "c1", created_at: "2026-09-01T10:00:00Z", direction: "incoming", other_family_id: "f2",
  other_family_name: "Smith family", relationship_label: null, status: "accepted",
} as Connection;

function mount(node: ReactNode, entry = "/") {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[entry]}>{node}</MemoryRouter>
    </QueryClientProvider>,
  );
  return qc;
}
const tryAgain = () => fireEvent.click(screen.getAllByRole("button", { name: /Try again/ })[0]);

beforeEach(() => {
  // Any read a case doesn't name stays unanswered: never the network.
  vi.stubGlobal("fetch", () => new Promise(() => {}));
  vi.spyOn(api, "listMembers").mockResolvedValue([maya]);
  vi.spyOn(api, "listConnections").mockResolvedValue([connection]);
  vi.spyOn(api, "listLinks").mockResolvedValue([]);
  vi.spyOn(api, "listCandidateMembers").mockResolvedValue([]);
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

describe("activity log", () => {
  it("says it couldn't load, then shows the log", async () => {
    vi.spyOn(api, "auditLog").mockRejectedValueOnce(new NetworkError()).mockResolvedValue(historyPageOf([]));
    mount(<AuditPage />);
    expect((await screen.findByRole("alert")).textContent).toMatch(/Couldn't load the activity log/);
    expect(screen.queryByText(EMPTY_AUDIT)).toBeNull();
    tryAgain();
    expect(await screen.findByText(EMPTY_AUDIT)).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("keeps loaded entries through a failed refresh", async () => {
    vi.spyOn(api, "auditLog").mockResolvedValueOnce(historyPageOf([
      { id: "a1", action: "record_update", actor_type: "user", actor_label: "Alex", resource: null, reason: "Fictional reason", created_at: "2026-10-18T12:00:00Z" },
    ])).mockRejectedValue(new NetworkError());
    const qc = mount(<AuditPage />);
    await screen.findByText(/Fictional reason/);
    await act(() => qc.refetchQueries({ queryKey: ["audit"] }));
    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(screen.getByText(/Fictional reason/)).toBeTruthy();
  });
});

describe("people directory", () => {
  it("never says there are no people over a failed read", async () => {
    vi.mocked(api.listMembers).mockRejectedValue(new NetworkError());
    mount(<PeoplePage />);
    expect((await screen.findAllByText(/Couldn't load your people/)).length).toBeGreaterThan(0);
    expect(screen.queryByText("No people yet")).toBeNull();
  });
});

describe("connection review", () => {
  const review = () => mount(<Routes><Route path="/connections/:connectionId" element={<ConnectionReviewPage />} /></Routes>, "/connections/c1");

  it("a failed read is not 'not found'", async () => {
    vi.mocked(api.listConnections).mockRejectedValueOnce(new NetworkError()).mockResolvedValue([]);
    review();
    expect((await screen.findByRole("alert")).textContent).toMatch(/Couldn't load this connection/);
    expect(screen.queryByText(/not found/i)).toBeNull();
    // A read that landed without it is.
    tryAgain();
    expect(await screen.findByText(/not found/i)).toBeTruthy();
  });

  it("without your people, says so and offers no picker until they load", async () => {
    vi.mocked(api.listMembers).mockRejectedValueOnce(new NetworkError()).mockResolvedValue([maya]);
    review();
    expect(await screen.findByText(/Couldn't load your people/)).toBeTruthy();
    expect(screen.queryByText("Link a new person")).toBeNull();
    tryAgain();
    expect(await screen.findByText("Link a new person")).toBeTruthy();
    await waitFor(() => expect(screen.queryByText(/Couldn't load your people/)).toBeNull());
  });
});

it("the connections page says your people couldn't load", async () => {
  vi.spyOn(api, "listBreakGlassRequests").mockResolvedValue([]);
  vi.mocked(api.listMembers).mockRejectedValue(new NetworkError());
  mount(<ConnectionsPage />);
  expect(await screen.findByText(/Couldn't load your people/)).toBeTruthy();
  expect(screen.getAllByText(/Smith family/).length).toBeGreaterThan(0);
});
