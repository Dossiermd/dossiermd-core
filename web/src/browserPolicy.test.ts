import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { expect, it } from "vitest";

// Run after the web build; cross-SPA assertions live in test_browser_policy_build.py.
it("checks the built patient policy against the spec", () => {
  const policy = JSON.parse(readFileSync("dist-policy/browser-policy.json", "utf8"));
  const html = readFileSync("dist/index.html", "utf8");
  expect(policy.surface).toBe("patient");
  expect(policy.html_sha256).toBe(createHash("sha256").update(html).digest("hex"));
  expect(policy.csp).toContain("default-src 'none'");
  expect(policy.csp).toContain("frame-ancestors 'none'");
  expect(policy.csp).toContain("worker-src 'self'");
  expect(policy.csp).toContain("connect-src 'self';");
  expect(policy.tt_report_only).toBe("require-trusted-types-for 'script'; trusted-types dossiermd-preview dompurify");
  expect(policy.permissions_policy).toContain("microphone=(self)");
  expect(html).not.toMatch(/<meta[^>]+(?:http-equiv=["']Content-Security-Policy|name=["']referrer)/i);
  const caddy = readFileSync("dist-policy/browser-policy.caddy", "utf8");
  expect(caddy).toContain(policy.csp);
  expect(caddy).toContain("X-Frame-Options \"DENY\"");
});
