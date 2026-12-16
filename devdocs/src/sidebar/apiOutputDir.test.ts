import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

// docusaurus-plugin-openapi-docs strips the docs folder from the generated sidebar ids only when
// `outputDir` starts with the docs folder's bare name. With a leading "./" the ids kept that
// folder in front, the docs plugin rejected them, and `docusaurus build` failed.
const API_OUTPUT_DIR = ["docs", "reference", "api"].join("/");

describe("OpenAPI outputDir", () => {
  it("names the docs folder without a leading ./ so the generated sidebar ids resolve", () => {
    const config = readFileSync(join(__dirname, "..", "..", "docusaurus.config.ts"), "utf8");
    const dirs = [...config.matchAll(/outputDir:\s*"([^"]+)"/g)].map((m) => m[1]);
    expect(dirs).toEqual([API_OUTPUT_DIR]);
  });
});
