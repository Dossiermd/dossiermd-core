// The MDX authoring components. Each renders nothing on its own: <AttackerMatrix> reads their
// props and children and draws the matrix and its text. Their Markdown children are the
// reasons, so `gh:` links work and are checked, and the text reaches llms.txt.
import { Children, isValidElement, type ReactElement, type ReactNode } from "react";
import type { DataKindDef, Model, PresetDef, RuleDef, ScenarioDef, Tier, Verdict, YieldDef } from "./model";

const words = (s: string | undefined) => (s ?? "").split(/\s+/).filter(Boolean);

type DataKindProps = {
  id: string;
  /** A column heading of one or two short words. */
  short: string;
  label: string;
  tier?: Tier;
  /** What this data is and where it lives, in Markdown. */
  children: ReactNode;
};
/** One kind of data: a column of the matrix. */
export function DataKind(_props: DataKindProps): ReactElement | null {
  return null;
}

type YieldProps = {
  /** Space-separated data kind ids this verdict covers. */
  rows: string;
  verdict: Verdict;
  /** Why, in one or two sentences of Markdown, naming the data in the first sentence. */
  children: ReactNode;
};
/** A verdict for one or more kinds of data, with its reason. Inside a Scenario or a Rule. */
export function Yield(_props: YieldProps): ReactElement | null {
  return null;
}

type ScenarioProps = {
  id: string;
  /** The tick's label: a short noun phrase. */
  label: string;
  /** One of the groups in GROUPS. */
  group: string;
  /** Space-separated ids of scenarios this one includes. */
  grants?: string;
  /** A paragraph saying what this compromise is, then one Yield per verdict. */
  children: ReactNode;
};
/** One compromise a reader can tick, and what it yields on its own. */
export function Scenario(_props: ScenarioProps): ReactElement | null {
  return null;
}

type RuleProps = {
  id: string;
  label: string;
  /** Space-separated scenario ids that must all be held. */
  needs: string;
  /** Space-separated scenario ids the combination gives. */
  grants?: string;
  children: ReactNode;
};
/** What two or more compromises yield together beyond each alone. */
export function Rule(_props: RuleProps): ReactElement | null {
  return null;
}

type PresetProps = { label: string; ticks: string };
/** A button that ticks a common combination. */
export function Preset(_props: PresetProps): ReactElement | null {
  return null;
}

/** The groups the ticks are shown in, in order. */
export const GROUPS: { id: string; label: string }[] = [
  { id: "copies", label: "Files that left the server" },
  { id: "secrets", label: "Keys and secrets" },
  { id: "server", label: "The server" },
  { id: "operators", label: "Operator console" },
  { id: "people", label: "Accounts, phones and links" },
];

function split(children: ReactNode): { about: ReactNode[]; yields: YieldDef[] } {
  const about: ReactNode[] = [];
  const yields: YieldDef[] = [];
  Children.toArray(children).forEach((c) => {
    if (isValidElement(c) && c.type === Yield) {
      const p = c.props as YieldProps;
      yields.push({ rows: words(p.rows), verdict: p.verdict, reason: p.children });
    } else if (typeof c !== "string" || c.trim()) {
      about.push(c);
    }
  });
  return { about, yields };
}

/** Reads the authoring components among `children` into the model. */
export function readModel(children: ReactNode): Model {
  const model: Model = { kinds: [], scenarios: [], rules: [], presets: [] };
  Children.toArray(children).forEach((c) => {
    if (!isValidElement(c)) return;
    if (c.type === DataKind) {
      const p = c.props as DataKindProps;
      const kind: DataKindDef = { id: p.id, short: p.short, label: p.label, tier: p.tier, about: p.children };
      model.kinds.push(kind);
    } else if (c.type === Scenario) {
      const p = c.props as ScenarioProps;
      const { about, yields } = split(p.children);
      const s: ScenarioDef = { id: p.id, label: p.label, group: p.group, grants: words(p.grants), about, yields };
      model.scenarios.push(s);
    } else if (c.type === Rule) {
      const p = c.props as RuleProps;
      const { about, yields } = split(p.children);
      const r: RuleDef = { id: p.id, label: p.label, needs: words(p.needs), grants: words(p.grants), about, yields };
      model.rules.push(r);
    } else if (c.type === Preset) {
      const p = c.props as PresetProps;
      const preset: PresetDef = { label: p.label, ticks: words(p.ticks) };
      model.presets.push(preset);
    }
  });
  const groups = new Set(GROUPS.map((g) => g.id));
  const lost = model.scenarios.filter((s) => !groups.has(s.group)).map((s) => `${s.id} (${s.group})`);
  if (lost.length) throw new Error(`AttackerMatrix: unknown group for ${lost.join(", ")}`);
  return model;
}
