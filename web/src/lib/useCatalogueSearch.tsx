import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";

/**
 * One catalogue typeahead — the food, supplement / medication and exercise pickers — and what it
 * may honestly claim about the text now typed. Twin of Android
 * `CatalogueSearch` / `rememberCatalogueSearch` / `CatalogueSearchNotice` in
 * `ui/SupplementsScreen.kt`, and of iOS `UI/CatalogueSearch.swift`.
 *
 * The pickers used to ask once per keystroke and render a failed read exactly like an answer with
 * nothing in it — and then ACT on it: "no matches, add it by hand" turned a coded catalogue item
 * (UNII code, default dose, ingredient class) into an uncoded free-text duplicate. So a keystroke
 * still inside its pause, a read still running and a read that failed are kept apart from an
 * answer, and only an answer for the text now typed is `ok`. Offering the typed text as custom is
 * honest only under `answeredNothing`.
 */

/** The pause and length floor every catalogue typeahead shares (Android `CATALOGUE_DEBOUNCE_MS` /
 *  `CATALOGUE_MIN_QUERY`): a picker asks once per pause in typing, not once per keystroke. */
export const CATALOGUE_DEBOUNCE_MS = 250;
export const CATALOGUE_MIN_QUERY = 2;

/** A query whose trimmed text is shorter than this searches only the family's own and
 *  the curated items — the server answers `X-Catalogue-Scope: suggestions`. Distinct from
 *  `CATALOGUE_MIN_QUERY`, the typing floor. */
export const CATALOGUE_FULL_QUERY = 3;
/** Shown under a `suggestions` answer to typed text, so a miss there never reads as "the
 *  catalogue has nothing". Twin: Android `CATALOGUE_SUGGESTIONS_NOTE` ↔ iOS `catalogueSuggestionsNote`. */
export const CATALOGUE_SUGGESTIONS_NOTE = "Type 3 or more characters to search the full catalogue.";

/** One catalogue read: its rows and the scope the server searched (null when it did not say). */
export interface CatalogueAnswer<T> {
  items: T[];
  scope: "suggestions" | "full" | null;
}

/** `idle`: nothing to ask (one character, or disabled). `loading`: the text now typed has not been
 *  answered yet — still inside its pause, or its read is running. `ok`: it has been answered.
 *  `failed`: its read failed. */
export type CatalogueStatus = "idle" | "loading" | "ok" | "failed";

export interface CatalogueSearch<T> {
  status: CatalogueStatus;
  /** What to list: the answer — or, while the next one loads, the previous one, so the list does
   *  not flicker as you type. Empty when idle or failed. */
  items: T[];
  /** The catalogue answered the text now typed and had nothing: the one state in which "add it as
   *  custom" does not stand in for a catalogue item the read simply could not show. */
  answeredNothing: boolean;
  /** The answer to the text now typed searched only suggestions: show `CATALOGUE_SUGGESTIONS_NOTE`. */
  suggestionsOnly: boolean;
  retry: () => void;
}

// Deliberate web divergence: the empty query is asked (once, as a picker opens) and lists the
// catalogue's first page, the browse web has always shown; Android lists nothing until you type.
// The floor is for TYPED text — one character matches nearly everything.
const askable = (q: string) => q === "" || q.length >= CATALOGUE_MIN_QUERY;

export function useCatalogueSearch<T>({
  queryKey,
  query,
  search,
  enabled = true,
}: {
  /** The cache key WITHOUT the text, e.g. `["food-catalog", familyId]` — so a custom-item create
   *  can invalidate every search under it. */
  queryKey: readonly unknown[];
  /** The text as typed. */
  query: string;
  /** The read. `signal` aborts it once a newer keystroke supersedes it, so a stale read neither
   *  runs on to its deadline nor lands over a newer answer. */
  search: (q: string, signal: AbortSignal) => Promise<CatalogueAnswer<T>>;
  enabled?: boolean;
}): CatalogueSearch<T> {
  const typed = query.trim();
  const [asked, setAsked] = useState(typed);
  useEffect(() => {
    const t = setTimeout(() => setAsked(typed), CATALOGUE_DEBOUNCE_MS);
    return () => clearTimeout(t);
  }, [typed]);

  const read = useQuery({
    queryKey: [...queryKey, asked],
    queryFn: ({ signal }) => search(asked, signal),
    enabled: enabled && askable(asked),
    placeholderData: keepPreviousData,
  });

  let status: CatalogueStatus;
  if (!enabled || !askable(typed)) status = "idle";
  else if (
    typed !== asked ||
    read.isPending ||
    read.isPlaceholderData ||
    // A retry of a failed read: it is running again, so it has not failed (yet).
    (read.isError && read.isFetching)
  )
    status = "loading";
  else if (read.isError) status = "failed";
  else status = "ok";

  const items = status === "idle" || status === "failed" ? [] : (read.data?.items ?? []);
  return {
    status,
    items,
    answeredNothing: status === "ok" && items.length === 0,
    suggestionsOnly: status === "ok" && typed.length >= 1 && read.data?.scope === "suggestions",
    retry: () => void read.refetch(),
  };
}

/** The in-flight and failed states, said the same way in every picker (Android
 *  `CatalogueSearchNotice`). What an ANSWERED empty search says ("No matches", "add it as
 *  custom") stays each picker's own. */
export function CatalogueSearchNotice({ search }: { search: CatalogueSearch<unknown> }) {
  if (search.status === "loading") {
    // Above a retained answer too, as Android does: that list answers the PREVIOUS text, and
    // unmarked it reads as the answer to what is typed now.
    return search.items.length === 0 ? (
      <p className="py-6 text-center text-sm text-muted-foreground">Searching…</p>
    ) : (
      <p className="px-2 py-1 text-xs text-muted-foreground">Searching…</p>
    );
  }
  if (search.status !== "failed") return null;
  return (
    <div className="space-y-2 py-4 text-center text-sm text-muted-foreground">
      <p role="status">Couldn't reach the catalogue. Your search is still here.</p>
      <Button type="button" variant="outline" size="sm" onClick={search.retry}>
        Try again
      </Button>
    </div>
  );
}

/** Under the results of a `suggestions` answer: the short query searched only this
 *  family's own and the curated items, so a miss there is not the whole catalogue's. Android
 *  `CatalogueScopeNote` ↔ iOS `CatalogueScopeNote`. */
export function CatalogueScopeNote({ search }: { search: CatalogueSearch<unknown> }) {
  if (!search.suggestionsOnly) return null;
  return <p className="px-2 py-1 text-xs text-muted-foreground">{CATALOGUE_SUGGESTIONS_NOTE}</p>;
}
