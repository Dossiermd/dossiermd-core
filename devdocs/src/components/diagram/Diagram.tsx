import clsx from "clsx";
import { Children, isValidElement, useId, type ReactElement, type ReactNode } from "react";
import { SelectionProvider, firstPart, partIds, useSelection } from "./selection";
import tokens from "./tokens.module.css";
import styles from "./diagram.module.css";

/**
 * The plate every diagram sits on: a titled figure. It also owns the selection for any
 * selectable parts inside it (a `part` prop on a Node, Arrow or Step), and shows a
 * "Show all" toggle once the page is interactive.
 */
export function Diagram({
  title,
  caption,
  defaultPart,
  children,
}: {
  /** A short name, two to six words, shown as the figure's title. */
  title: string;
  /** One or two plain sentences under the title: what the diagram shows. */
  caption?: string;
  /** The part selected when the page loads. Defaults to the first part in the diagram. */
  defaultPart?: string;
  children: ReactNode;
}) {
  const idBase = `dg${useId().replace(/[^A-Za-z0-9]/g, "")}`;
  const initial = defaultPart ?? firstPart(children);
  return (
    <SelectionProvider idBase={idBase} initial={initial}>
      <figure
        className={clsx(tokens.tokens, styles.plate)}
        aria-labelledby={`${idBase}-title`}
        data-dm-diagram=""
      >
        <div className={styles.header}>
          <p className={styles.title} id={`${idBase}-title`}>
            {title}
          </p>
          <ShowAllToggle />
        </div>
        {caption && <p className={styles.caption}>{caption}</p>}
        {children}
      </figure>
    </SelectionProvider>
  );
}

function ShowAllToggle() {
  const sel = useSelection();
  if (!sel || !sel.hasParts || !sel.interactive) return null;
  return (
    <button
      type="button"
      className={styles.toggle}
      aria-pressed={sel.showAll}
      onClick={() => sel.setShowAll(!sel.showAll)}
    >
      {sel.showAll ? "Show one at a time" : "Show all"}
    </button>
  );
}

type DetailProps = {
  /** The part this text describes: the same name as the part's `part` prop. */
  part: string;
  /** The part's name as a heading, for example "PostgreSQL". */
  title: string;
  children: ReactNode;
};

/**
 * The text for one selectable part. Write it so it reads on its own: with scripting off,
 * in search results and in llms.txt, it is all a reader gets.
 */
export function Detail(_props: DetailProps): ReactElement | null {
  // Rendered by <Details>, which knows which part is current.
  return null;
}

/** The panel under a diagram that shows the selected part's <Detail>. */
export function Details({ children }: { children: ReactNode }) {
  const sel = useSelection();
  const items = Children.toArray(children).filter(
    (c): c is ReactElement<DetailProps> => isValidElement(c) && c.type === Detail,
  );
  const showAll = !sel || sel.showAll;
  return (
    <div className={clsx(styles.details, showAll && styles.all)}>
      {items.map((item) => {
        const { part, title, children: body } = item.props;
        const ids = sel ? partIds(sel.idBase, part) : null;
        const current = !sel || sel.selected === part;
        return (
          <div
            key={part}
            id={ids?.detail}
            className={clsx(styles.detail, current && styles.current)}
          >
            <p className={styles.detailTitle}>{title}</p>
            <div className={styles.detailBody}>{body}</div>
          </div>
        );
      })}
    </div>
  );
}

/**
 * A list of labelled facts. Write an ordinary Markdown list inside it, each item starting
 * with its label in bold: `- **Plaintext:** the value, in memory.` It renders as a
 * two-column list; in llms.txt and with styles off it stays a readable list.
 */
export function Facts({ children }: { children: ReactNode }) {
  return <div className={styles.facts}>{children}</div>;
}
