// The selection model shared by every interactive diagram: one part is selected at a
// time, its detail text is shown, and "Show all" lists every part's detail at once.
//
// Server rendering and no-JS: the first part (or `defaultPart`) is the selected one, and
// every part renders as plain text, not a button. The CSS hides the other details only
// under `@media (scripting: enabled)`, so with scripting off the page shows all of them.
// After hydration (useIsBrowser) the parts become buttons.
import {
  createContext,
  isValidElement,
  useCallback,
  useContext,
  useMemo,
  useState,
  type KeyboardEvent,
  type ReactNode,
} from "react";
import useIsBrowser from "@docusaurus/useIsBrowser";

export interface Selection {
  /** A prefix for element ids, unique to this diagram. */
  idBase: string;
  /** True once the page has hydrated; parts are buttons only then. */
  interactive: boolean;
  selected: string | null;
  select: (part: string) => void;
  showAll: boolean;
  setShowAll: (value: boolean) => void;
  /** True if this diagram has at least one selectable part. */
  hasParts: boolean;
}

const SelectionContext = createContext<Selection | null>(null);

export function useSelection(): Selection | null {
  return useContext(SelectionContext);
}

/** Ids derived from a part name, so a part and its detail point at each other. */
export function partIds(idBase: string, part: string) {
  const safe = part.replace(/[^A-Za-z0-9_-]/g, "-");
  return { button: `${idBase}-part-${safe}`, detail: `${idBase}-detail-${safe}` };
}

/** Depth-first: the first `part` prop in the element tree, in document order. */
export function firstPart(children: ReactNode): string | null {
  let found: string | null = null;
  const visit = (node: ReactNode): void => {
    if (found !== null || node === null || node === undefined || typeof node === "boolean") return;
    if (Array.isArray(node)) {
      node.forEach(visit);
      return;
    }
    if (!isValidElement(node)) return;
    const props = node.props as { part?: unknown; children?: ReactNode };
    if (typeof props.part === "string" && props.part) {
      found = props.part;
      return;
    }
    visit(props.children);
  };
  visit(children);
  return found;
}

export function SelectionProvider({
  idBase,
  initial,
  children,
}: {
  idBase: string;
  initial: string | null;
  children: ReactNode;
}) {
  const interactive = useIsBrowser();
  const [selected, setSelected] = useState<string | null>(initial);
  const [showAll, setShowAll] = useState(false);
  const select = useCallback((part: string) => setSelected(part), []);
  const value = useMemo(
    () => ({
      idBase,
      interactive,
      selected,
      select,
      showAll,
      setShowAll,
      hasParts: initial !== null,
    }),
    [idBase, interactive, selected, select, showAll, initial],
  );
  return <SelectionContext.Provider value={value}>{children}</SelectionContext.Provider>;
}

/**
 * Arrow keys move between the parts of one diagram, in document order, and select the
 * part they land on; Home and End go to the first and last. Tab still moves through the
 * parts one by one, so the arrows are a convenience, not the only way.
 */
export function onPartKeyDown(event: KeyboardEvent<HTMLElement>) {
  const keys = ["ArrowRight", "ArrowDown", "ArrowLeft", "ArrowUp", "Home", "End"];
  if (!keys.includes(event.key)) return;
  const root = event.currentTarget.closest("[data-dm-diagram]");
  if (!root) return;
  const parts = Array.from(root.querySelectorAll<HTMLElement>("button[data-dm-part]"));
  const at = parts.indexOf(event.currentTarget);
  if (at < 0) return;
  let next = at;
  if (event.key === "Home") next = 0;
  else if (event.key === "End") next = parts.length - 1;
  else if (event.key === "ArrowRight" || event.key === "ArrowDown") next = (at + 1) % parts.length;
  else next = (at - 1 + parts.length) % parts.length;
  event.preventDefault();
  parts[next].focus();
  parts[next].click();
}
