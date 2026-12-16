import clsx from "clsx";
import { useCallback, useId, useMemo, useState, type KeyboardEvent, type ReactNode } from "react";
import useIsBrowser from "@docusaurus/useIsBrowser";
import { Diagram, Legend } from "@site/src/components/diagram";
import tokens from "@site/src/components/diagram/tokens.module.css";
import {
  combine,
  validate,
  VERDICT_MEANS,
  VERDICT_WORD,
  VERDICTS,
  type Cell,
  type Contribution,
  type DataKindDef,
  type Model,
  type Outcome,
  type RuleDef,
  type ScenarioDef,
} from "./model";
import { GROUPS, readModel } from "./parts";
import { Mark } from "./Mark";
import styles from "./attacker.module.css";

/**
 * "What does an attacker get?": tick what is compromised, read what becomes readable.
 * The children are the page's data: <DataKind>, <Scenario> (each with <Yield>s), <Rule>
 * and <Preset>, in Markdown. See model.ts for how ticks combine.
 */
export function AttackerMatrix({
  title,
  caption,
  defaultTicks = "",
  children,
}: {
  title: string;
  caption?: string;
  /** Space-separated scenario ids ticked when the page loads. */
  defaultTicks?: string;
  children: ReactNode;
}) {
  const model = useMemo(() => {
    const m = readModel(children);
    validate(m);
    return m;
  }, [children]);
  return (
    <Diagram title={title} caption={caption}>
      <Matrix model={model} defaultTicks={defaultTicks.split(/\s+/).filter(Boolean)} />
    </Diagram>
  );
}

type Key = string; // "s:<id>|<kind>", "r:<id>|<kind>", "together|<kind>" or "k:<kind>"

const sameSet = (a: Set<string>, b: string[]) => a.size === b.length && b.every((x) => a.has(x));

function Matrix({ model, defaultTicks }: { model: Model; defaultTicks: string[] }) {
  const interactive = useIsBrowser();
  const idBase = `am${useId().replace(/[^A-Za-z0-9]/g, "")}`;
  const panelId = `${idBase}-panel`;
  const [ticks, setTicks] = useState<Set<string>>(() => new Set(defaultTicks));
  const [selected, setSelected] = useState<Key>(`together|${model.kinds[1]?.id ?? model.kinds[0].id}`);
  const [showText, setShowText] = useState(false);

  const alone = useMemo(() => new Map(model.scenarios.map((s) => [s.id, combine(model, [s.id])])), [model]);
  const outcome = useMemo(() => combine(model, ticks), [model, ticks]);
  const ruleRows = outcome.fired.filter((r) => r.yields.length > 0);
  const notes = outcome.fired.filter((r) => r.yields.length === 0 && r.grants.length === 0);

  // A selected rule row can disappear when a tick is cleared: fall back to the result.
  const rowOf = (k: Key) => k.split("|")[0];
  const kindOf = (k: Key) => k.split("|")[1] ?? k.slice(2);
  const current =
    selected.startsWith("r:") && !ruleRows.some((r) => `r:${r.id}` === rowOf(selected))
      ? `together|${kindOf(selected)}`
      : selected;

  const toggle = useCallback((id: string) => {
    setTicks((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }, []);

  const onGridKey = (event: KeyboardEvent<HTMLTableElement>) => {
    const keys = ["ArrowRight", "ArrowLeft", "ArrowDown", "ArrowUp", "Home", "End"];
    if (!keys.includes(event.key)) return;
    const target = event.target as HTMLElement;
    if (!target.matches("button[data-cell]")) return;
    const cells = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>("button[data-cell]"));
    const rows: HTMLButtonElement[][] = [];
    cells.forEach((b) => {
      const r = Number(b.dataset.ri);
      (rows[r] ??= []).push(b);
    });
    const dense = rows.filter(Boolean);
    const col = (b: HTMLButtonElement) => Number(b.dataset.ci);
    const ri = dense.findIndex((row) => row.includes(target as HTMLButtonElement));
    const here = dense[ri].indexOf(target as HTMLButtonElement);
    let next: HTMLButtonElement;
    if (event.key === "ArrowRight") next = dense[ri][Math.min(here + 1, dense[ri].length - 1)];
    else if (event.key === "ArrowLeft") next = dense[ri][Math.max(here - 1, 0)];
    else if (event.key === "Home") next = event.ctrlKey ? dense[0][0] : dense[ri][0];
    else if (event.key === "End") {
      const row = event.ctrlKey ? dense[dense.length - 1] : dense[ri];
      next = row[row.length - 1];
    } else {
      // Up and down keep the column; a row with no cell in it (a combination that does not
      // change that kind of data) gives the nearest column.
      const r = event.key === "ArrowDown" ? Math.min(ri + 1, dense.length - 1) : Math.max(ri - 1, 0);
      const want = col(target as HTMLButtonElement);
      next = dense[r].reduce((best, b) => (Math.abs(col(b) - want) < Math.abs(col(best) - want) ? b : best));
    }
    event.preventDefault();
    next.focus();
    next.click();
  };

  // Rows in the order they are drawn, so arrow keys can walk them.
  let rowIndex = 0;
  const cellButton = (key: Key, cell: Cell, kind: DataKindDef, ri: number, rowName: string) => {
    const isCurrent = current === key;
    const mark = <Mark verdict={cell.verdict} tier={kind.tier} word="short" />;
    if (!interactive) return <span className={styles.cellStatic}>{mark}</span>;
    return (
      <button
        type="button"
        className={clsx(styles.cell, isCurrent && styles.cellCurrent)}
        data-cell=""
        data-ri={ri}
        data-ci={model.kinds.indexOf(kind)}
        tabIndex={isCurrent || (current.startsWith("k:") && key === `together|${kind.id}`) ? 0 : -1}
        aria-controls={panelId}
        aria-expanded={isCurrent}
        aria-label={`${rowName}, ${kind.label}: ${VERDICT_WORD[cell.verdict]}`}
        onClick={() => setSelected(key)}
      >
        {mark}
      </button>
    );
  };

  const scenarioRow = (s: ScenarioDef) => {
    const ri = rowIndex++;
    const ticked = ticks.has(s.id);
    const implied = !ticked && outcome.held.has(s.id);
    const cells = alone.get(s.id) as Outcome;
    const inputId = `${idBase}-tick-${s.id}`;
    return (
      <tr key={s.id} className={clsx(outcome.held.has(s.id) && styles.rowHeld)}>
        <th scope="row" className={styles.rowHead}>
          {interactive ? (
            <span className={styles.tick}>
              <input
                id={inputId}
                type="checkbox"
                checked={ticked || implied}
                disabled={implied}
                onChange={() => toggle(s.id)}
                aria-describedby={implied ? `${inputId}-via` : undefined}
              />
              <label htmlFor={inputId}>
                {s.label}
                {implied && (
                  <span id={`${inputId}-via`} className={styles.via}>
                    included by {outcome.impliedBy.get(s.id)?.join(", ")}
                  </span>
                )}
              </label>
            </span>
          ) : (
            <span className={styles.rowLabel}>{s.label}</span>
          )}
        </th>
        {model.kinds.map((k) => (
          <td key={k.id}>{cellButton(`s:${s.id}|${k.id}`, cells.cells[k.id], k, ri, s.label)}</td>
        ))}
      </tr>
    );
  };

  const ruleRow = (r: RuleDef) => {
    const ri = rowIndex++;
    return (
      <tr key={r.id} className={styles.ruleRow}>
        <th scope="row" className={styles.rowHead}>
          <span className={styles.rowLabel}>
            <span className={styles.plus} aria-hidden="true">
              +
            </span>
            {r.label}
          </span>
        </th>
        {model.kinds.map((k) => {
          const y = r.yields.find((x) => x.rows.includes(k.id));
          return (
            <td key={k.id}>
              {y ? (
                cellButton(`r:${r.id}|${k.id}`, { verdict: y.verdict, because: [] }, k, ri, r.label)
              ) : (
                <span className={styles.cellEmpty}>
                  <span className={styles.srOnly}>no change</span>
                </span>
              )}
            </td>
          );
        })}
      </tr>
    );
  };

  const kindHead = (k: DataKindDef) => {
    const key = `k:${k.id}`;
    const inner = (
      <>
        {k.tier !== undefined ? (
          <span className={clsx(styles.tierTag, [styles.t0, styles.t1, styles.t2][k.tier])} aria-hidden="true">
            {k.tier}
          </span>
        ) : (
          <span className={clsx(styles.tierTag, styles.tagSpace)} aria-hidden="true" />
        )}
        <span className={styles.colWord}>{k.short}</span>
      </>
    );
    return (
      <th key={k.id} scope="col" className={styles.colHead}>
        {interactive ? (
          <button
            type="button"
            className={clsx(styles.colButton, current === key && styles.colCurrent)}
            aria-controls={panelId}
            aria-expanded={current === key}
            aria-label={k.label}
            onClick={() => setSelected(key)}
          >
            {inner}
          </button>
        ) : (
          <span className={styles.colButton} title={k.label}>
            {inner}
          </span>
        )}
      </th>
    );
  };

  const summary = model.kinds
    .map((k) => `${k.label}: ${VERDICT_WORD[outcome.cells[k.id].verdict].toLowerCase()}`)
    .join("; ");

  return (
    <div className={clsx(tokens.tokens, styles.root)}>
      {interactive && (
        <div className={styles.controls}>
          <span className={styles.controlsLabel} id={`${idBase}-presets`}>
            Common cases
          </span>
          <div className={styles.presets} role="group" aria-labelledby={`${idBase}-presets`}>
            {model.presets.map((p) => (
              <button
                key={p.label}
                type="button"
                className={styles.preset}
                aria-pressed={sameSet(ticks, p.ticks)}
                onClick={() => setTicks(new Set(p.ticks))}
              >
                {p.label}
              </button>
            ))}
            <button
              type="button"
              className={clsx(styles.preset, styles.clear)}
              disabled={ticks.size === 0}
              onClick={() => setTicks(new Set())}
            >
              Clear
            </button>
          </div>
        </div>
      )}

      <div className={styles.scroller}>
        <table className={styles.grid} onKeyDown={interactive ? onGridKey : undefined}>
          <caption className={styles.srOnly}>
            What each compromise yields on its own, one row per compromise and one column per kind of data.
            {interactive &&
              " Tick a row to add it to the result in the last row. Select a cell to read why; the arrow keys move between cells."}
          </caption>
          <colgroup>
            <col className={styles.colLabel} />
            {model.kinds.map((k) => (
              <col key={k.id} />
            ))}
          </colgroup>
          <thead>
            <tr>
              <td className={styles.corner}>
                <span className={styles.cornerText}>{interactive ? "Tick what is compromised" : "Compromise"}</span>
              </td>
              {model.kinds.map(kindHead)}
            </tr>
          </thead>
          {GROUPS.map((g) => {
            const members = model.scenarios.filter((s) => s.group === g.id);
            if (!members.length) return null;
            return (
              <tbody key={g.id}>
                <tr className={styles.groupRow}>
                  <th scope="rowgroup" colSpan={model.kinds.length + 1}>
                    {g.label}
                  </th>
                </tr>
                {members.map(scenarioRow)}
              </tbody>
            );
          })}
          {interactive && ruleRows.length > 0 && (
            <tbody>
              <tr className={styles.groupRow}>
                <th scope="rowgroup" colSpan={model.kinds.length + 1}>
                  Added by the combination
                </th>
              </tr>
              {ruleRows.map(ruleRow)}
            </tbody>
          )}
          {interactive && (
            <tfoot>
              <tr className={styles.togetherRow}>
                <th scope="row" className={styles.rowHead}>
                  <span className={styles.rowLabel}>
                    Together
                    <span className={styles.via}>
                      {ticks.size === 0
                        ? "nothing ticked"
                        : `${outcome.held.size} compromise${outcome.held.size === 1 ? "" : "s"}`}
                    </span>
                  </span>
                </th>
                {(() => {
                  const ri = rowIndex++;
                  return model.kinds.map((k) => (
                    <td key={k.id}>{cellButton(`together|${k.id}`, outcome.cells[k.id], k, ri, "Together")}</td>
                  ));
                })()}
              </tr>
            </tfoot>
          )}
        </table>
      </div>

      {interactive && (
        <>
          <p className={styles.srOnly} aria-live="polite">
            {ticks.size === 0 ? "Nothing ticked." : `Together: ${summary}.`}
          </p>
          {notes.length > 0 && (
            <div className={styles.notes}>
              {notes.map((n) => (
                <div key={n.id} className={styles.note}>
                  <p className={styles.noteTitle}>{n.label}</p>
                  <div className={styles.prose}>{n.about}</div>
                </div>
              ))}
            </div>
          )}
          <div id={panelId} className={styles.panel}>
            <Detail model={model} keyName={current} outcome={outcome} alone={alone} ticked={ticks.size} />
          </div>
        </>
      )}

      <VerdictKey />
      <Legend only={["tier0", "tier1", "tier2"]} />

      <div className={clsx(styles.text, (showText || !interactive) && styles.textOpen)}>
        {interactive && (
          <button
            type="button"
            className={styles.textToggle}
            aria-expanded={showText}
            aria-controls={`${idBase}-text`}
            onClick={() => setShowText((v) => !v)}
          >
            {showText ? "Hide the text version" : "Read every verdict as text"}
          </button>
        )}
        <div id={`${idBase}-text`} className={styles.textBody}>
          <AllText model={model} alone={alone} />
        </div>
      </div>
    </div>
  );
}

function VerdictKey() {
  return (
    <div className={styles.key}>
      <span className={styles.keyTitle} aria-hidden="true">
        Verdicts
      </span>
      <ul className={styles.keyList} aria-label="What the verdicts mean">
        {VERDICTS.map((v) => (
          <li key={v}>
            <Mark verdict={v} tier={1} word="none" spoken={false} />
            <span>
              <strong>{VERDICT_WORD[v]}</strong>: {VERDICT_MEANS[v]}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** The reasons behind one cell, each named by where it came from when that is not obvious. */
function Because({ cell, own }: { cell: Cell; own?: string }) {
  return (
    <>
      {cell.because.map((c: Contribution) => (
        <div key={`${c.source.type}:${c.source.id}`} className={styles.because}>
          {c.source.id !== own && (
            <p className={styles.from}>
              {c.source.type === "rule" ? "Combination: " : "From "}
              {c.source.label}
            </p>
          )}
          <div className={styles.prose}>{c.reason}</div>
        </div>
      ))}
      {cell.because.length === 0 && (
        <div className={styles.prose}>
          <p>Nothing ticked reaches this data.</p>
        </div>
      )}
    </>
  );
}

function Detail({
  model,
  keyName,
  outcome,
  alone,
  ticked,
}: {
  model: Model;
  keyName: Key;
  outcome: Outcome;
  alone: Map<string, Outcome>;
  ticked: number;
}) {
  if (keyName.startsWith("k:")) {
    const kind = model.kinds.find((k) => k.id === keyName.slice(2)) as DataKindDef;
    return (
      <div className={styles.detail} key={keyName}>
        <p className={styles.eyebrow}>Kind of data</p>
        <p className={styles.detailTitle}>{kind.label}</p>
        <div className={styles.prose}>{kind.about}</div>
      </div>
    );
  }
  const [row, kindId] = keyName.split("|");
  const kind = model.kinds.find((k) => k.id === kindId) as DataKindDef;
  if (row === "together") {
    const cell = outcome.cells[kindId];
    return (
      <div className={styles.detail} key={keyName}>
        <p className={styles.eyebrow}>{ticked === 0 ? "Nothing ticked" : "Everything ticked, together"}</p>
        <p className={styles.detailTitle}>
          {kind.label} <Mark verdict={cell.verdict} tier={kind.tier} />
        </p>
        <Because cell={cell} />
      </div>
    );
  }
  if (row.startsWith("r:")) {
    const rule = model.rules.find((r) => r.id === row.slice(2)) as RuleDef;
    const y = rule.yields.find((x) => x.rows.includes(kindId));
    return (
      <div className={styles.detail} key={keyName}>
        <p className={styles.eyebrow}>Combination: {rule.label}</p>
        <p className={styles.detailTitle}>
          {kind.label} {y && <Mark verdict={y.verdict} tier={kind.tier} />}
        </p>
        <div className={styles.prose}>{y?.reason}</div>
        <div className={clsx(styles.prose, styles.context)}>{rule.about}</div>
      </div>
    );
  }
  const scenario = model.scenarios.find((s) => s.id === row.slice(2)) as ScenarioDef;
  const cell = (alone.get(scenario.id) as Outcome).cells[kindId];
  return (
    <div className={styles.detail} key={keyName}>
      <p className={styles.eyebrow}>{scenario.label}, on its own</p>
      <p className={styles.detailTitle}>
        {kind.label} <Mark verdict={cell.verdict} tier={kind.tier} />
      </p>
      <Because cell={cell} own={scenario.id} />
      <div className={clsx(styles.prose, styles.context)}>{scenario.about}</div>
    </div>
  );
}

/** Every scenario and combination, every verdict and reason, as plain text. */
function AllText({ model, alone }: { model: Model; alone: Map<string, Outcome> }) {
  // Kinds that share a verdict and the same reasons are one row, so a reason that covers
  // several kinds of data is read once.
  const sameBecause = (a: Cell, b: Cell) =>
    a.verdict === b.verdict &&
    a.because.length === b.because.length &&
    a.because.every((c, i) => c.source.id === b.because[i].source.id && c.reason === b.because[i].reason);
  const table = (rows: { kind: DataKindDef; cell: Cell }[], own?: string) => {
    const groups: { kinds: DataKindDef[]; cell: Cell }[] = [];
    rows.forEach(({ kind, cell }) => {
      const g = groups.find((x) => sameBecause(x.cell, cell));
      if (g) g.kinds.push(kind);
      else groups.push({ kinds: [kind], cell });
    });
    return (
    <table className={styles.textTable}>
      <thead>
        <tr>
          <th scope="col">Data</th>
          <th scope="col">Verdict</th>
          <th scope="col">Why</th>
        </tr>
      </thead>
      <tbody>
        {groups.map(({ kinds, cell }) => (
          <tr key={kinds[0].id}>
            <th scope="row">{kinds.map((k) => k.label).join(", ")}</th>
            <td>
              <Mark verdict={cell.verdict} tier={kinds.every((k) => k.tier === kinds[0].tier) ? kinds[0].tier : undefined} />
            </td>
            <td>
              <Because cell={cell} own={own} />
            </td>
          </tr>
        ))}
      </tbody>
    </table>
    );
  };
  const label =(id: string) => model.scenarios.find((s) => s.id === id)?.label ?? id;
  return (
    <>
      <h3 className={styles.textHeading}>The kinds of data</h3>
      <dl className={styles.kinds}>
        {model.kinds.map((k) => (
          <div key={k.id}>
            <dt>{k.label}</dt>
            <dd className={styles.prose}>{k.about}</dd>
          </div>
        ))}
      </dl>
      {GROUPS.map((g) => {
        const members = model.scenarios.filter((s) => s.group === g.id);
        if (!members.length) return null;
        return (
          <section key={g.id}>
            <h3 className={styles.textHeading}>{g.label}</h3>
            {members.map((s) => {
              const out = alone.get(s.id) as Outcome;
              return (
                <section key={s.id} className={styles.textScenario}>
                  <h4 className={styles.textName}>{s.label}</h4>
                  <div className={styles.prose}>{s.about}</div>
                  {table(
                    model.kinds.map((k) => ({ kind: k, cell: out.cells[k.id] })),
                    s.id,
                  )}
                </section>
              );
            })}
          </section>
        );
      })}
      <section>
        <h3 className={styles.textHeading}>Combinations</h3>
        {model.rules.map((r) => (
          <section key={r.id} className={styles.textScenario}>
            <h4 className={styles.textName}>{r.label}</h4>
            <p className={styles.needs}>
              Applies when all of these are held: {r.needs.map(label).join(", ")}.
              {r.grants.length > 0 && ` Counts as: ${r.grants.map(label).join(", ")}.`}
            </p>
            <div className={styles.prose}>{r.about}</div>
            {r.yields.length > 0 &&
              table(
                model.kinds
                  .filter((k) => r.yields.some((y) => y.rows.includes(k.id)))
                  .map((k) => {
                    const y = r.yields.find((x) => x.rows.includes(k.id));
                    return {
                      kind: k,
                      cell: {
                        verdict: y!.verdict,
                        because: [{ source: { type: "rule", id: r.id, label: r.label }, verdict: y!.verdict, reason: y!.reason }],
                      } as Cell,
                    };
                  }),
                r.id,
              )}
          </section>
        ))}
      </section>
    </>
  );
}
