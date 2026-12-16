import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { CapabilityOpenError, type OpenPost } from "@/bootstrap/capability";
import { CapabilityStatus } from "@/components/CapabilityStatus";
import { dropCapability, landOn } from "@/test/capability";
import { LINK_CHECKS_UNAVAILABLE, parseAuthRetry } from "./authMessages";
import { useCapability } from "./useCapability";

function Landing() {
  const cap = useCapability("report");
  return cap.status === "ready" ? <p>Report ready</p> : <CapabilityStatus cap={cap} unavailable={<p>Link gone</p>} />;
}

afterEach(() => { cleanup(); dropCapability(); vi.useRealTimers(); localStorage.clear(); sessionStorage.clear(); });

const ok = () => ({ handle: "handle-sentinel", expires_at: new Date(Date.now() + 600_000).toISOString() });

it.each([
  [429, undefined, "Too many attempts. Try again in 5 seconds."],
  [503, { code: "security_store_unavailable" }, LINK_CHECKS_UNAVAILABLE],
  [503, { code: "resource_busy" }, "Too many attempts. Try again in 5 seconds."],
] as const)("a %i open waits for its deadline, never retries by itself, then opens once on click", async (status, detail, copy) => {
  // Deterministic: the retry deadline is a timer, so it is advanced, never waited for in real time.
  vi.useFakeTimers({ toFake: ["Date", "setTimeout", "clearTimeout"] });
  vi.setSystemTime(new Date("2026-10-16T12:00:00Z"));
  const retry = status === 503 && detail?.code === "security_store_unavailable"
    ? { ...parseAuthRetry("5", null, Date.now() / 1000), securityStoreUnavailable: true }
    : parseAuthRetry("5", null, Date.now() / 1000);
  const post = vi.fn<OpenPost>()
    .mockRejectedValueOnce(new CapabilityOpenError(status, detail, retry, 0))
    .mockImplementation(async () => ok());
  landOn("/report#token=report-sentinel", post);
  render(<Landing />);
  await act(async () => { await vi.advanceTimersByTimeAsync(0); });
  expect(screen.getByText(copy)).toBeTruthy();
  const button = screen.getByRole("button", { name: "Try again" });
  expect(button).toHaveProperty("disabled", true);
  fireEvent.click(button);
  expect(post).toHaveBeenCalledOnce();
  await act(async () => { await vi.advanceTimersByTimeAsync(5_000); });
  const enabled = screen.getByRole("button", { name: "Retry" });
  expect(post).toHaveBeenCalledOnce(); // expiry only enables Retry
  expect(enabled).toHaveProperty("disabled", false);
  await act(async () => { fireEvent.click(enabled); await vi.advanceTimersByTimeAsync(0); });
  expect(screen.getByText("Report ready")).toBeTruthy();
  expect(post).toHaveBeenCalledTimes(2);
  expect(JSON.stringify({ ...localStorage, ...sessionStorage, state: history.state })).not.toMatch(/sentinel/);
}, 20_000);

it("a lost open response offers an immediate explicit Retry and keeps no authority in storage", async () => {
  const post = vi.fn<OpenPost>().mockRejectedValueOnce(new TypeError("lost")).mockImplementation(async () => ok());
  landOn("/report#token=report-sentinel", post);
  render(<Landing />);
  const button = await screen.findByRole("button", { name: "Try again" });
  expect(screen.getByText("Can't reach DossierMD. You may be offline.")).toBeTruthy();
  expect(post).toHaveBeenCalledOnce();
  await act(async () => { fireEvent.click(button); });
  expect(await screen.findByText("Report ready")).toBeTruthy();
  expect(post).toHaveBeenCalledTimes(2);
  expect(JSON.stringify({ ...localStorage, ...sessionStorage })).not.toMatch(/sentinel/);
});

it("a remount after a failure does not reopen; a reload (no owner) shows the lost-memory copy", async () => {
  const post = vi.fn<OpenPost>().mockRejectedValue(new TypeError("lost"));
  landOn("/report#token=report-sentinel", post);
  const first = render(<Landing />);
  await screen.findByRole("button", { name: "Try again" });
  first.unmount();
  render(<Landing />);
  await screen.findByRole("button", { name: "Try again" });
  expect(post).toHaveBeenCalledOnce();
  cleanup();
  dropCapability();
  render(<Landing />);
  expect(screen.getByText("Reopen the original email link, or enter the email code in DossierMD.")).toBeTruthy();
});

it("a terminal refusal shows the page's unavailable copy", async () => {
  landOn("/report#token=report-sentinel", async () => {
    throw new CapabilityOpenError(404, { code: "capability_unavailable" }, undefined, 0);
  });
  render(<Landing />);
  expect(await screen.findByText("Link gone")).toBeTruthy();
});
