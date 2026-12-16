// Exploded views of the files DossierMD writes: a container file opened up into its
// entries, drawn as a tree. Built on the diagram language (src/components/diagram):
// every entry is a diagram <Node>, so selection, keyboard handling, chips, tokens and
// the no-script fallback all come from there. This file only adds the tree layout, the
// "Key" line on each entry and the side-by-side detail panel.
import clsx from "clsx";
import { Children, isValidElement, type ReactElement, type ReactNode } from "react";
import { Node } from "@site/src/components/diagram";
import styles from "./anatomy.module.css";

type EntryLike = ReactElement<{ children?: ReactNode }>;

function isBranch(child: ReactNode): child is EntryLike {
  return isValidElement(child) && (child.type === Entry || child.type === Folder);
}

/** Children split into chips (shown inside the node) and nested entries (drawn below). */
function split(children: ReactNode) {
  const chips: ReactNode[] = [];
  const branches: EntryLike[] = [];
  Children.toArray(children).forEach((child) => {
    if (isBranch(child)) branches.push(child);
    else if (typeof child !== "string" || child.trim()) chips.push(child);
  });
  return { chips, branches };
}

function KeyLine({ label, value, own = false }: { label: string; value: string; own?: boolean }) {
  return (
    <span className={clsx(styles.keyLine, own && styles.keyOwnLine)}>
      <span className={styles.keyLabel}>{label}</span>
      <span className={styles.srOnly}>: </span>
      <span>{value}</span>
    </span>
  );
}

function Branch({ items }: { items: EntryLike[] }) {
  if (!items.length) return null;
  return (
    <ul className={styles.branch} role="list">
      {items}
    </ul>
  );
}

/**
 * The layout of one anatomy diagram: the tree, then (beside it on a wide plate, under it
 * on a narrow one) whatever follows it, normally the diagram's <Details>.
 */
export function Anatomy({ children }: { children: ReactNode }) {
  const items = Children.toArray(children).filter(isValidElement);
  const [tree, ...side] = items;
  return (
    <div className={styles.anatomy}>
      <div className={styles.treeCol}>{tree}</div>
      {side.length > 0 && <div className={styles.sideCol}>{side}</div>}
    </div>
  );
}

/**
 * The container file itself, at the root of the tree. `opens` says what a reader needs to
 * read its contents ("the family's recovery phrase", "nothing"). Chips summarise what is
 * inside; nested <Entry> and <Folder> elements are its members.
 */
export function FileRoot({
  part,
  name,
  sub,
  opens,
  children,
}: {
  part: string;
  name: string;
  sub?: string;
  opens: string;
  children?: ReactNode;
}) {
  const { chips, branches } = split(children);
  return (
    <div className={styles.root}>
      <div className={styles.rootCard}>
        <Node shape="file" focus label={name} sub={sub} part={part}>
          {chips}
          <KeyLine label="Opens with" value={opens} own />
        </Node>
      </div>
      <Branch items={branches} />
    </div>
  );
}

/**
 * One member of the file (or one part of a member, when nested). `path` is its name in
 * the file; `keyName` names the key that protects it, or "none". `many` draws it as a
 * stack: one such member per document, person or dataset.
 */
export function Entry({
  part,
  path,
  sub,
  keyName,
  shape = "file",
  many = false,
  children,
}: {
  part: string;
  path: string;
  sub?: string;
  keyName: string;
  shape?: "file" | "key" | "store";
  many?: boolean;
  children?: ReactNode;
}) {
  const { chips, branches } = split(children);
  return (
    <li className={styles.entry}>
      <div className={clsx(styles.card, many && styles.many)}>
        <Node shape={shape} label={path} sub={sub} part={part}>
          {chips}
          <KeyLine label="Key" value={keyName} />
        </Node>
      </div>
      <Branch items={branches} />
    </li>
  );
}

/** A folder: a heading in the tree, not selectable itself; its members are. */
export function Folder({
  path,
  sub,
  children,
}: {
  path: string;
  sub?: string;
  children: ReactNode;
}) {
  const { branches } = split(children);
  return (
    <li className={styles.entry}>
      <div className={styles.folder}>
        <span className={styles.folderGlyph} aria-hidden="true">
          <svg
            width="18"
            height="18"
            viewBox="0 0 16 16"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.5"
            strokeLinecap="round"
            strokeLinejoin="round"
            focusable="false"
          >
            <path d="M1.75 4.25c0-.7.55-1.25 1.25-1.25h3l1.5 1.75h5.5c.7 0 1.25.55 1.25 1.25v6.25c0 .7-.55 1.25-1.25 1.25H3c-.7 0-1.25-.55-1.25-1.25z" />
          </svg>
        </span>
        <span className={styles.folderText}>
          <span className={styles.folderPath}>
            {path}
            <span className={styles.srOnly}> (folder)</span>
          </span>
          {sub && <span className={styles.folderSub}>{sub}</span>}
        </span>
      </div>
      <Branch items={branches} />
    </li>
  );
}
