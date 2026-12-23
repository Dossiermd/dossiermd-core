import { afterEach, describe, expect, it, vi } from "vitest";
import { createElement } from "react";
import { render, screen, cleanup } from "@testing-library/react";
import { formatClock, formatDate, formatDateTime, formatShortDay, getFormatContext, today, type AccountFormatPreferences } from "@/lib/utils";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { archiveFormatSource, viewerFormatContext, initializeViewerFormat } from "./format";
import type { BootPayload } from "./contract";
import { FIXTURE_MANIFEST } from "~/test/fixtures";
import vectors from "../../../tests/fixtures/account_format_v1.json";

afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.useRealTimers(); });
function Probe() { useFormatPreferences(); return createElement("output", null, `${formatDate("2026-06-22")} ${formatClock("08:05")}`); }
describe("viewer formatting", () => {
  it("installs the country policy before mounting with inaccessible storage and no network", () => {
    vi.spyOn(window, "localStorage", "get").mockImplementation(() => { throw new Error("opaque origin"); });
    const fetch = vi.fn(() => { throw new Error("no network"); }); vi.stubGlobal("fetch", fetch);
    const base = FIXTURE_MANIFEST.viewer_context!;
    const gb = { ...base, user: { ...base.user, country: "GB", timezone: "Europe/London" } };
    const context = viewerFormatContext(gb.user, { locale: "en-US", timezone: "UTC" });
    expect(context.timezone).toBe("Europe/London");
    initializeViewerFormat(gb.user, { locale: "en-US", timezone: "UTC" });
    render(createElement(Probe)); expect(screen.getByText("22/06/2026 08:05")).toBeTruthy();
    expect(fetch).not.toHaveBeenCalled(); expect(getFormatContext()).toEqual(context);
  });
  it("ignores legacy date and clock preferences when comparing archived civil dates", () => {
    localStorage.setItem("mm_date_style", "mdy");
    localStorage.setItem("mm_time_style", "h12");
    try {
      initializeViewerFormat(FIXTURE_MANIFEST.viewer_context!.user, { locale: "en-US", timezone: "America/New_York" });
      expect(formatDate("2026-02-06")).toBe("06/02/2026");
      expect(formatDate("2026-05-06")).toBe("06/05/2026");
      expect(formatClock("08:05")).toBe("08:05");
    } finally { localStorage.removeItem("mm_date_style"); localStorage.removeItem("mm_time_style"); }
  });
  it("uses US country with reader zone, and reader locale only for absent country/context", () => {
    const base = FIXTURE_MANIFEST.viewer_context!;
    const us = { ...base, user: { ...base.user, country: "US", timezone: null } };
    const runtime = { locale: "en-GB", timezone: "Asia/Kathmandu" };
    const context = viewerFormatContext(us.user, runtime);
    expect(formatDate("2026-06-22", undefined, context)).toBe("06/22/2026");
    expect(formatClock("08:05", context)).toBe("8:05 AM"); expect(context.timezone).toBe("Asia/Kathmandu");
    const reader = { locale: "en-US", timezone: "invalid" };
    for (const archived of [null, { ...base.user, country: null, timezone: null }]) {
      const fallback = viewerFormatContext(archived, reader);
      expect(formatDate("2026-06-22", undefined, fallback)).toBe("06/22/2026"); expect(fallback.timezone).toBe("UTC");
    }
  });
  it("uses the account's chosen styles over its country's convention", () => {
    const base = FIXTURE_MANIFEST.viewer_context!;
    const user = { ...base.user, country: "GB", timezone: "Europe/London", date_style: "ymd" as const, time_style: "h12" as const };
    const boot = { manifest: FIXTURE_MANIFEST, viewer_context: { ...base, version: 2, user } } as unknown as BootPayload;
    initializeViewerFormat(archiveFormatSource(boot), { locale: "en-GB", timezone: "UTC" });
    render(createElement(Probe)); expect(screen.getByText("2026-06-22 8:05 AM")).toBeTruthy();
  });
  it("reads null and absent styles as Automatic", () => {
    const { user } = FIXTURE_MANIFEST.viewer_context!;
    const runtime = { locale: "en-US", timezone: "UTC" };
    expect("date_style" in user).toBe(false);
    const older = viewerFormatContext(user, runtime);
    expect(older).toMatchObject({ dateStyle: "auto", timeStyle: "auto", dateOrder: "dmy", hourCycle: "h24" });
    expect(viewerFormatContext({ ...user, date_style: null, time_style: null }, runtime)).toEqual(older);
  });
  it("formats a CLI archive (no exporting user) in the family owner's country", () => {
    // Regression: an archive built with `python -m app.cli archive` showed US dates to a UK account.
    const boot = { manifest: { ...FIXTURE_MANIFEST, viewer_context: null,
      display_format: { country: "GB", timezone: "Europe/London", time_style: "h12" } }, viewer_context: null } as unknown as BootPayload;
    initializeViewerFormat(archiveFormatSource(boot), { locale: "en-US", timezone: "America/New_York" });
    expect(formatDate("2026-06-22")).toBe("22/06/2026");
    expect(formatClock("08:05")).toBe("8:05 AM");
    expect(getFormatContext().timezone).toBe("Europe/London");
  });
  it("prefers the exporting user's snapshot over the manifest's owner format", () => {
    const base = FIXTURE_MANIFEST.viewer_context!;
    const ctx = { ...base, user: { ...base.user, country: "US", timezone: null } };
    const boot = { manifest: { ...FIXTURE_MANIFEST, display_format: { country: "GB", timezone: null } },
      viewer_context: ctx } as unknown as BootPayload;
    expect(archiveFormatSource(boot)).toBe(ctx.user);
    expect(archiveFormatSource(null)).toBeNull();
  });
  it.each(vectors.rows)("shares the canonical renderer vector $id", row => {
    // All renderers consume the same literals.
    const p = row.preferences as AccountFormatPreferences;
    const context = resolveFormatContext(p, row.runtime);
    const value = row.value ?? "";
    let actual = "";
    switch (row.kind) {
      case "date": actual = formatDate(value, undefined, context); break;
      case "clock": actual = formatClock(value, context); break;
      case "dateTime": actual = formatDateTime(value, context); break;
      case "shortDay": actual = formatShortDay(value, row.now, context); break;
      case "today": vi.useFakeTimers(); vi.setSystemTime(new Date(row.now)); setUserFormatPreferences(p, row.runtime); actual = today(); break;
    }
    expect(actual).toBe(row.expected);
  });
});
import { resolveFormatContext, setUserFormatPreferences } from "@/lib/utils";

it("the real viewer entry point installs the archive's preferences before rendering", async () => {
  const { deliverFixtureArchive, resetArchive } = await import("~/test/archive");
  resetArchive();
  const base = FIXTURE_MANIFEST.viewer_context!;
  deliverFixtureArchive({ viewer_context: { ...base, user: { ...base.user, country: "GB", timezone: "Europe/London" } } });
  setUserFormatPreferences({ country: "US", date_style: "mdy", time_style: "h12" });
  vi.spyOn(window, "localStorage", "get").mockImplementation(() => { throw new Error("opaque origin"); });
  const fetch = vi.fn(() => { throw new Error("offline archive"); }); vi.stubGlobal("fetch", fetch);
  let first: ReturnType<typeof getFormatContext> | undefined;
  vi.doMock("react-dom/client", () => ({ createRoot: () => ({ render: (node: import("react").ReactNode) => {
    first = getFormatContext(); render(node);
  } }) }));
  vi.doMock("~/App", () => ({ App: Probe }));
  const root = document.createElement("div"); root.id = "root"; document.body.append(root);
  try {
    await import("../main");
    expect(first).toMatchObject({ country: "GB", dateStyle: "auto", timeStyle: "auto", hourCycle: "h24" });
    expect(screen.getByText("22/06/2026 08:05")).toBeTruthy();
    expect(fetch).not.toHaveBeenCalled();
  } finally {
    vi.doUnmock("react-dom/client"); vi.doUnmock("~/App"); resetArchive(); root.remove();
  }
});
