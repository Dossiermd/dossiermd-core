import { expect, it } from "vitest";
import { apiReferenceUrl } from "@dossiermd/shared/lib/apiReference";
import { API_REFERENCE_CONFIG } from "./apiReference";

const STATIC = "https://docs.dossiermd.com/reference/api/dossiermd-api";
it.each(["/api", "https://api.example.invalid", "https://health.example.org/api", ""])
  ("uses static docs independently of transport: %s", (backend) => {
    expect(apiReferenceUrl(backend)).toBe(STATIC);
  });
it("defaults to static and requires the development opt-in", () => {
  expect(apiReferenceUrl()).toBe(STATIC);
  expect(API_REFERENCE_CONFIG.developmentDocs).toBe(false);
});
it("allows explicit direct-backend development without a doubled prefix", () => {
  expect(apiReferenceUrl("http://localhost:7400/", true)).toBe("http://localhost:7400/api/v1/docs");
  expect(apiReferenceUrl("https://example.invalid", true)).toBe("https://example.invalid/api/v1/docs");
});
it.each(["/api", "https://example.invalid/api", "javascript:alert(1)", "//example.invalid",
  "https://user:pass@example.invalid", "https://@example.invalid", "https://example.invalid?token=fixture", "https://example.invalid/#fixture",
  "ftp://example.invalid", "https://example.invalid/path", "https://example.invalid/?", "https://example.invalid/#",
  "https://example.invalid/../", "https://example.invalid\\api", " https://example.invalid", "https://example.invalid\n"])
  ("rejects an invalid development origin: %s", (backend) => {
    expect(apiReferenceUrl(backend, true)).toBe(STATIC);
  });
