import "@testing-library/jest-dom/vitest";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { SecopsActivityOut, SecopsEventOut } from "@/lib/secopsTypes";
import { ActivityTab } from "./ActivityTab";

const api = vi.hoisted(() => ({ activity: vi.fn(), events: vi.fn(), health: vi.fn() }));
vi.mock("@/lib/secopsApi", () => ({ secopsApi: api }));

const ACTIVITY: SecopsActivityOut = {
  generated_at: "2026-11-06T10:05:00Z",
  hours: 24,
  logins_ok: 101,
  logins_failed: 102,
  new_device_logins: 103,
  passkey_failed: 104,
  twofa_failed: 105,
  resets_requested: 106,
  resets_completed: 107,
  network_changes: 108,
  foreign_family_refusals: 109,
  link_probes: 110,
  bulk_downloads: 111,
  pat_invalid: 112,
  pat_denied: 113,
  pat_limited: 114,
  token_invalid: 115,
  webhook_forged: 116,
  tor_exit_seen: 117,
  rate_limited_by_route: { public_link: 5, auth: 9 },
  probes_by_class: { traversal: 7, retired_class: 2 },
};
const EVENT: SecopsEventOut = {
  bucket: "2026-11-06T10:03:00Z",
  kind: "admin_login.failed",
  category: "operator",
  route_class: "auth",
  threat_tag: "feodo",
  attrs: { stage: "password" },
  count: 6,
  first_seen_at: "2026-11-06T10:03:04Z",
  last_seen_at: "2026-11-06T10:03:50Z",
};
const page = (items: SecopsEventOut[] = [EVENT], next_offset: number | null = null) => ({ items, next_offset });
const health = (enabled: boolean) => ({
  enabled,
  tick_at: null,
  tick_age_seconds: null,
  tick_stale: false,
  blind_sensors: [],
  open_critical: 0,
  open_high: 0,
  generated_at: ACTIVITY.generated_at,
});

async function show() {
  render(<ActivityTab />);
  await screen.findByRole("heading", { name: "Account signals" });
  return screen.findByRole("table", { name: "Security events" });
}
const select = (name: string, value: string) =>
  userEvent.selectOptions(screen.getByRole("combobox", { name }), value);
const unavailable = (name: string) =>
  waitFor(() => expect(screen.getByRole("button", { name })).toHaveAttribute("aria-disabled", "true"));

beforeEach(() => {
  api.activity.mockResolvedValue(ACTIVITY);
  api.events.mockResolvedValue(page());
  api.health.mockResolvedValue(health(true));
});
afterEach(() => {
  cleanup();
  for (const mock of Object.values(api)) mock.mockReset();
});

it("shows aggregates by default, grouped by signal", async () => {
  await show();
  const account = screen.getByRole("region", { name: "Account signals" });
  expect(within(account).getByText("Successful sign-ins").parentElement).toHaveTextContent("101");
  expect(within(account).getByText("Failed sign-ins").parentElement).toHaveTextContent("102");
  const data = screen.getByRole("region", { name: "Data signals" });
  expect(within(data).getByText("Refused family access").parentElement).toHaveTextContent("109");
  const platform = screen.getByRole("region", { name: "Platform signals" });
  expect(within(platform).getByText("Tor exit connections").parentElement).toHaveTextContent("117");
  for (const value of Object.values(ACTIVITY)) {
    if (typeof value === "number" && value > 100) expect(screen.getByText(String(value))).toBeInTheDocument();
  }
});

it("gives assistive tech a valid term and value for every count", async () => {
  await show();
  const lists = [...document.querySelectorAll("dl")];
  expect(lists).toHaveLength(3);
  for (const list of lists) {
    for (const child of list.children) {
      expect(child.tagName).toBe("DIV");
      expect([...child.children].map((c) => c.tagName)).toEqual(
        expect.arrayContaining(["DT", "DD"]),
      );
      expect([...child.children].every((c) => ["DT", "DD"].includes(c.tagName))).toBe(true);
    }
  }
});

it("does not present successful sign-ins as returning users", async () => {
  await show();
  const account = screen.getByRole("region", { name: "Account signals" });
  expect(account).toHaveTextContent("Includes a person's first session after signing up.");
  expect(account).not.toHaveTextContent(/returning/i);
});

it("breaks down rate limits and probes, keeping an unknown class visible", async () => {
  await show();
  const routes = within(screen.getByRole("table", { name: "Rate limits tripped by route" })).getAllByRole("row");
  expect(routes[1]).toHaveTextContent("Sign-in9");
  expect(routes[2]).toHaveTextContent("Public links5");
  const probes = screen.getByRole("table", { name: "Probes by class" });
  expect(within(probes).getByText("Path traversal")).toBeInTheDocument();
  expect(within(probes).getByText("retired_class")).toBeInTheDocument();
});

it("the events explorer shows non-personal fields only", async () => {
  const table = await show();
  expect(within(table).getAllByRole("columnheader").map((c) => c.textContent)).toEqual([
    "Time",
    "Kind",
    "Category",
    "Route",
    "Threat tag",
    "Attributes",
    "Count",
    "Last seen",
  ]);
  const row = within(table).getByText("admin_login.failed").closest("tr")!;
  expect(row).toHaveTextContent("2026-11-06 10:03:00 UTC");
  expect(row).toHaveTextContent("stage=password");
  expect(row).toHaveTextContent("feodo");
  expect(row).toHaveTextContent("6");
});

it("renders only the fields it knows, whatever else a row carries", async () => {
  api.events.mockResolvedValue(
    page([{ ...EVENT, user_id: "SENTINEL_USER", network_hash: "SENTINEL_NET" } as SecopsEventOut]),
  );
  await show();
  expect(document.body).not.toHaveTextContent("SENTINEL");
});

it("renders a retired kind as it stands", async () => {
  api.events.mockResolvedValue(page([{ ...EVENT, kind: "retired.kind", route_class: null, threat_tag: null, attrs: {} }]));
  const table = await show();
  expect(within(table).getByText("retired.kind")).toBeInTheDocument();
});

it("keeps rows the visible fields cannot tell apart", async () => {
  const error = vi.spyOn(console, "error").mockImplementation(() => undefined);
  api.events.mockResolvedValue(page([EVENT, { ...EVENT }]));
  const table = await show();
  expect(within(table).getAllByText("admin_login.failed")).toHaveLength(2);
  expect(error).not.toHaveBeenCalled();
  error.mockRestore();
});

it("filters drive the query", async () => {
  await show();
  expect(api.events).toHaveBeenLastCalledWith({ hours: 24, limit: 50, offset: 0 });
  await select("Kind", "login.failed");
  await waitFor(() =>
    expect(api.events).toHaveBeenLastCalledWith({ hours: 24, kind: "login.failed", limit: 50, offset: 0 }),
  );
  await select("Category", "account");
  await select("Route", "public_link");
  await waitFor(() =>
    expect(api.events).toHaveBeenLastCalledWith({
      hours: 24,
      kind: "login.failed",
      category: "account",
      route_class: "public_link",
      limit: 50,
      offset: 0,
    }),
  );
  await select("Kind", "");
  await waitFor(() =>
    expect(api.events).toHaveBeenLastCalledWith({
      hours: 24,
      category: "account",
      route_class: "public_link",
      limit: 50,
      offset: 0,
    }),
  );
  expect(api.activity).toHaveBeenCalledTimes(1);
});

it("the window drives the aggregates and the events together", async () => {
  await show();
  await select("Window", "168");
  await waitFor(() => expect(api.activity).toHaveBeenLastCalledWith(168));
  expect(api.events).toHaveBeenLastCalledWith({ hours: 168, limit: 50, offset: 0 });
});

it("never offers the keepalive kind, which the server leaves out", async () => {
  await show();
  const kinds = within(screen.getByRole("combobox", { name: "Kind" })).getAllByRole("option");
  expect(kinds.map((o) => o.textContent)).toContain("login.failed");
  expect(kinds.map((o) => o.textContent)).not.toContain("sensor.flusher_alive");
});

it("pages by the server's next offset, and a filter returns to the first page", async () => {
  api.events.mockResolvedValue(page([EVENT], 50));
  await show();
  expect(screen.getByRole("button", { name: "Newer" })).toHaveAttribute("aria-disabled", "true");
  api.events.mockResolvedValue(page([EVENT], null));
  await userEvent.click(screen.getByRole("button", { name: "Older" }));
  await waitFor(() => expect(api.events).toHaveBeenLastCalledWith({ hours: 24, limit: 50, offset: 50 }));
  await unavailable("Older");
  expect(screen.getByRole("button", { name: "Newer" })).toHaveAttribute("aria-disabled", "false");
  await select("Category", "data");
  await waitFor(() =>
    expect(api.events).toHaveBeenLastCalledWith({ hours: 24, category: "data", limit: 50, offset: 0 }),
  );
  await unavailable("Newer");
});

it("Newer steps back one page", async () => {
  api.events.mockResolvedValue(page([EVENT], 50));
  await show();
  await userEvent.click(screen.getByRole("button", { name: "Older" }));
  await waitFor(() => expect(api.events).toHaveBeenLastCalledWith({ hours: 24, limit: 50, offset: 50 }));
  await userEvent.click(await screen.findByRole("button", { name: "Newer" }));
  await waitFor(() => expect(api.events).toHaveBeenLastCalledWith({ hours: 24, limit: 50, offset: 0 }));
});

it("keeps the pager and its focus through a page turn, with no old rows on screen", async () => {
  api.events.mockResolvedValue(page([EVENT], 50));
  await show();
  const older = screen.getByRole("button", { name: "Older" });
  let answer: (value: ReturnType<typeof page>) => void = () => undefined;
  api.events.mockReturnValue(new Promise((resolve) => (answer = resolve)));
  await userEvent.click(older);
  await waitFor(() => expect(api.events).toHaveBeenLastCalledWith({ hours: 24, limit: 50, offset: 50 }));
  expect(screen.queryByRole("table", { name: "Security events" })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Older" })).toBe(older);
  expect(older).toHaveFocus();
  answer(page([EVENT], null));
  await screen.findByRole("table", { name: "Security events" });
  expect(screen.getByRole("button", { name: "Older" })).toBe(older);
  expect(older).toHaveFocus();
});

// A browser drops focus from a button the moment it turns `disabled`.
it("never uses disabled on the pager, so reaching either end keeps focus", async () => {
  await show();
  for (const name of ["Newer", "Older"]) {
    expect(screen.getByRole("button", { name })).not.toHaveAttribute("disabled");
    expect(screen.getByRole("button", { name })).toHaveAttribute("aria-disabled", "true");
  }
});

it("ignores a pager click while a page is loading or at either end", async () => {
  api.events.mockResolvedValue(page([EVENT], 50));
  await show();
  await userEvent.click(screen.getByRole("button", { name: "Newer" }));
  expect(api.events).toHaveBeenCalledTimes(1);
  api.events.mockReturnValue(new Promise(() => undefined));
  const older = screen.getByRole("button", { name: "Older" });
  await userEvent.click(older);
  await waitFor(() => expect(api.events).toHaveBeenCalledTimes(2));
  await unavailable("Older");
  await userEvent.click(older);
  expect(api.events).toHaveBeenCalledTimes(2);
  expect(api.events).toHaveBeenLastCalledWith({ hours: 24, limit: 50, offset: 50 });
});

it("does not leave the old filter's rows on screen during a load or after a failure", async () => {
  await show();
  api.events.mockRejectedValueOnce(new Error("Request failed (500)"));
  await select("Category", "data");
  expect(await screen.findByRole("alert")).toHaveTextContent("Couldn't load the events.");
  expect(screen.queryByRole("table", { name: "Security events" })).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Retry" }));
  expect(await screen.findByRole("table", { name: "Security events" })).toBeInTheDocument();
});

it("an aggregate failure offers Retry and leaves the explorer working", async () => {
  api.activity.mockRejectedValueOnce(new Error("Request failed (503)"));
  render(<ActivityTab />);
  expect(await screen.findByRole("alert")).toHaveTextContent("Couldn't load the activity counts.");
  expect(await screen.findByRole("table", { name: "Security events" })).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Retry" }));
  expect(await screen.findByRole("heading", { name: "Account signals" })).toBeInTheDocument();
});

it("says monitoring is off, because zeros are not quiet", async () => {
  api.health.mockResolvedValue(health(false));
  await show();
  expect(await screen.findByRole("status")).toHaveTextContent("Security monitoring is off here");
});

it("a11y names: every filter, table and pager control is named", async () => {
  await show();
  for (const name of ["Window", "Kind", "Category", "Route"]) {
    expect(screen.getByRole("combobox", { name })).toBeInTheDocument();
  }
  for (const name of ["Security events", "Rate limits tripped by route", "Probes by class"]) {
    expect(screen.getByRole("table", { name })).toBeInTheDocument();
  }
});
