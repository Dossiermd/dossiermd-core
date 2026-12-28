/**
 * Search, with the whole archive in memory.
 *
 * The live app asks the server (`/families/{id}/search`); offline there is nobody to ask, so
 * the index is built here — once, lazily, on the first open, because building it means
 * loading a dozen shard files a reader may never need. That load is shown rather than
 * hidden: an archive can be large and a spinner with no numbers is indistinguishable from a
 * broken one.
 *
 * The index and its rows survive closing the dialog (this component stays mounted), so the
 * wait happens at most once per session.
 */
import { Search } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type RefObject } from "react";
import { useNavigate } from "react-router-dom";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@dossiermd/shared/ui/dialog";
import { focusFirstAvailable } from "@dossiermd/shared/ui/focus";
import { LoadError } from "@/components/ui/feedback";
import { cn } from "@/lib/utils";
import { useFormatPreferences } from "@/lib/formatPreferences";
import type { LoadedRows } from "~/data/datasets";
import { useBoot, useDatasets } from "~/data/hooks";
import { datasetState } from "~/data/loader";
import { useMemberScope } from "~/data/scope";
import {
  buildSearchIndex,
  searchIndex,
  SEARCH_DATASETS,
  type SearchEntry,
  type SearchKind,
} from "~/data/search";
import { useRouteFocus } from "./RouteFocus";

/** Result kinds in the order they're shown — the app's own vocabulary. */
const KIND_LABEL: Record<SearchKind, string> = {
  record: "Medical history",
  metric: "Measurements",
  lab_panel: "Lab results",
  document: "Documents",
  supplement: "Regimen",
  event: "Calendar",
  journal: "Journal",
  workout: "Exercise",
  episode: "Episodes",
  assessment: "Assessments",
  immunization: "Immunisations",
  genetic_variant: "Genetics",
  provider: "Care team",
};
const KIND_ORDER = Object.keys(KIND_LABEL) as SearchKind[];

/** A settled dataset — loaded, or simply not in this archive. */
function settled(key: string): boolean {
  const status = datasetState(key).status;
  return status === "ready" || status === "missing" || status === "error";
}

function collectRows(): LoadedRows {
  const rows: Record<string, unknown[]> = {};
  for (const key of SEARCH_DATASETS) rows[key] = datasetState(key).rows ?? [];
  return rows as LoadedRows;
}

export function SearchDialog({
  open,
  onOpenChange,
  destinationRef,
  launcherRef,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Where a chosen result renders — the shell's main landmark. */
  destinationRef?: RefObject<HTMLElement | null>;
  /** The shell's persistent Search button: a dismissal returns there even when "/" or Ctrl/⌘-K
   *  opened the dialog from somewhere else. */
  launcherRef?: RefObject<HTMLElement | null>;
}) {
  const formatContext = useFormatPreferences();
  const { headingRef, fallbackRef, requestHeadingFocus, deferHeadingFocus } = useRouteFocus();
  // A chosen result is a navigation, not a dismissal: focus belongs to the destination, so
  // the dialog's launcher return (dismissal only) must not take it back afterwards.
  const navigated = useRef(false);
  // While open, the route's own heading focus waits: a result navigates under the dialog.
  const release = useRef<((discard?: boolean) => void) | null>(null);
  useEffect(() => {
    if (open) {
      navigated.current = false;
      release.current ??= deferHeadingFocus();
    }
  }, [open, deferHeadingFocus]);
  useEffect(() => () => { release.current?.(); }, []);
  // Ctrl/⌘-K and "/" open search from anywhere — but never while the reader is typing
  // somewhere else, or "/" would be unusable in a text field.
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null;
      const typing =
        !!target &&
        (target.tagName === "INPUT" ||
          target.tagName === "TEXTAREA" ||
          target.isContentEditable === true);
      const combo = (event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k";
      if (!combo && (event.key !== "/" || typing || event.metaKey || event.ctrlKey)) return;
      event.preventDefault();
      onOpenChange(true);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onOpenChange]);

  // Nothing loads until the dialog has been opened once; from then on the rows stay.
  const [started, setStarted] = useState(false);
  useEffect(() => {
    if (open) setStarted(true);
  }, [open]);
  const { ready, errors } = useDatasets(started ? SEARCH_DATASETS : []);
  const loaded = started ? SEARCH_DATASETS.filter(settled).length : 0;
  const exportedOn = (useBoot()?.manifest.created_at ?? "").slice(0, 10);
  const index = useMemo(
    () => (started && ready ? buildSearchIndex(collectRows(), exportedOn) : null),
    [started, ready, exportedOn, formatContext],
  );

  return (
    <Dialog open={open} onOpenChange={onOpenChange} returnFocusRef={launcherRef} fallbackFocusRef={fallbackRef}>
      <DialogContent
        className="top-[12%] max-w-2xl translate-y-0 gap-3 p-5"
        onCloseAutoFocus={(event) => {
          const held = release.current;
          release.current = null;
          if (!navigated.current) {
            held?.();
            return;
          }
          navigated.current = false;
          event.preventDefault();
          if (focusDestination(destinationRef?.current, headingRef.current)) {
            // Focus is placed: the destination's own route-heading request is spent.
            held?.(true);
            return;
          }
          // Its heading has not registered yet: route focus waits for it (or the shell fallback).
          requestHeadingFocus();
          held?.();
        }}
      >
        <DialogHeader>
          <DialogTitle>Search this archive</DialogTitle>
          <DialogDescription>
            Everything in this copy — records, documents, results, regimen, journal and more.
          </DialogDescription>
        </DialogHeader>
        {index ? (
          <SearchBody
            index={index}
            incomplete={errors.length > 0}
            onDone={() => {
              navigated.current = true;
              onOpenChange(false);
            }}
          />
        ) : (
          <LoadProgress loaded={loaded} total={SEARCH_DATASETS.length} />
        )}
      </DialogContent>
    </Dialog>
  );
}

/**
 * After a result's dialog has gone, the page it opened owns focus: the exact item or record
 * the route names (`useOriginalTarget` focuses that card as soon as it renders — that target
 * wins), else the heading the route registered with route focus (`./RouteFocus`). False when
 * neither can take it yet; the caller then asks route focus to wait for the heading.
 */
function focusDestination(region: HTMLElement | null | undefined, heading: HTMLElement | null): boolean {
  if (region?.contains(document.activeElement)) return true;
  const focused = focusFirstAvailable([heading]);
  // Optional call: jsdom has no scrollIntoView.
  focused?.scrollIntoView?.({ block: "nearest" });
  return focused != null;
}

function LoadProgress({ loaded, total }: { loaded: number; total: number }) {
  return (
    <div className="py-6 text-center">
      <p className="text-sm text-muted-foreground">Reading this archive…</p>
      <div
        role="progressbar"
        aria-label="Loading the search index"
        aria-valuemin={0}
        aria-valuemax={total}
        aria-valuenow={loaded}
        className="mx-auto mt-3 h-1.5 w-56 overflow-hidden rounded-full bg-muted"
      >
        <div
          className="h-full bg-primary transition-[width]"
          style={{ width: `${Math.round((loaded / total) * 100)}%` }}
        />
      </div>
      <p className="mt-2 text-xs text-ink-3">
        {loaded} of {total} data files
      </p>
    </div>
  );
}

function SearchBody({
  index,
  incomplete,
  onDone,
}: {
  index: SearchEntry[];
  /** Some of the archive couldn't be read, so no match doesn't mean no such entry. */
  incomplete: boolean;
  onDone: () => void;
}) {
  const navigate = useNavigate();
  const { setMemberId } = useMemberScope();
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const listRef = useRef<HTMLUListElement>(null);

  const results = useMemo(() => searchIndex(index, query), [index, query]);
  // Grouped for reading, flat for the keyboard: the same array in both orders, so arrow
  // keys walk exactly what the eye sees.
  const groups = useMemo(() => {
    const byKind = new Map<SearchKind, SearchEntry[]>();
    for (const entry of results) {
      const bucket = byKind.get(entry.kind) ?? [];
      bucket.push(entry);
      byKind.set(entry.kind, bucket);
    }
    return KIND_ORDER.filter((kind) => byKind.has(kind)).map((kind) => ({
      kind,
      entries: byKind.get(kind)!,
    }));
  }, [results]);
  const flat = useMemo(() => groups.flatMap((group) => group.entries), [groups]);

  useEffect(() => setActive(0), [query]);
  useEffect(() => {
    const row = listRef.current?.querySelector<HTMLElement>('[data-active="true"]');
    // Optional call: jsdom has no scrollIntoView, and keeping a row on screen is a nicety.
    row?.scrollIntoView?.({ block: "nearest" });
  }, [active]);

  const go = (entry: SearchEntry | undefined) => {
    if (!entry) return;
    if (entry.memberId != null) setMemberId(entry.memberId);
    navigate(entry.route);
    onDone();
  };

  return (
    <div>
      <div className="flex items-center gap-2 rounded-xl border border-border bg-background px-3 focus-within:ring-2 focus-within:ring-ring focus-within:ring-offset-2">
        <Search className="size-4 shrink-0 text-muted-foreground" aria-hidden />
        <input
          autoFocus
          type="text"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "ArrowDown") {
              event.preventDefault();
              setActive((i) => Math.min(i + 1, flat.length - 1));
            } else if (event.key === "ArrowUp") {
              event.preventDefault();
              setActive((i) => Math.max(i - 1, 0));
            } else if (event.key === "Enter") {
              event.preventDefault();
              go(flat[active]);
            }
          }}
          placeholder="Search records, documents, results…"
          aria-label="Search this archive"
          role="combobox"
          aria-expanded={flat.length > 0}
          aria-controls="viewer-search-results"
          aria-activedescendant={flat[active] ? `viewer-search-${active}` : undefined}
          className="h-11 flex-1 bg-transparent text-sm outline-none"
        />
      </div>

      {incomplete && (
        <LoadError
          variant="inline"
          className="mt-2"
          title="Results may be incomplete."
          description="Some of this archive couldn’t be read, so it can’t be searched."
        />
      )}
      {query.trim() && flat.length === 0 && (
        <p className="px-1 py-6 text-center text-sm text-muted-foreground">
          Nothing in this archive matches “{query.trim()}”.
        </p>
      )}

      <ul
        id="viewer-search-results"
        ref={listRef}
        role="listbox"
        aria-label="Search results"
        className="mt-2 max-h-[50vh] overflow-y-auto"
      >
        {groups.map((group) => (
          <li key={group.kind} role="group" aria-label={KIND_LABEL[group.kind]}>
            <p
              aria-hidden
              className="px-2 pb-1 pt-3 text-[10px] font-semibold uppercase tracking-[0.14em] text-ink-3"
            >
              {KIND_LABEL[group.kind]}
            </p>
            {group.entries.map((entry) => {
              const position = flat.indexOf(entry);
              const isActive = position === active;
              return (
                <div
                  key={`${entry.kind}-${entry.route}-${position}`}
                  id={`viewer-search-${position}`}
                  role="option"
                  aria-selected={isActive}
                  data-active={isActive}
                  onMouseEnter={() => setActive(position)}
                  onClick={() => go(entry)}
                  className={cn(
                    "cursor-pointer rounded-lg px-2 py-1.5",
                    isActive && "bg-accent text-accent-foreground",
                  )}
                >
                  <span className="block truncate text-sm font-medium">{entry.title}</span>
                  {entry.sub && (
                    <span className="block truncate text-xs text-muted-foreground">{entry.sub}</span>
                  )}
                </div>
              );
            })}
          </li>
        ))}
      </ul>
    </div>
  );
}
