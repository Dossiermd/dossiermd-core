// The data model of "What does an attacker get?" and the one function that combines ticks.
//
// The page states, once, what each compromise yields on its own (a Scenario's Yields) and
// how compromises combine (Rules). Nothing is written per combination: `combine` takes the
// ticked scenarios, adds what they imply (`grants`, and rules that grant), fires every rule
// whose needs are met, and keeps the strongest verdict for each kind of data, with every
// reason that reached it.
import type { ReactNode } from "react";

/** How much of one kind of data an attacker can read. */
export type Verdict = "none" | "sealed" | "hash" | "partial" | "open";

/** Weakest to strongest. Combining keeps the strongest. */
export const VERDICT_RANK: Record<Verdict, number> = {
  none: 0,
  sealed: 1,
  hash: 2,
  partial: 3,
  open: 4,
};

export const VERDICT_WORD: Record<Verdict, string> = {
  open: "Readable",
  partial: "Partly readable",
  hash: "Hash only",
  sealed: "Sealed",
  none: "Out of reach",
};

/** One line for the legend: what the verdict means. */
export const VERDICT_MEANS: Record<Verdict, string> = {
  open: "plaintext, or decryptable with what the attacker holds",
  partial: "some of it is readable; the reason says which part",
  hash: "a one-way hash: open only to offline guessing",
  sealed: "ciphertext, and the key is not in reach",
  none: "not in it, and not reachable from it",
};

export const VERDICTS: Verdict[] = ["open", "partial", "hash", "sealed", "none"];

export type Tier = 0 | 1 | 2;

export interface DataKindDef {
  id: string;
  /** Short column heading, a word or two. */
  short: string;
  /** Full name, for the detail panel and the text list. */
  label: string;
  /** The tier of this data, which colours its verdict marks. Omit for non-family data. */
  tier?: Tier;
  about: ReactNode;
}

export interface YieldDef {
  rows: string[];
  verdict: Verdict;
  reason: ReactNode;
}

export interface ScenarioDef {
  id: string;
  label: string;
  group: string;
  /** Scenarios this one includes: ticking it counts as ticking them too. */
  grants: string[];
  about: ReactNode;
  yields: YieldDef[];
}

export interface RuleDef {
  id: string;
  label: string;
  /** Every one of these must be held (ticked or implied) for the rule to fire. */
  needs: string[];
  /** Scenarios the combination gives: "the custody key opens the set, which is a database". */
  grants: string[];
  about: ReactNode;
  yields: YieldDef[];
}

export interface PresetDef {
  label: string;
  ticks: string[];
}

export interface Model {
  kinds: DataKindDef[];
  scenarios: ScenarioDef[];
  rules: RuleDef[];
  presets: PresetDef[];
}

/** Where a verdict came from: a scenario on its own, or a rule about a combination. */
export interface Contribution {
  source: { type: "scenario" | "rule"; id: string; label: string };
  verdict: Verdict;
  reason: ReactNode;
}

export interface Cell {
  verdict: Verdict;
  /** Every contribution at the winning verdict, in page order. */
  because: Contribution[];
}

export interface Outcome {
  /** Ticked plus implied scenarios. */
  held: Set<string>;
  /** For each implied (not ticked) scenario, what implied it. */
  impliedBy: Map<string, string[]>;
  /** Rules whose needs are met, in page order. */
  fired: RuleDef[];
  /** One cell per kind of data. */
  cells: Record<string, Cell>;
}

/** The verdict and reasons one scenario or rule gives for one kind of data, if any. */
export function yieldFor(owner: { yields: YieldDef[] }, kind: string): YieldDef | undefined {
  return owner.yields.find((y) => y.rows.includes(kind));
}

/**
 * Combine a set of ticked scenarios into one verdict per kind of data. The result for a
 * kind is the strongest verdict any held scenario or fired rule gives it; a kind nothing
 * speaks to is out of reach.
 */
export function combine(model: Model, ticked: Iterable<string>): Outcome {
  const byId = new Map(model.scenarios.map((s) => [s.id, s]));
  const held = new Set<string>();
  const impliedBy = new Map<string, string[]>();
  const tickedSet = new Set(ticked);
  const fired: RuleDef[] = [];

  const hold = (id: string, by: string | null): boolean => {
    if (by && !tickedSet.has(id)) {
      const list = impliedBy.get(id) ?? [];
      if (!list.includes(by)) list.push(by);
      impliedBy.set(id, list);
    }
    if (held.has(id)) return false;
    held.add(id);
    return true;
  };

  // Close over grants until nothing changes: a scenario's grants, then rules that grant.
  const queue = [...tickedSet].filter((id) => byId.has(id));
  queue.forEach((id) => hold(id, null));
  let changed = true;
  while (changed) {
    changed = false;
    while (queue.length) {
      const id = queue.shift() as string;
      for (const g of byId.get(id)?.grants ?? []) {
        if (hold(g, byId.get(id)?.label ?? id)) {
          queue.push(g);
          changed = true;
        }
      }
    }
    for (const rule of model.rules) {
      if (fired.includes(rule) || !rule.needs.every((n) => held.has(n))) continue;
      fired.push(rule);
      changed = true;
      for (const g of rule.grants) {
        if (hold(g, rule.label)) queue.push(g);
      }
    }
  }
  fired.sort((a, b) => model.rules.indexOf(a) - model.rules.indexOf(b));

  const cells: Record<string, Cell> = {};
  for (const kind of model.kinds) {
    const all: Contribution[] = [];
    for (const s of model.scenarios) {
      if (!held.has(s.id)) continue;
      const y = yieldFor(s, kind.id);
      if (y) all.push({ source: { type: "scenario", id: s.id, label: s.label }, verdict: y.verdict, reason: y.reason });
    }
    for (const r of fired) {
      const y = yieldFor(r, kind.id);
      if (y) all.push({ source: { type: "rule", id: r.id, label: r.label }, verdict: y.verdict, reason: y.reason });
    }
    const top = all.reduce<Verdict>((v, c) => (VERDICT_RANK[c.verdict] > VERDICT_RANK[v] ? c.verdict : v), "none");
    cells[kind.id] = { verdict: top, because: all.filter((c) => c.verdict === top) };
  }
  return { held, impliedBy, fired, cells };
}

/**
 * Checks the page's data is complete and consistent, so a gap fails the build instead of
 * rendering an empty cell. A scenario with no grants must give a verdict for every kind
 * exactly once; one with grants may add to what it implies.
 */
export function validate(model: Model): void {
  const kindIds = new Set(model.kinds.map((k) => k.id));
  const scenarioIds = new Set(model.scenarios.map((s) => s.id));
  const problems: string[] = [];
  const checkYields = (where: string, yields: YieldDef[], complete: boolean) => {
    const seen = new Map<string, number>();
    for (const y of yields) {
      for (const r of y.rows) {
        if (!kindIds.has(r)) problems.push(`${where}: unknown data kind "${r}"`);
        seen.set(r, (seen.get(r) ?? 0) + 1);
      }
      if (!(y.verdict in VERDICT_RANK)) problems.push(`${where}: unknown verdict "${y.verdict}"`);
    }
    for (const [r, n] of seen) if (n > 1) problems.push(`${where}: "${r}" has ${n} verdicts`);
    if (complete) {
      for (const k of kindIds) if (!seen.has(k)) problems.push(`${where}: no verdict for "${k}"`);
    }
  };
  for (const s of model.scenarios) {
    for (const g of s.grants) if (!scenarioIds.has(g)) problems.push(`scenario ${s.id}: grants unknown "${g}"`);
    checkYields(`scenario ${s.id}`, s.yields, s.grants.length === 0);
  }
  for (const r of model.rules) {
    for (const n of [...r.needs, ...r.grants]) {
      if (!scenarioIds.has(n)) problems.push(`rule ${r.id}: unknown scenario "${n}"`);
    }
    checkYields(`rule ${r.id}`, r.yields, false);
  }
  for (const p of model.presets) {
    for (const t of p.ticks) if (!scenarioIds.has(t)) problems.push(`preset ${p.label}: unknown scenario "${t}"`);
  }
  if (problems.length) {
    throw new Error(`AttackerMatrix data is incomplete:\n  ${problems.join("\n  ")}`);
  }
}
