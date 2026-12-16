import { beforeEach, describe, expect, it } from "vitest";
import {
  REGIONS,
  europeSteer,
  regionForHost,
  regionRedirect,
  setStoredRegionId,
  stampRegionFromQuery,
  storedRegionId,
  usSteer,
} from "./regions";

beforeEach(() => localStorage.clear());

describe("europeSteer", () => {
  it.each(["DE", "GB", "CH", "gb", "AT", "IS", "LI", "NO", "AX", "GF", "GP", "MQ", "RE", "YT", "MF", "JE", "GG", "IM", "GI"])(
    "offers Europe for %s on the US host", (country) => {
      expect(europeSteer("app.us.dossiermd.com", country)).toEqual(REGIONS[0]);
    },
  );
  it.each(["US", "", "ZZ", "CA", "FO", "GL"])("does not steer %s", (country) => {
    expect(europeSteer("app.us.dossiermd.com", country)).toBeNull();
  });
  it.each(["app.eu.dossiermd.com", "localhost:7401", "staging.example.test"])(
    "does not steer on %s", (host) => { expect(europeSteer(host, "DE")).toBeNull(); },
  );
});

describe("usSteer", () => {
  it.each(["US", "us"])("offers the US for %s on the Europe host", (country) => {
    expect(usSteer("app.eu.dossiermd.com", country)).toEqual(REGIONS[1]);
  });
  it.each(["DE", "GB", "", "ZZ"])("does not steer %s", (country) => {
    expect(usSteer("app.eu.dossiermd.com", country)).toBeNull();
  });
  it.each(["app.us.dossiermd.com", "localhost:7401", "staging.example.test"])(
    "does not steer on %s", (host) => { expect(usSteer(host, "US")).toBeNull(); },
  );
});

describe("regionForHost", () => {
  it("maps the two prod hosts and nothing else", () => {
    expect(regionForHost("app.eu.dossiermd.com")?.id).toBe("eu");
    expect(regionForHost("app.us.dossiermd.com")?.id).toBe("us");
    expect(regionForHost("staging.example.test")).toBeNull();
    expect(regionForHost("localhost:7401")).toBeNull();
    // The legacy/neutral host is only a redirect, never a region origin.
    expect(regionForHost("app.dossiermd.com")).toBeNull();
    expect(regionForHost("evil-app.eu.dossiermd.com.attacker.example")).toBeNull();
  });
});

describe("regionRedirect (loop safety)", () => {
  it("redirects between prod origins when the preference differs, carrying path + stamp", () => {
    const url = regionRedirect("app.eu.dossiermd.com", "us", "/register?ref=ABCD-EFGH");
    expect(url).toBe("https://app.us.dossiermd.com/register?ref=ABCD-EFGH&region=us");
  });
  it("stays put when the preference matches the current origin", () => {
    expect(regionRedirect("app.us.dossiermd.com", "us", "/login")).toBeNull();
  });
  it("never redirects region-less hosts (staging/localhost), whatever storage says", () => {
    expect(regionRedirect("staging.example.test", "us", "/login")).toBeNull();
    expect(regionRedirect("localhost:7401", "eu", "/login")).toBeNull();
  });
  it("ignores unknown or missing preferences", () => {
    expect(regionRedirect("app.eu.dossiermd.com", "mars", "/login")).toBeNull();
    expect(regionRedirect("app.eu.dossiermd.com", null, "/login")).toBeNull();
  });
  it("never leaves the target origin for a protocol-relative / backslash path (open-redirect guard)", () => {
    // A pathname beginning "//" (or "/\") is protocol-relative; new URL(rel, origin) would
    // resolve it to a foreign host. It must be neutralised to the target origin's root.
    for (const evil of ["//evil.com/login", "/\\evil.com/login", "///evil.com", "//evil.com"]) {
      const url = regionRedirect("app.eu.dossiermd.com", "us", evil);
      expect(new URL(url!).host).toBe("app.us.dossiermd.com");
    }
    expect(regionRedirect("app.eu.dossiermd.com", "us", "//evil.com/login")).toBe(
      "https://app.us.dossiermd.com/?region=us",
    );
  });
  it("drops capability paths when changing region", () => {
    expect(regionRedirect("app.eu.dossiermd.com", "us", "/accept-invite?token=xyz")).toBe(
      "https://app.us.dossiermd.com/?region=us",
    );
  });
});

describe("stampRegionFromQuery", () => {
  it("stamps when the param names the current origin's region", () => {
    expect(stampRegionFromQuery("app.us.dossiermd.com", "?region=us")).toBe(true);
    expect(storedRegionId()).toBe("us");
  });
  it("ignores mismatched or absent params and region-less hosts", () => {
    expect(stampRegionFromQuery("app.eu.dossiermd.com", "?region=us")).toBe(false);
    expect(stampRegionFromQuery("app.eu.dossiermd.com", "")).toBe(false);
    expect(stampRegionFromQuery("staging.example.test", "?region=eu")).toBe(false);
    expect(storedRegionId()).toBeNull();
  });
});

describe("stored preference round-trip", () => {
  it("persists and reads back", () => {
    setStoredRegionId("eu");
    expect(storedRegionId()).toBe("eu");
  });
  it("matches the Android twin's region ids", () => {
    // TWIN: android data/Environments.kt prod_eu/prod_us — ids drive the cross-origin
    // stamp; keep them stable.
    expect(REGIONS.map((r) => r.id)).toEqual(["eu", "us"]);
  });
  it("labels the EU region 'Europe & UK'", () => {
    // TWIN: android ApiEnv labels + site REGION_APPS names — keep identical.
    expect(REGIONS.map((r) => r.label)).toEqual(["Europe & UK", "United States"]);
  });
});

it("region changes retain only typed ceremony fields and safe nested return paths", () => {
  expect(regionRedirect("app.eu.dossiermd.com", "us", "/login?email=secret&next=%2Fmeasurements%3Fmetric%3Dglucose%26token%3Dproof#proof"))
    .toBe("https://app.us.dossiermd.com/login?next=%2Fmeasurements%3Fmetric%3Dglucose&region=us");
  expect(regionRedirect("app.eu.dossiermd.com", "us", "/%5cevil.test"))
    .toBe("https://app.us.dossiermd.com/?region=us");
});
