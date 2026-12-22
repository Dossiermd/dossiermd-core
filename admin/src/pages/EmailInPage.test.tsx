import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { api, type EmailInHealth } from "@/lib/api";
import { EmailInPage } from "./EmailInPage";

vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: { emailInHealth: vi.fn() },
}));

const HEALTHY: EmailInHealth = {
  configured: true,
  switched_on: true,
  statuses: [{ status: "held", last_24h: 2, last_7d: 1234 }],
  receipts: [
    { via: "imap", configured: true, last_received_at: "2026-12-22T14:03:22Z" },
    { via: "postmark", configured: false, last_received_at: null },
  ],
  drops: [
    { reason: "rate_limited", last_24h: 0, last_7d: 3 },
    { reason: "infected", last_24h: 1, last_7d: 1 },
  ],
  scanner: { state: "verified", checked_at: "2026-12-22T14:00:00Z" },
};

let container: HTMLDivElement;
let root: ReturnType<typeof createRoot>;

beforeEach(() => {
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
});
afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
});

async function show(over: Partial<EmailInHealth> = {}) {
  vi.mocked(api.emailInHealth).mockResolvedValue({ ...HEALTHY, ...over });
  await act(async () => root.render(<EmailInPage />));
}

const row = (label: string) =>
  [...container.querySelectorAll("tbody tr")]
    .map((tr) => [...tr.children].map((td) => td.textContent))
    .find((cells) => cells[0] === label);

it("shows status counts, last receipts and drop reasons", async () => {
  await show();
  expect(row("Held: sender not trusted")).toEqual([
    "Held: sender not trusted",
    "2",
    (1234).toLocaleString(),
  ]);
  expect(row("IMAP mailbox")?.[2]).toContain("2026-12-22 14:03:22 UTC");
  expect(row("Postmark webhook")).toEqual(["Postmark webhook", "No", "None on record"]);
  expect(row("Over the daily limit for one address")?.slice(1)).toEqual(["0", "3"]);
  expect(row("Malware found")?.slice(1)).toEqual(["1", "1"]);
  expect(container.querySelector("[role=alert]")).toBeNull();
});

it("warns with the fix when the scanner fails its limits check", async () => {
  await show({ scanner: { state: "unverified", checked_at: "2026-12-22T14:00:00Z" } });
  const alert = container.querySelector("[role=alert]")?.textContent;
  expect(alert).toContain("Every attachment is being dropped");
  expect(alert).toContain("docker compose --profile scan up -d --force-recreate clamav");
});

it("warns that mail waits while the scanner does not answer", async () => {
  await show({ scanner: { state: "unavailable", checked_at: "2026-12-22T14:00:00Z" } });
  expect(container.querySelector("[role=alert]")?.textContent).toContain("Incoming mail is waiting");
});

it("says a check still runs, never that scanning is off", async () => {
  await show({ scanner: { state: "checking", checked_at: null } });
  expect(container.textContent).toContain("The first check is still running");
  expect(container.textContent).not.toContain("Malware scanning is off");
});

it("does not warn about a scanner while Email in is not set up", async () => {
  await show({ configured: false, scanner: { state: "unverified", checked_at: null } });
  expect(container.querySelector("[role=alert]")).toBeNull();
  expect(container.textContent).toContain("Email in is not set up");
});

it("says when the feature flag is off", async () => {
  await show({ switched_on: false });
  expect(container.textContent).toContain("turned off in Feature flags");
});

it("does not warn when scanning is off", async () => {
  await show({ scanner: { state: "off", checked_at: null } });
  expect(container.querySelector("[role=alert]")).toBeNull();
  expect(container.textContent).toContain("Malware scanning is off");
});

it("never shows unreadable drop counts as none", async () => {
  await show({ drops: null });
  expect(container.textContent).toContain("The drop counts are unavailable");
  expect(container.textContent).not.toContain("dropped in the last 7 days");
});
