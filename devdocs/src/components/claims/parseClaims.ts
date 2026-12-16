import { Children, isValidElement, type ReactElement, type ReactNode } from "react";

/**
 * Reads the claims out of the Markdown that <ClaimsExplorer> wraps. The page's tables are the
 * only place a claim is written; this turns the elements MDX made from them into rows the
 * explorer can filter, without a second copy of the content.
 *
 * Expected shape, one block per area: a level-two heading, then a table whose columns are
 * Claim | Explained in | Code | Pinned by. A "Pinned by" cell that starts with "None found"
 * marks a claim that no test pins.
 */

export type ClaimStatus = "pinned" | "unpinned";

export interface Claim {
  /** Anchor id, from the claim's text: "claim-a-read-lease-cannot-encrypt". */
  id: string;
  areaId: string;
  /** The cells as MDX rendered them (links and inline code intact). */
  cells: ReactNode[];
  status: ClaimStatus;
  /** Lower-case text of the area and every cell, for the search box. */
  haystack: string;
}

export interface Area {
  id: string;
  title: string;
  /** The original heading element, rendered as written (id, anchor link, contents entry). */
  heading: ReactElement;
  /** Anything else in the block (a paragraph between heading and table), rendered as is. */
  extra: ReactNode[];
  columns: string[];
  claims: Claim[];
}

type Props = { children?: ReactNode; id?: string };

const propsOf = (el: ReactElement): Props => el.props as Props;

/** The visible text of a rendered Markdown fragment. */
export function textOf(node: ReactNode): string {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textOf).join("");
  if (isValidElement(node)) return textOf(propsOf(node).children);
  return "";
}

const elements = (node: ReactNode): ReactElement[] => Children.toArray(node).filter(isValidElement);
const byType = (node: ReactNode, type: string) => elements(node).filter((el) => el.type === type);

function slug(text: string): string {
  const words = text
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, " ")
    .trim()
    .split(" ");
  let out = "";
  for (const word of words) {
    if (out && out.length + word.length + 1 > 60) break;
    out = out ? `${out}-${word}` : word;
  }
  return `claim-${out}`;
}

export function parseClaims(children: ReactNode): Area[] {
  const areas: Area[] = [];
  const used = new Set<string>();

  for (const el of elements(children)) {
    if (el.type !== "table") {
      const id = propsOf(el).id;
      if (id) {
        areas.push({ id, title: textOf(propsOf(el).children).trim(), heading: el, extra: [], columns: [], claims: [] });
      } else if (areas.length) {
        areas[areas.length - 1].extra.push(el);
      }
      continue;
    }
    const area = areas[areas.length - 1];
    if (!area) throw new Error("ClaimsExplorer: a table must follow a level-two heading.");

    const head = byType(propsOf(el).children, "thead");
    const body = byType(propsOf(el).children, "tbody");
    const headRow = head.flatMap((h) => byType(propsOf(h).children, "tr"))[0];
    area.columns = headRow ? byType(propsOf(headRow).children, "th").map((th) => textOf(propsOf(th).children).trim()) : [];
    const named = area.columns.findIndex((c) => c.toLowerCase() === "pinned by");
    const pinnedCol = named >= 0 ? named : area.columns.length - 1;

    for (const row of body.flatMap((b) => byType(propsOf(b).children, "tr"))) {
      const cells = byType(propsOf(row).children, "td").map((td) => propsOf(td).children);
      const texts = cells.map((c) => textOf(c).replace(/\s+/g, " ").trim());
      let id = slug(texts[0] ?? "");
      for (let n = 2; used.has(id); n += 1) id = `${slug(texts[0] ?? "")}-${n}`;
      used.add(id);
      area.claims.push({
        id,
        areaId: area.id,
        cells,
        status: /^none found\b/i.test(texts[pinnedCol] ?? "") ? "unpinned" : "pinned",
        haystack: [area.title, ...texts].join(" ").toLowerCase(),
      });
    }
  }
  return areas;
}
