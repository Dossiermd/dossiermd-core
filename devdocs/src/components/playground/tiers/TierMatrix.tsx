/**
 * The whole Tier lab matrix as one plain table. Rendered on the server too (no BrowserOnly),
 * so the page carries every verdict without JavaScript and a screen reader can walk it by
 * row and column. The reasons are in the lab above it.
 */
import { EXITS, GROUPS, OPERATOR, STATE_KEYS, type Cite, type StateKey } from "./matrix";
import { CiteLink, VerdictBadge } from "./parts";
import styles from "./tiers.module.css";

const HEADINGS: Record<StateKey, string> = {
  meta: "Tier 0: type and dates",
  metaPrivate: "Tier 0 of a private record",
  content: "Tier 1: name and notes",
  contentPrivate: "Tier 2: name and notes, private",
};

export default function TierMatrix() {
  return (
    <div className={styles.scroller} role="region" aria-label="Tier matrix (scrolls sideways on narrow screens)" tabIndex={0}>
      <table className={styles.table}>
        <caption>
          What each way out does with each part of a medical record, with and without Keep private. Read from the code;
          the last column links to the lines that enforce it.
        </caption>
        <thead>
          <tr>
            <th scope="col">Way out</th>
            {STATE_KEYS.map((k) => (
              <th key={k} scope="col">
                {HEADINGS[k]}
              </th>
            ))}
            <th scope="col">Enforced in</th>
          </tr>
        </thead>
        {GROUPS.map((group) => (
          <tbody key={group.id}>
            <tr className={styles.groupRow}>
              <th scope="colgroup" colSpan={STATE_KEYS.length + 2}>
                {group.title}
              </th>
            </tr>
            {EXITS.filter((e) => e.group === group.id).map((exit) => (
              <tr key={exit.id}>
                <th scope="row">{exit.name}</th>
                {STATE_KEYS.map((k) => (
                  <td key={k} className={styles.cell}>
                    <VerdictBadge verdict={exit.cells[k].verdict} />
                  </td>
                ))}
                <Cites cites={exit.cites} />
              </tr>
            ))}
          </tbody>
        ))}
        <tbody>
          <tr className={styles.groupRow}>
            <th scope="colgroup" colSpan={STATE_KEYS.length + 2}>
              The limit under every way out
            </th>
          </tr>
          <tr>
            <th scope="row">The operator of the server</th>
            {STATE_KEYS.map((k) => (
              <td key={k} className={styles.cell}>
                <VerdictBadge verdict="operator" />
              </td>
            ))}
            <Cites cites={OPERATOR.cites} />
          </tr>
        </tbody>
      </table>
    </div>
  );
}

function Cites({ cites }: { cites: readonly Cite[] }) {
  return (
    <td className={styles.citeCell}>
      {cites.map((c) => (
        <CiteLink key={`${c.path}:${c.from}`} cite={c} />
      ))}
    </td>
  );
}
