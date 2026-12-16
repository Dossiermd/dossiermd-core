import { useEffect } from "react";
import { useSearchParams } from "react-router-dom";
import type { Supplement } from "@/lib/types";

/**
 * Deep links to ONE item on a list page. A Home row about a lab panel or a medication points at
 * that item, not at the page it lives on: `?panel=<id>` on Labs, `?item=<id>` on Medications and
 * Supplements. The page wraps each item in `linkedItemDomId(id)`, marks the linked one
 * (`aria-current` + `LINKED_ITEM_RING`), and `useLinkedItem` scrolls it into view.
 */

export function linkedItemDomId(id: string): string {
  return `linked-${id}`;
}

export const LINKED_ITEM_RING = "ring-2 ring-primary ring-offset-2 ring-offset-background";

/** One medication or supplement, on its person's page. */
export function regimenItemPath(s: Pick<Supplement, "id" | "kind" | "member_id">): string {
  const page = s.kind === "medication" ? "medications" : "supplements";
  return `/${page}/${encodeURIComponent(s.member_id)}?item=${encodeURIComponent(s.id)}`;
}

/** The id the URL's `?<param>=` names ("" for none); scrolled into view once `ready` — i.e. once
 *  the list holding it has rendered. */
export function useLinkedItem(param: string, ready: boolean): string {
  const [params] = useSearchParams();
  const id = params.get(param) ?? "";
  useEffect(() => {
    if (!id || !ready) return;
    const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    document
      .getElementById(linkedItemDomId(id))
      ?.scrollIntoView({ block: "center", behavior: reduce ? "auto" : "smooth" });
  }, [id, ready]);
  return id;
}
