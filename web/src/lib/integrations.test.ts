import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { BETA_INTEGRATIONS, betaNote, offerBetaNote } from "./integrations";
import { describe, expect, it } from "vitest";
import type { Integration } from "@/lib/types";
import {
  POLAR_HISTORY_NOTE,
  cloudPrecedenceNote,
  cloudPrecedenceErrorNote,
  connectActionLabel,
  DISCONTINUED_STATUS,
  FITBIT_RETIRED_NOTE,
  STRAVA_RETIRED_NOTE,
  retiredConnectNote,
  integrationCallbackMessage,
  integrationStatus,
  integrationSyncMessage,
  safeAuthorizeUrl,
} from "./integrations";

const COMPLETED_AT = "2026-10-05T12:00:00Z";

function fixture(overrides: Partial<Integration> = {}): Integration {
  return {
    id: "integration-1",
    provider: "polar",
    beta: false,
    member_id: "member-1",
    member_name: "Jane",
    status: "active",
    region: null,
    last_synced_at: COMPLETED_AT,
    last_error: null,
    reading_count: 37,
    ...overrides,
  };
}

describe("integrationStatus patient copy", () => {
  it("shows a vendor-retired connection as not syncing, with no sync", () => {
    const s = integrationStatus(
      fixture({ provider: "fitbit", status: DISCONTINUED_STATUS }),
    );
    expect(DISCONTINUED_STATUS).toBe("discontinued");
    expect(s).toEqual({ label: "Not syncing", canSync: false });
  });

  it("offers no Fitbit connect and says why, in the twin copy", () => {
    expect(FITBIT_RETIRED_NOTE).toBe(
      "Fitbit's Web API, which this connection uses, is turned off on 30 October 2026, so new Fitbit connections aren't offered. Fitbit data can also reach DossierMD through Health Connect, Apple Health or a Fitbit export file.",
    );
    expect(retiredConnectNote("fitbit", true)).toBe(FITBIT_RETIRED_NOTE);
    expect(retiredConnectNote("oura", true)).toBeNull();
  });

  it("offers no Strava connect and says why, in the twin copy", () => {
    expect(STRAVA_RETIRED_NOTE).toBe(
      "DossierMD no longer syncs Strava, so new Strava connections aren't offered. Workouts already imported from Strava are kept, and a GPX or TCX file exported from Strava can still be imported as a workout.",
    );
    expect(retiredConnectNote("strava", false)).toBe(STRAVA_RETIRED_NOTE);
  });

  it("drops the Strava note once the server offers Strava again", () => {
    expect(retiredConnectNote("strava", true)).toBeNull();
    expect(offerBetaNote("strava", "Strava", true)).toBe(betaNote("Strava"));
  });
});

describe("integration completion messages", () => {
  it("reports a manual retirement without claiming a successful sync", () => {
    const discontinued = fixture({
      provider: "fitbit",
      status: DISCONTINUED_STATUS,
      last_error: "Fitbit changed how apps connect, so this connection stopped on 30 October 2026.",
    });
    expect(integrationSyncMessage(discontinued)).toBe(
      "Fitbit changed how apps connect, so this connection stopped on 30 October 2026.",
    );
    expect(integrationSyncMessage({ ...discontinued, last_error: null })).toBe("Not syncing.");
  });
});

describe("direct integration presentation", () => {
  it.each(["polar", "withings", "oura", "fitbit", "dexcom", "strava"])("treats %s as direct", (provider) => {
    const row = fixture({ provider });
    expect(integrationStatus(row)).toEqual({ label: "active", canSync: true });
    expect(integrationCallbackMessage(row)).toBe("Connected — pulled 37 reading(s).");
    expect(integrationSyncMessage(row)).toBe("Synced");
    expect(integrationStatus(fixture({provider, status: "error"})).label).toBe("error");
    expect(integrationSyncMessage(fixture({provider, status: "error"}))).toBe("Sync failed.");
  });
  it("reports partial sync failure", () => {
    const row = fixture({ status: "error", last_error: "partial: spo2" });
    expect(integrationStatus(row).label).toBe("error");
    expect(integrationSyncMessage(row)).toBe("Sync failed.");
  });
  it("keeps actions scoped to the selected person", () => {
    expect(connectActionLabel([fixture()], "polar", "member-1")).toBe("Reconnect");
    expect(connectActionLabel([fixture()], "polar", "member-2")).toBe("Connect");
    expect(connectActionLabel([fixture()], "withings", "member-1")).toBe("Connect");
    expect(connectActionLabel([], "polar", "member-1")).toBe("Connect");
  });
});

function backendBetaKeys(): string[] {
  const path = resolve(dirname(fileURLToPath(import.meta.url)),
    "../../../app/services/integration_registry.py");
  const source = readFileSync(path, "utf8");
  const calls = [...source.matchAll(/^    IntegrationDef\(\s*"([a-z_]+)"([\s\S]*?)^    \),/gm)];
  const count = [...source.matchAll(/^    IntegrationDef\(/gm)].length;
  expect(count, "integration registry parser found no calls").toBeGreaterThan(0);
  expect(calls.length, "integration registry parser missed a call").toBe(count);
  return calls.filter((call) => /^\s*beta=True,\s*$/m.test(call[2]))
    .map((call) => call[1]).sort();
}

describe("connector beta validation twins", () => {
  it("pins the offer set to the backend registry, including backend-only flips", () => {
    expect([...BETA_INTEGRATIONS].sort()).toEqual(backendBetaKeys());
    for (const key of ["libreview", "health_connect", "samsung_health", "apple_health", "file_import", "whoop", "garmin"])
      expect(BETA_INTEGRATIONS.has(key)).toBe(false);
  });

  it.each(["Withings", "Dexcom", "Oura", "Fitbit", "Strava", "Polar"])(
    "uses the exact validation copy for %s", (label) => {
      expect(betaNote(label)).toBe(
        `Beta — this connection hasn't been checked against a real ${label} account yet. Compare your first sync with the ${label} app.`,
      );
    },
  );

  it("puts the note on every Beta offer except the retired Fitbit and Strava ones", () => {
    for (const [key, label] of [["withings", "Withings"], ["dexcom", "Dexcom"], ["oura", "Oura"],
      ["polar", "Polar"]])
      expect(offerBetaNote(key, label, true)).toBe(betaNote(label));
    expect(offerBetaNote("fitbit", "Fitbit", true)).toBeNull();
    expect(offerBetaNote("strava", "Strava", false)).toBeNull();
    expect(offerBetaNote("libreview", "LibreView", true)).toBeNull();
  });
});


it("offers the Oura workout upgrade only while this person's grant cannot read workouts", () => {
  const blocked = { ...fixture({ provider: "oura", status: "active" }), member_id: "member-1",
    unavailable: ["workout"] };
  expect(connectActionLabel([blocked], "oura", "member-1")).toBe("Reconnect to add workouts");
  expect(connectActionLabel([{ ...blocked, status: "error" }], "oura", "member-1"))
    .toBe("Reconnect to add workouts");
  expect(connectActionLabel([blocked], "oura", "member-2")).toBe("Connect");
  // Granted (or only another optional endpoint missing): the nudge is gone.
  expect(connectActionLabel([{ ...blocked, unavailable: [] }], "oura", "member-1"))
    .not.toBe("Reconnect to add workouts");
  expect(connectActionLabel([{ ...blocked, unavailable: ["vO2_max"] }], "oura", "member-1"))
    .not.toBe("Reconnect to add workouts");
  expect(connectActionLabel([{ ...blocked, provider: "polar" }], "polar", "member-1"))
    .not.toBe("Reconnect to add workouts");
  // A stale pre-existing duplicate row can't keep the nudge once the reused row reads workouts.
  const reused = { ...blocked, id: "reused", unavailable: [] };
  expect(connectActionLabel([reused, { ...blocked, id: "stale" }], "oura", "member-1"))
    .not.toBe("Reconnect to add workouts");
});

it("states Polar's documented exercise history limit", () => {
  expect(POLAR_HISTORY_NOTE).toBe("Polar shares only exercises uploaded to Flow in the last 30 days and after connecting here. Earlier exercise history is unavailable.");
});


const PRECEDENCE: [string, string, string][] = [
  ["withings", "Withings", "weight, height, body composition, blood pressure, SpO₂, temperature and VO₂ max"],
  ["dexcom", "Dexcom", "glucose readings"],
  ["oura", "Oura", "heart rate, resting heart rate, HRV, SpO₂, breathing rate, temperature deviation, VO₂ max, sleep and workouts"],
  ["fitbit", "Fitbit", "weight, BMI, resting heart rate, HRV, SpO₂, breathing rate and VO₂ max"],
  ["strava", "Strava", "workouts"],
  ["polar", "Polar", "heart rate, SpO₂, temperature, sleep and workouts"],
];

it.each(PRECEDENCE)("states only what %s's cloud covers", (provider, label, kinds) => {
  const note = `While ${label} is connected here, it can supply ${kinds}. In Health Connect / Apple Health, while this connection covers these kinds and dates, the matching phone readings may be skipped. Everything else still syncs.`;
  expect(cloudPrecedenceNote(provider)).toBe(note);
  expect(cloudPrecedenceNote(provider, "active")).toBe(note);
  expect(cloudPrecedenceErrorNote(provider, "error")).toBe(
    `This connection is failing, so its ${kinds} may be missing for now. For the same ${label} data in Health Connect / Apple Health, while this connection covers these kinds and dates, the matching phone readings may be skipped. To use Health Connect / Apple Health instead, remove this connection. Readings skipped meanwhile can be restored with Re-import.`,
  );
  expect(cloudPrecedenceErrorNote(provider, "active")).toBeNull();
  expect(cloudPrecedenceNote(provider, "error")).toBe(note);
  expect(cloudPrecedenceNote(provider, "disabled")).toBeNull();
  expect(cloudPrecedenceErrorNote(provider, "disabled")).toBeNull();
  // A retired connection covers nothing: no precedence copy, and never "reconnect".
  expect(cloudPrecedenceNote(provider, DISCONTINUED_STATUS)).toBeNull();
  expect(cloudPrecedenceErrorNote(provider, DISCONTINUED_STATUS)).toBeNull();
});

it("pins one sentence literally and has no rule for other providers", () => {
  expect(cloudPrecedenceNote("strava")).toBe(
    "While Strava is connected here, it can supply workouts. In Health Connect / Apple Health, while this connection covers these kinds and dates, the matching phone readings may be skipped. Everything else still syncs.",
  );
  expect(cloudPrecedenceNote("libreview")).toBeNull();
  expect(cloudPrecedenceNote("constructor")).toBeNull();
  expect(cloudPrecedenceErrorNote("toString", "error")).toBeNull();
  for (const provider of ["withings", "dexcom", "oura", "fitbit", "strava", "polar"]) {
    expect(cloudPrecedenceErrorNote(provider, "error")).not.toMatch(/reconnect/i);
  }
});

// SEC: a connect answer's authorize_url is opened only as an https address. Same vectors in
// Android IntegrationStatusTest.kt and iOS IntegrationStatusTests.swift.
describe("safeAuthorizeUrl", () => {
  it.each([
    ["https://www.fitbit.com/oauth2/authorize?client_id=x&state=y", true],
    ["HTTPS://cloud.ouraring.com/oauth/authorize", true],
    ["https://flow.polar.com:443/oauth2/authorization", true],
    ["http://www.fitbit.com/oauth2/authorize", false],
    ["javascript:alert(document.cookie)", false],
    [" https://www.fitbit.com/", false],
    ["https://www.fitbit.com/\nx", false],
    ["https:///path", false],
    ["https://", false],
    ["intent://scan/#Intent;scheme=zxing;end", false],
    ["dossiermd://oauth?code=1", false],
    ["", false],
  ])("%s → %s", (raw, ok) => {
    expect(safeAuthorizeUrl(raw)).toBe(ok ? raw : null);
  });
});
