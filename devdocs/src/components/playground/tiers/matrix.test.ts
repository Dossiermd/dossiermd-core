import { existsSync, readFileSync } from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { describe, expect, it } from "vitest";
import {
  EXITS,
  GROUPS,
  OPERATOR,
  STATE_KEYS,
  citeLabel,
  citeUrl,
  stateKey,
  summarySentence,
  tally,
  tierOf,
  type Cite,
} from "./matrix";

const repoRoot = path.resolve(__dirname, "../../../../..");
const fileCache = new Map<string, string[]>();
function linesOf(rel: string): string[] {
  let lines = fileCache.get(rel);
  if (!lines) {
    lines = readFileSync(path.join(repoRoot, rel), "utf8").split("\n");
    fileCache.set(rel, lines);
  }
  return lines;
}

const allCites: { owner: string; cite: Cite }[] = [
  ...EXITS.flatMap((e) => e.cites.map((cite) => ({ owner: e.id, cite }))),
  ...OPERATOR.cites.map((cite) => ({ owner: "operator", cite })),
];

describe("tier matrix citations", () => {
  it("resolves the repository root", () => {
    expect(existsSync(path.join(repoRoot, "app/security/tiers.py"))).toBe(true);
  });

  it.each(allCites.map(({ owner, cite }) => [`${owner} → ${citeLabel(cite)}`, cite] as const))(
    "%s: the path exists, the lines are in range and hold the quoted code",
    (_label, cite) => {
      expect(existsSync(path.join(repoRoot, cite.path)), `${cite.path} exists`).toBe(true);
      const lines = linesOf(cite.path);
      const to = cite.to ?? cite.from;
      expect(cite.from).toBeGreaterThanOrEqual(1);
      expect(to).toBeGreaterThanOrEqual(cite.from);
      expect(to, `${cite.path} has ${lines.length} lines`).toBeLessThanOrEqual(lines.length);
      const span = lines.slice(cite.from - 1, to).join("\n");
      expect(span, `${cite.path}#L${cite.from}-L${to} should contain ${cite.contains}`).toContain(cite.contains);
    },
  );

  it("builds GitHub links with line anchors", () => {
    expect(citeUrl({ path: "app/x.py", from: 3, contains: "" })).toBe(
      "https://github.com/Dossiermd/dossiermd-core/blob/main/app/x.py#L3",
    );
    expect(citeUrl({ path: "app/x.py", from: 3, to: 9, contains: "" })).toMatch(/#L3-L9$/);
  });
});

describe("tier matrix coverage", () => {
  it("covers every exit the brief names, and more", () => {
    const ids = EXITS.map((e) => e.id);
    for (const id of ["backup", "archive", "export", "share", "report", "familyHistory", "index", "assistant", "mcp", "publicApi", "breakglass", "propagation", "moveout"]) {
      expect(ids).toContain(id);
    }
    expect(new Set(ids).size).toBe(ids.length);
  });

  it("has a verdict and a one-sentence reason for every exit in every state", () => {
    for (const exit of EXITS) {
      expect(exit.cites.length, exit.id).toBeGreaterThan(0);
      expect(GROUPS.map((g) => g.id)).toContain(exit.group);
      for (const key of STATE_KEYS) {
        const cell = exit.cells[key];
        expect(cell, `${exit.id}.${key}`).toBeDefined();
        expect(["carries", "leaves", "optIn"]).toContain(cell.verdict);
        expect(cell.reason.trim().length, `${exit.id}.${key}`).toBeGreaterThan(10);
        expect(cell.reason.trim().endsWith("."), `${exit.id}.${key} ends with a full stop`).toBe(true);
      }
    }
    for (const key of STATE_KEYS) expect(OPERATOR.cells[key].length).toBeGreaterThan(10);
  });

  it("maps the two controls onto Tier 0, 1 and 2", () => {
    expect(tierOf("meta", false)).toBe(0);
    expect(tierOf("meta", true)).toBe(0);
    expect(tierOf("content", false)).toBe(1);
    expect(tierOf("content", true)).toBe(2);
    expect(new Set(STATE_KEYS.map((k) => k)).size).toBe(4);
    expect(stateKey("content", true)).toBe("contentPrivate");
    expect(stateKey("meta", true)).toBe("metaPrivate");
  });

  it("keeps the rules the product states", () => {
    const byId = Object.fromEntries(EXITS.map((e) => [e.id, e]));
    // Copies of record carry everything, private items included.
    for (const exit of EXITS.filter((e) => e.group === "copy")) {
      for (const key of STATE_KEYS) expect(exit.cells[key].verdict, `${exit.id}.${key}`).toBe("carries");
    }
    // Every other way out leaves a private record out, except the opt-in emergency release.
    for (const exit of EXITS.filter((e) => e.group !== "copy")) {
      const expected = exit.id === "breakglass" ? "optIn" : "leaves";
      expect(exit.cells.contentPrivate.verdict, exit.id).toBe(expected);
      expect(exit.cells.metaPrivate.verdict, exit.id).toBe(expected);
    }
    expect(byId.breakglass.cells.content.verdict).toBe("carries");
  });

  it("tallies each state", () => {
    for (const key of STATE_KEYS) {
      const t = tally(key);
      expect(t.carries + t.leaves + t.optIn).toBe(EXITS.length);
    }
    expect(summarySentence("contentPrivate")).toBe(
      `Tier 2: 4 of ${EXITS.length} ways out carry it, 1 only if opted in, ${EXITS.length - 5} leave it out.`,
    );
  });
});

describe("tier matrix prose", () => {
  it("passes the site's prose rules", async () => {
    const rulesUrl = pathToFileURL(path.resolve(__dirname, "../../../../scripts/prose-rules.mjs")).href;
    const { SAFETY_RULES, VOICE_RULES } = (await import(rulesUrl)) as {
      SAFETY_RULES: [RegExp, string][];
      VOICE_RULES: [RegExp, string][];
    };
    const texts = [
      ...GROUPS.flatMap((g) => [g.title, g.hint]),
      ...EXITS.flatMap((e) => [e.name, e.when, ...STATE_KEYS.map((k) => e.cells[k].reason)]),
      ...STATE_KEYS.map((k) => OPERATOR.cells[k]),
    ];
    for (const text of texts) {
      for (const [re, why] of [...SAFETY_RULES, ...VOICE_RULES]) {
        expect(re.test(text), `${why}: ${text}`).toBe(false);
      }
      expect(text, "no em dashes in cell text").not.toContain("—");
    }
  });
});
