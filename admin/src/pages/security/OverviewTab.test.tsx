import "@testing-library/jest-dom/vitest";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type {
  SecopsAlertOut,
  SecopsOverviewOut,
  SecopsPostureOut,
  SecopsSensorOut,
  SecopsTrendPoint,
} from "@/lib/secopsTypes";
import { OverviewTab } from "./OverviewTab";

const api = vi.hoisted(() => ({ overview: vi.fn(), posture: vi.fn() }));
vi.mock("@/lib/secopsApi", () => ({ secopsApi: api }));

const ALERT: SecopsAlertOut = {
  id: "11111111-1111-1111-1111-111111111111",
  rule_id: "ato.takeover_chain",
  title: "Account takeover chain",
  category: "ato",
  severity: "critical",
  mode: "live",
  state: "acknowledged",
  entity_type: "account",
  entity_key: "22222222-2222-2222-2222-222222222222",
  entity_label: "acct-2222",
  occurrences: 4,
  first_seen_at: "2026-11-06T09:00:00Z",
  last_seen_at: "2026-11-06T10:03:22Z",
  assignee_admin_id: null,
  disposition: null,
  breach_assessment: null,
  breach_aware_at: null,
  breach_deadline_at: null,
  notify_state: "sent",
  notified_at: null,
  external_ref: null,
  attack_id: "T1078",
};
const SENSOR: SecopsSensorOut = {
  id: "collector",
  label: "Signal collector",
  state: "live",
  since: null,
  cannot_see: "Signals lost if a process dies",
};
const point = (hour: number, account: number): SecopsTrendPoint => ({
  bucket: `2026-11-06T${String(hour).padStart(2, "0")}:00:00Z`,
  account,
  data: 0,
  operator: 0,
  platform: 1,
});
const OVERVIEW: SecopsOverviewOut = {
  generated_at: "2026-11-06T10:05:00Z",
  hours: 24,
  open_by_severity: { critical: 1, high: 2, medium: 3, low: 4 },
  attention: [ALERT],
  trends: [point(8, 5), point(9, 40), point(10, 7)],
  sensors: [SENSOR, { ...SENSOR, id: "http", label: "HTTP sensor" }],
  posture_failures: 1,
  shadow_fires_24h: 3,
};
const POSTURE: SecopsPostureOut = {
  generated_at: "2026-11-06T10:05:00Z",
  checks: [
    { id: "webhook", label: "Alert webhook", status: "ok", detail: "Configured" },
    { id: "recipients", label: "Alert recipients", status: "fail", detail: "No reachable recipient" },
    { id: "feeds", label: "Threat feeds", status: "unknown", detail: "No reading yet" },
    { id: "redis", label: "Redis", status: "ok", detail: "Answering" },
  ],
};

async function show(overview: Partial<SecopsOverviewOut> = {}) {
  api.overview.mockResolvedValue({ ...OVERVIEW, ...overview });
  render(<OverviewTab />);
  await screen.findByRole("heading", { name: "Needs attention" });
}

beforeEach(() => {
  api.posture.mockResolvedValue(POSTURE);
});
afterEach(() => {
  cleanup();
  api.overview.mockReset();
  api.posture.mockReset();
});

it("needs-attention list comes first", async () => {
  await show();
  const headings = screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent);
  expect(headings).toEqual(["Needs attention", "Open by severity", "Trends", "Sensors", "Posture checks"]);
  const row = within(screen.getByRole("table", { name: "Alerts that need attention" }))
    .getByText("Account takeover chain")
    .closest("tr")!;
  expect(row).toHaveTextContent("Critical");
  expect(row).toHaveTextContent("acct-2222");
  expect(row).toHaveTextContent("Acknowledged");
});

it("shows times in UTC with local time second", async () => {
  await show();
  const row = screen.getByText("Account takeover chain").closest("tr")!;
  expect(row).toHaveTextContent("2026-11-06 10:03:22 UTC");
  expect(within(row).getByText("2026-11-06 10:03:22 UTC").querySelector("span")).not.toBeNull();
});

it("says so when the list is cut short", async () => {
  await show({ open_by_severity: { critical: 20, high: 5, medium: 0, low: 0 }, attention: [ALERT] });
  expect(screen.getByText("Showing the first 1 of 25.")).toBeInTheDocument();
});

// Shadow alerts are open on the Alerts tab but never counted here, so the
// empty state names live alerts.
it("an empty list states what it knows, never an all-clear", async () => {
  await show({ attention: [], open_by_severity: { critical: 0, high: 0, medium: 0, low: 0 } });
  expect(screen.getByText("No live alerts open.")).toBeInTheDocument();
  expect(document.body).not.toHaveTextContent(/all clear|all good|no threats/i);
});

it("severities counted", async () => {
  await show();
  const section = screen.getByRole("region", { name: "Open by severity" });
  for (const [label, count] of [["Critical", "1"], ["High", "2"], ["Medium", "3"], ["Low", "4"]]) {
    expect(within(section).getByText(label).parentElement).toHaveTextContent(`${label}${count}`);
  }
});

it("reports shadow fires as a lower bound", async () => {
  await show();
  expect(screen.getByRole("region", { name: "Open by severity" })).toHaveTextContent(
    "Shadow fires in the last 24 hours: at least 3",
  );
});

it("charts have both axes titled and a text alternative", async () => {
  await show();
  const charts = screen.getAllByRole("img");
  expect(charts).toHaveLength(4);
  expect(charts[0]).toHaveAccessibleName("Account signals per hour over the last 24 hours: 52 in total, peak 40.");
  expect(charts[3]).toHaveAccessibleName("Platform signals per hour over the last 24 hours: 3 in total, peak 1.");
  for (const chart of charts) {
    expect(within(chart).getByText("Hour (UTC)")).toBeInTheDocument();
    expect(within(chart).getByText("Signals")).toBeInTheDocument();
  }
  expect(within(charts[0]).getByText("08:00")).toBeInTheDocument();
  expect(within(charts[0]).getByText("10:00")).toBeInTheDocument();
});

it("sensor banner counts live sensors and lists the rest", async () => {
  await show({
    sensors: [
      SENSOR,
      {
        ...SENSOR,
        id: "db_copy",
        label: "Database COPY",
        state: "blind",
        since: "2026-11-06T09:30:00Z",
        cannot_see: "Copies shorter than the sample",
      },
    ],
  });
  const section = screen.getByRole("region", { name: "Sensors" });
  expect(section).toHaveTextContent("1 of 2 sensors live.");
  const row = within(section).getByText("Database COPY").closest("li")!;
  expect(row).toHaveTextContent("Blind");
  expect(row).toHaveTextContent("2026-11-06 09:30:00 UTC");
  expect(row).toHaveTextContent("Copies shorter than the sample");
  expect(section).not.toHaveTextContent("Signal collector");
});

it("sensor banner says monitoring is off, because zeros are not quiet", async () => {
  await show({
    attention: [],
    sensors: [{ ...SENSOR, state: "off" }, { ...SENSOR, id: "http", state: "off" }],
  });
  expect(screen.getByRole("region", { name: "Sensors" })).toHaveTextContent("Security monitoring is off here.");
  expect(screen.getByText("No live alerts open, because monitoring is off.")).toBeInTheDocument();
});

it("no sensor readings is never read as every sensor being fine", async () => {
  await show({ sensors: [] });
  expect(screen.getByRole("region", { name: "Sensors" })).toHaveTextContent("No sensor readings.");
});

it("posture checks listed", async () => {
  await show();
  const table = await screen.findByRole("table", { name: "Posture checks" });
  const row = within(table).getByText("Alert recipients").closest("tr")!;
  expect(row).toHaveTextContent("Failing");
  expect(row).toHaveTextContent("No reachable recipient");
  expect(within(table).getByText("Threat feeds").closest("tr")).toHaveTextContent("Unknown");
  expect(screen.getByRole("region", { name: "Posture checks" })).toHaveTextContent("1 failing");
});

it("explains that the Redis check can only ever be seen ok", async () => {
  await show();
  await screen.findByRole("table", { name: "Posture checks" });
  expect(screen.getByRole("region", { name: "Posture checks" })).toHaveTextContent(
    "The Redis check can only read OK here",
  );
});

it("a posture failure keeps the rest of the page and retries alone", async () => {
  api.posture.mockRejectedValueOnce(new Error("Request failed (500)"));
  await show();
  const section = screen.getByRole("region", { name: "Posture checks" });
  expect(await within(section).findByRole("alert")).toHaveTextContent("Couldn't load the posture checks.");
  expect(screen.getByText("Account takeover chain")).toBeInTheDocument();
  await userEvent.click(within(section).getByRole("button", { name: "Retry" }));
  expect(await screen.findByRole("table", { name: "Posture checks" })).toBeInTheDocument();
  expect(api.overview).toHaveBeenCalledTimes(1);
});

it("load failure shown with Retry", async () => {
  api.overview.mockRejectedValueOnce(new Error("Request failed (503)"));
  render(<OverviewTab />);
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent("Couldn't load the overview.");
  expect(alert).toHaveTextContent("Redis");
  // A slow-query 503 (secops_read_timeout) reaches here as the same string, so the note names both.
  expect(alert).toHaveTextContent("try a shorter window");
  expect(alert).toHaveTextContent("python -m app.cli secops");
  expect(screen.queryByRole("heading", { name: "Needs attention" })).not.toBeInTheDocument();
  api.overview.mockResolvedValueOnce(OVERVIEW);
  await userEvent.click(screen.getByRole("button", { name: "Retry" }));
  expect(await screen.findByRole("heading", { name: "Needs attention" })).toBeInTheDocument();
  await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
});

it("maps a refusal code to copy and drops the Error prefix on a network failure", async () => {
  api.overview.mockRejectedValueOnce(new Error("secops_disabled"));
  const { unmount } = render(<OverviewTab />);
  expect(await screen.findByRole("alert")).toHaveTextContent("Security monitoring is switched off here");
  unmount();
  api.overview.mockRejectedValueOnce(new Error("Can't reach DossierMD."));
  render(<OverviewTab />);
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent("Can't reach DossierMD.");
  expect(alert).not.toHaveTextContent("Error:");
});
