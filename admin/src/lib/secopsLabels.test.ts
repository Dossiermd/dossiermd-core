import { afterEach, expect, it, vi } from "vitest";
import { ApiError } from "./api";
import { secopsApi } from "./secopsApi";
import {
  formatLocal,
  formatUtc,
  REFUSAL_COPY,
  refusalMessage,
  windowLabel,
} from "./secopsLabels";

const REFUSAL_CODES = [
  "alert_not_found",
  "entity_not_reachable",
  "mute_not_found",
  "block_not_found",
  "account_not_found",
  "token_not_found",
  "rule_not_found",
  "own_alert_refused",
  "operator_step_up_required",
  "secops_disabled",
  "rule_unmutable",
  "entity_unmutable",
  "block_active",
  "demo_account",
  "erasure_pending",
  "token_already_revoked",
  "token_expired",
  "invalid_transition",
  "breach_assessment_required",
  "disposition_required",
  "coverage_confirmation_required",
  "invalid_lookup",
  "invalid_assignee",
  "security_store_unavailable",
  "secops_read_timeout",
  "alert_entity_mismatch",
  "target_mismatch",
];

afterEach(() => vi.unstubAllGlobals());

it("formats an instant in UTC with seconds and a zone label", () => {
  expect(formatUtc("2026-11-05T14:03:22Z")).toBe("2026-11-05 14:03:22 UTC");
  expect(formatUtc("2026-11-05T15:03:22.123456+01:00")).toBe("2026-11-05 14:03:22 UTC");
});

it("formats a local time with seconds and a zone label", () => {
  const iso = "2026-11-05T14:03:22Z";
  const zone = new Intl.DateTimeFormat(undefined, { timeZoneName: "short" })
    .formatToParts(new Date(iso))
    .find((part) => part.type === "timeZoneName")?.value;
  expect(zone).toBeTruthy();
  const out = formatLocal(iso);
  expect(out).toContain(":22");
  expect(out).toContain(zone);
});

it("never throws on a bad instant, which would take the whole page down mid-incident", () => {
  expect(formatUtc("not a date")).toBe("Time unavailable");
  expect(formatLocal("not a date")).toBe("Time unavailable");
});

it("has copy for every refusal code", () => {
  for (const code of REFUSAL_CODES) expect(REFUSAL_COPY[code], code).toBeTruthy();
});

it("a changed alert reloads itself, so its copy gives no instruction", () => {
  expect(REFUSAL_COPY.invalid_transition).toBe("This alert has changed.");
});

it("shows no raw snake case in refusal copy", () => {
  for (const [code, copy] of Object.entries(REFUSAL_COPY)) expect(copy, code).not.toMatch(/\w_\w/);
});

it("maps a known refusal", () => {
  expect(refusalMessage(new Error("block_active"))).toBe(REFUSAL_COPY.block_active);
});

it("passes an unmapped message through, never undefined", () => {
  expect(refusalMessage(new Error("Request failed (503)"))).toBe("Request failed (503)");
  expect(refusalMessage(new Error("Too many requests, wait a minute."))).toBe("Too many requests, wait a minute.");
});

it("answers something for a thrown non-error", () => {
  expect(refusalMessage(undefined)).toBe("Something went wrong. Try again.");
});

it("asks the server who can hold an alert", async () => {
  const fetcher = vi.fn(async () => Response.json([{ id: "op-1", display_name: "Sam" }]));
  vi.stubGlobal("fetch", fetcher);
  await expect(secopsApi.assignees()).resolves.toEqual([{ id: "op-1", display_name: "Sam" }]);
  expect(String(fetcher.mock.calls[0][0 as never])).toContain("/admin/secops/assignees");
});

// useStepUp resolves undefined on cancel, so a completed 204 must resolve to something else.
it.each([
  ["liftBlock", () => secopsApi.liftBlock("block-1", "receipt")],
  ["endMute", () => secopsApi.endMute("mute-1", "receipt")],
])("%s tells a completed change from a cancelled step-up", async (_name, call) => {
  vi.stubGlobal("fetch", vi.fn(async () => new Response(null, { status: 204 })));
  await expect(call()).resolves.toBe(true);
});

it.each([
  [7200, "2 h"],
  [3600, "1 h"],
  [900, "15 min"],
  [60, "1 min"],
  [30, "30 s"],
])("windowLabel(%i) is %s", (seconds, label) => {
  expect(windowLabel(seconds)).toBe(label);
});

// The store's 503 carries its code in a dict detail, which the message drops,
// so an action dialog said only "Request failed (503)" at the moment console containment stopped.
it("a Redis outage names Redis and the CLI, and the message keeps its status", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () =>
      Response.json(
        { detail: { code: "security_store_unavailable", message: "Sign-in checks are temporarily unavailable." } },
        { status: 503 },
      ),
    ),
  );
  const error = await secopsApi.assignees().catch((e: unknown) => e);
  expect(error).toBeInstanceOf(ApiError);
  expect((error as ApiError).message).toBe("Request failed (503)");
  expect((error as ApiError).code).toBe("security_store_unavailable");
  expect((error as ApiError).detailMessage).toBe("Sign-in checks are temporarily unavailable.");
  expect(refusalMessage(error)).toBe(REFUSAL_COPY.security_store_unavailable);
  expect(refusalMessage(error)).toMatch(/Redis/);
  expect(refusalMessage(error)).toContain("python -m app.cli secops");
});

it("a code the console has no copy for keeps the message", () => {
  expect(refusalMessage(new ApiError(503, "Request failed (503)", true, "kdf_busy"))).toBe("Request failed (503)");
});
