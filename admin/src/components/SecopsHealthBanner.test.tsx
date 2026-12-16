import "@testing-library/jest-dom/vitest";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { SENSOR_NAME } from "@/lib/secopsLabels";
import type { SecopsHealthOut } from "@/lib/secopsTypes";
import { SecopsHealthBanner } from "./SecopsHealthBanner";

const health = vi.hoisted(() => vi.fn());
vi.mock("@/lib/secopsApi", () => ({ secopsApi: { health } }));

const HEALTHY: SecopsHealthOut = {
  enabled: true,
  tick_at: "2026-11-06T10:00:00Z",
  tick_age_seconds: 30,
  tick_stale: false,
  blind_sensors: [],
  open_critical: 0,
  open_high: 0,
  generated_at: "2026-11-06T10:00:30Z",
};
const UNKNOWN = "Security status unknown";

const settle = () => act(() => vi.advanceTimersByTimeAsync(0));
const poll = () => act(() => vi.advanceTimersByTimeAsync(60_000));
const minutes = (count: number) => act(() => vi.advanceTimersByTimeAsync(count * 60_000));
async function show(answer: Partial<SecopsHealthOut> = {}) {
  health.mockResolvedValue({ ...HEALTHY, ...answer });
  const view = render(<SecopsHealthBanner />);
  await settle();
  return view;
}

beforeEach(() => {
  vi.useFakeTimers();
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  health.mockReset();
});

it("test_hidden_when_disabled", async () => {
  // An instance switched off can keep open alerts and stale readings: the gate has to hide them.
  const { container } = await show({
    enabled: false,
    open_critical: 2,
    open_high: 1,
    tick_stale: true,
    blind_sensors: ["collector"],
  });
  expect(container).toBeEmptyDOMElement();
});

it("test_hidden_when_healthy", async () => {
  const { container } = await show();
  expect(container).toBeEmptyDOMElement();
});

it("test_stale_tick_is_an_alert", async () => {
  await show({ tick_stale: true, tick_age_seconds: 900 });
  const alert = screen.getByRole("alert");
  expect(alert).toHaveTextContent("Security monitoring has stopped");
  expect(alert).toHaveTextContent("Last tick 2026-11-06 10:00:00 UTC");
});

it("says no tick has run rather than inventing a time", async () => {
  await show({ tick_stale: true, tick_at: null, tick_age_seconds: null });
  expect(screen.getByRole("alert")).toHaveTextContent("No tick has run yet");
});

it("test_blind_sensors_named", async () => {
  await show({ blind_sensors: ["client_identity", "db_copy"] });
  const alert = screen.getByRole("alert");
  expect(alert).toHaveTextContent("Client network");
  expect(alert).toHaveTextContent("Database COPY");
});

it("shows a sensor id the console has no name for, never a blank", async () => {
  await show({ blind_sensors: ["new_sensor"] });
  expect(screen.getByRole("alert")).toHaveTextContent("new_sensor");
});

it("does not call a fresh install's unready sensors a stopped tick", async () => {
  await show({ blind_sensors: Object.keys(SENSOR_NAME) });
  expect(screen.getByRole("alert")).not.toHaveTextContent("stopped");
});

it("does not repeat every sensor when the stopped tick already explains them", async () => {
  await show({ tick_stale: true, blind_sensors: ["collector", "http"] });
  expect(screen.getByRole("alert")).not.toHaveTextContent("Signal collector");
});

it("test_open_critical_count", async () => {
  await show({ open_critical: 2 });
  expect(screen.getByRole("alert")).toHaveTextContent("2 critical alerts open");
});

it("counts high alerts beside critical ones", async () => {
  await show({ open_critical: 1, open_high: 3 });
  expect(screen.getByRole("alert")).toHaveTextContent("1 critical alert and 3 high alerts open");
});

it("raises the banner for high alerts alone", async () => {
  await show({ open_high: 1 });
  expect(screen.getByRole("alert")).toHaveTextContent("1 high alert open");
});

it("test_health_fetch_failure_says_unknown_never_green", async () => {
  health.mockRejectedValue(new Error("Request failed (503)"));
  render(<SecopsHealthBanner />);
  await settle();
  expect(screen.getByRole("alert")).toHaveTextContent(UNKNOWN);
});

it("renders nothing while the first answer is pending, which is not a failure", async () => {
  health.mockReturnValue(new Promise(() => undefined));
  const { container } = render(<SecopsHealthBanner />);
  await settle();
  expect(container).toBeEmptyDOMElement();
});

it("a failed poll overrides the last healthy answer", async () => {
  await show();
  health.mockRejectedValue(new Error("offline"));
  await poll();
  expect(screen.getByRole("alert")).toHaveTextContent(UNKNOWN);
});

// useLoad clears `error` when a reload starts: without holding the verdict the warning would
// vanish for the whole of a slow retry, and a hidden banner reads as healthy.
it("stays unknown while the next poll is in flight, and clears on an answer", async () => {
  health.mockRejectedValue(new Error("offline"));
  render(<SecopsHealthBanner />);
  await settle();
  let answer: (value: SecopsHealthOut) => void = () => undefined;
  health.mockReturnValue(new Promise((resolve) => (answer = resolve)));
  await poll();
  expect(screen.getByRole("alert")).toHaveTextContent(UNKNOWN);
  await act(async () => answer(HEALTHY));
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

it("test_never_reads_the_browser_clock_for_staleness", async () => {
  vi.setSystemTime(new Date("2099-01-01T00:00:00Z"));
  const { unmount } = await show();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  unmount();
  vi.setSystemTime(new Date(HEALTHY.tick_at!));
  await show({ tick_stale: true });
  expect(screen.getByRole("alert")).toHaveTextContent("Security monitoring has stopped");
});

it("test_polls_every_60_seconds", async () => {
  const { unmount } = await show();
  expect(health).toHaveBeenCalledTimes(1);
  await act(() => vi.advanceTimersByTimeAsync(59_000));
  expect(health).toHaveBeenCalledTimes(1);
  await act(() => vi.advanceTimersByTimeAsync(1_000));
  expect(health).toHaveBeenCalledTimes(2);
  await poll();
  expect(health).toHaveBeenCalledTimes(3);
  unmount();
  await vi.advanceTimersByTimeAsync(180_000);
  expect(health).toHaveBeenCalledTimes(3);
});

// A poll that meets an expired access token refreshes the session, and a refresh renews the
// operator's idle deadline, so an unattended console must stop asking.
it("test_unattended_console_stops_polling_so_the_idle_limit_still_ends_the_session", async () => {
  await show();
  await minutes(5);
  const polled = health.mock.calls.length;
  await minutes(26);
  expect(health).toHaveBeenCalledTimes(polled);
  expect(polled).toBeLessThanOrEqual(5);
});

it("test_hidden_tab_does_not_poll", async () => {
  const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
  await show();
  await minutes(3);
  expect(health).toHaveBeenCalledTimes(1);
  hidden.mockRestore();
  await poll();
  expect(health).toHaveBeenCalledTimes(2);
});

it.each([
  ["a key", () => fireEvent.keyDown(document.body, { key: "j" })],
  ["a click", () => fireEvent.pointerDown(document.body)],
  ["the pointer", () => fireEvent.pointerMove(document.body)],
  ["the wheel", () => fireEvent.wheel(document.body)],
])("%s keeps the poll going", async (_name, use) => {
  await show();
  for (let minute = 0; minute < 10; minute += 1) {
    await poll();
    use();
  }
  expect(health).toHaveBeenCalledTimes(11);
});

it("counts input a dialog stops from bubbling", async () => {
  const dialog = document.body.appendChild(document.createElement("div"));
  dialog.addEventListener("keydown", (event) => event.stopPropagation());
  await show();
  for (let minute = 0; minute < 10; minute += 1) {
    await poll();
    fireEvent.keyDown(dialog, { key: "j" });
  }
  dialog.remove();
  expect(health).toHaveBeenCalledTimes(11);
});

it("test_a_skipped_poll_never_reads_as_healthy", async () => {
  await show();
  await minutes(6);
  const alert = screen.getByRole("alert");
  expect(alert).toHaveTextContent("Security status not checked since 2026-11-06 10:00:30 UTC");
});

it("keeps what it last knew beside the line saying it has stopped checking", async () => {
  await show({ open_critical: 2 });
  await minutes(6);
  const alert = screen.getByRole("alert");
  expect(alert).toHaveTextContent("2 critical alerts open");
  expect(alert).toHaveTextContent("not checked since");
});

it("keeps saying unknown, not behind, when the last poll failed", async () => {
  await show();
  health.mockRejectedValue(new Error("offline"));
  await minutes(6);
  expect(screen.getByRole("alert")).toHaveTextContent(UNKNOWN);
  expect(screen.getByRole("alert")).not.toHaveTextContent("not checked since");
});

it("checks at once when the operator comes back", async () => {
  await show();
  await minutes(6);
  const polled = health.mock.calls.length;
  fireEvent.pointerMove(document.body);
  fireEvent.pointerMove(document.body);
  await settle();
  expect(health).toHaveBeenCalledTimes(polled + 1);
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  await poll();
  expect(health).toHaveBeenCalledTimes(polled + 2);
});

it("test_stops_polling_once_a_live_answer_says_monitoring_is_off", async () => {
  await show({ enabled: false });
  await minutes(10);
  fireEvent.keyDown(document.body, { key: "j" });
  await minutes(10);
  expect(health).toHaveBeenCalledTimes(1);
});

it("stops when monitoring turns out to be off after a failed first answer", async () => {
  health.mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ ...HEALTHY, enabled: false });
  const { container } = render(<SecopsHealthBanner />);
  await settle();
  await poll();
  expect(container).toBeEmptyDOMElement();
  await minutes(3);
  expect(health).toHaveBeenCalledTimes(2);
});

it("does not leave input listeners behind", async () => {
  const removed = vi.spyOn(window, "removeEventListener");
  const { unmount } = await show();
  unmount();
  expect(removed.mock.calls.map(([name]) => name)).toEqual(
    expect.arrayContaining(["pointerdown", "pointermove", "keydown", "wheel"]),
  );
  removed.mockRestore();
});

// The banner tints with the severity colour at 15%, so the foreground has to be darker than it.
it("uses text that passes AA on its tint in both themes", async () => {
  const { unmount } = await show({ open_high: 1 });
  expect(screen.getByRole("alert")).toHaveClass("text-amber-800", "dark:text-amber-300");
  unmount();
  await show({ open_critical: 1 });
  expect(screen.getByRole("alert")).toHaveClass("text-red-800", "dark:text-red-300");
});

it("names every sensor the server reports", () => {
  const source = readFileSync(resolve(__dirname, "../../../app/services/secops/sensors.py"), "utf8");
  const specs = Object.fromEntries(
    [...source.matchAll(/SensorSpec\(\s*"(\w+)",\s*"([^"]+)"/g)].map((match) => [match[1], match[2]]),
  );
  expect(Object.keys(specs)).toHaveLength(18);
  expect(SENSOR_NAME).toEqual(specs);
});
