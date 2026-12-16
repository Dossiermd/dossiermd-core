import "@testing-library/jest-dom/vitest";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { App } from "@/App";
import { AdminShell } from "@/components/AdminShell";
import { ApiError } from "@/lib/api";
import { SecurityPage } from "./SecurityPage";

const mocks = vi.hoisted(() => ({
  alerts: vi.fn(),
  health: vi.fn(),
  auth: vi.fn(),
  count: vi.fn(),
}));
vi.mock("@/lib/secopsApi", () => ({
  secopsApi: { alerts: mocks.alerts, health: mocks.health },
}));
vi.mock("@/providers/AuthProvider", () => ({
  useAuth: mocks.auth,
  useRoleAtLeast: (min: string) => {
    const rank: Record<string, number> = { support: 0, admin: 1, super_admin: 2 };
    return rank[mocks.auth().admin.role] >= rank[min];
  },
}));
vi.mock("./security/OverviewTab", () => ({ OverviewTab: () => "Overview body" }));
vi.mock("./security/AlertsTab", () => ({ AlertsTab: () => "Alerts body" }));
vi.mock("./security/ActivityTab", () => ({ ActivityTab: () => "Activity body" }));
vi.mock("./security/DetectionTab", () => ({ DetectionTab: () => "Detection body" }));
vi.mock("./security/ResponseTab", () => ({ ResponseTab: () => "Response body" }));
// A stand-in registry, so these tests read the same in both editions: two hosted tabs, one counted.
vi.mock("#extension/admin", () => ({
  eeAdmin: {
    nav: [],
    routes: [],
    securityTabs: [
      { key: "extra", label: "Extra", Panel: () => "Extra body", useCount: mocks.count },
      { key: "agent", label: "Agent access", Panel: () => "Agent body" },
    ],
  },
}));
vi.mock("@/pages/DashboardPage", () => ({ DashboardPage: () => "Dashboard body" }));

function Where() {
  return <div data-testid="where">{useLocation().pathname}</div>;
}

function page(path: string) {
  render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/security/*" element={<SecurityPage />} />
      </Routes>
      <Where />
    </MemoryRouter>,
  );
}

function app(path: string) {
  render(
    <MemoryRouter initialEntries={[path]}>
      <App />
      <Where />
    </MemoryRouter>,
  );
}

function as(role: string) {
  mocks.auth.mockReturnValue({
    admin: { role, display_name: "Sam" },
    loading: false,
    sessionUnverified: false,
    sessionMessage: null,
    identity: "operator-1",
    refreshMe: vi.fn(),
    logout: vi.fn(),
  });
}

const OPEN = { items: [{ id: "a1" }], next_offset: null };
const NONE = { items: [], next_offset: null };
const where = () => screen.getByTestId("where");

beforeEach(() => {
  as("admin");
  mocks.alerts.mockResolvedValue(NONE);
  mocks.count.mockReturnValue({ count: undefined, reload: vi.fn() });
  mocks.health.mockResolvedValue({
    enabled: true,
    tick_at: "2026-11-06T10:00:00Z",
    tick_age_seconds: 30,
    tick_stale: true,
    blind_sensors: [],
    open_critical: 0,
    open_high: 0,
    generated_at: "2026-11-06T10:00:30Z",
  });
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

it("/security goes to alerts when any are open", async () => {
  mocks.alerts.mockResolvedValue(OPEN);
  page("/security");
  expect(await screen.findByText("Alerts body")).toBeInTheDocument();
  expect(where()).toHaveTextContent("/security/alerts");
  expect(mocks.alerts).toHaveBeenCalledWith({ state: "open", limit: 1 });
});

it("/security goes to overview when none are open", async () => {
  page("/security");
  expect(await screen.findByText("Overview body")).toBeInTheDocument();
  expect(where()).toHaveTextContent("/security/overview");
});

it("/security goes to alerts when it can't tell, because a failed read is no all-clear", async () => {
  mocks.alerts.mockRejectedValue(new ApiError(503, "Request failed (503)", true));
  page("/security");
  expect(await screen.findByText("Alerts body")).toBeInTheDocument();
  expect(where()).toHaveTextContent("/security/alerts");
});

it("each of the seven tabs lives in the URL", async () => {
  for (const [path, body] of [
    ["overview", "Overview body"],
    ["alerts", "Alerts body"],
    ["activity", "Activity body"],
    ["detection", "Detection body"],
    ["response", "Response body"],
    ["extra", "Extra body"],
    ["agent", "Agent body"],
  ]) {
    page(`/security/${path}`);
    expect(await screen.findByRole("tabpanel")).toHaveTextContent(body);
    expect(screen.getAllByRole("tab").map((tab) => tab.textContent)).toEqual([
      "Overview",
      "Alerts",
      "Activity",
      "Detection",
      "Response",
      "Extra",
      "Agent access",
    ]);
    cleanup();
  }
  expect(mocks.alerts).not.toHaveBeenCalled();
});

it("clicking a tab changes the URL", async () => {
  page("/security/overview");
  await userEvent.click(screen.getByRole("tab", { name: "Detection" }));
  expect(where()).toHaveTextContent("/security/detection");
  expect(screen.getByRole("tab", { name: "Detection" })).toHaveAttribute("aria-selected", "true");
  expect(screen.getByRole("tabpanel")).toHaveTextContent("Detection body");
});

it("arrow keys move between tabs and keep focus on the tab", async () => {
  page("/security/overview");
  screen.getByRole("tab", { name: "Overview" }).focus();
  await userEvent.keyboard("{ArrowRight}");
  expect(where()).toHaveTextContent("/security/alerts");
  expect(screen.getByRole("tab", { name: "Alerts" })).toHaveFocus();
});

it("the panel is named by its tab, and every tab controls it", () => {
  page("/security/response");
  const panel = screen.getByRole("tabpanel", { name: "Response" });
  expect(panel.id).not.toBe("");
  for (const tab of screen.getAllByRole("tab")) expect(tab).toHaveAttribute("aria-controls", panel.id);
});

it("a bad tab redirects", async () => {
  page("/security/nonsense");
  expect(await screen.findByText("Overview body")).toBeInTheDocument();
  expect(where()).toHaveTextContent("/security/overview");
});

it("a path below a tab redirects", async () => {
  page("/security/alerts/extra");
  expect(await screen.findByText("Overview body")).toBeInTheDocument();
  expect(where()).toHaveTextContent("/security/overview");
});

it("App lets an admin into /security", async () => {
  app("/security/detection");
  expect(await screen.findByText("Detection body")).toBeInTheDocument();
});

it("App redirects support from /security", async () => {
  as("support");
  app("/security/alerts");
  expect(await screen.findByText("Dashboard body")).toBeInTheDocument();
  expect(where()).toHaveTextContent(/^\/$/);
  expect(screen.queryByText("Alerts body")).not.toBeInTheDocument();
});

function shell(path = "/") {
  render(
    <MemoryRouter initialEntries={[path]}>
      <AdminShell>page body</AdminShell>
    </MemoryRouter>,
  );
}

it("the Security nav entry sits after Dashboard with ShieldAlert", () => {
  shell();
  const aside = screen.getAllByRole("navigation")[0];
  const links = within(aside).getAllByRole("link");
  expect(links[0]).toHaveTextContent("Dashboard");
  expect(links[1]).toHaveTextContent("Security");
  expect(links[1]).toHaveAttribute("href", "/security");
  expect(links[1].querySelector("svg")).toHaveClass("lucide-shield-alert");
});

it("the shell links the console's third-party licences", () => {
  shell();
  expect(screen.getByRole("link", { name: "Third-party licences" })).toHaveAttribute(
    "href",
    "/THIRD-PARTY-LICENSES.txt",
  );
});

it("the Security nav entry is hidden from support", () => {
  as("support");
  shell();
  expect(screen.queryByRole("link", { name: "Security" })).not.toBeInTheDocument();
});

it("the nav entry stays active on a tab", () => {
  shell("/security/alerts");
  const link = within(screen.getAllByRole("navigation")[0]).getByRole("link", { name: "Security" });
  expect(link).toHaveClass("text-primary");
});

it.each(["support", "admin", "super_admin"])("the banner renders for %s, between header and main", async (role) => {
  as(role);
  shell();
  const banner = await screen.findByRole("alert");
  expect(banner).toHaveTextContent("Security monitoring has stopped");
  expect(within(banner).queryByRole("link")).not.toBeInTheDocument();
  const header = screen.getByRole("banner");
  const main = screen.getByRole("main");
  expect(header.compareDocumentPosition(banner) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(banner.compareDocumentPosition(main) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(main).not.toContainElement(banner);
});

it("the banner mounts once, on every page", async () => {
  as("support");
  app("/");
  await screen.findByText("Dashboard body");
  await screen.findByRole("alert");
  await waitFor(() => expect(mocks.health).toHaveBeenCalledOnce());
  expect(screen.getAllByRole("alert")).toHaveLength(1);
});

it("a registered tab shows its count", async () => {
  mocks.count.mockReturnValue({ count: 2, reload: vi.fn() });
  page("/security/overview");
  expect(await screen.findByRole("tab", { name: "Extra 2" })).toBeInTheDocument();
  expect(screen.getByRole("tab", { name: "Agent access" })).toBeInTheDocument();
});
