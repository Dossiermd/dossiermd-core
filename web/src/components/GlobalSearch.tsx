import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { useRouteFocus } from "@/components/RouteFocus";
import {
  Activity,
  CalendarClock,
  CornerDownLeft,
  Dumbbell,
  FileText,
  FlaskConical,
  Images,
  MessageSquare,
  Pill,
  Search,
  Stethoscope,
  Syringe,
  Table,
  Upload,
  User,
  UtensilsCrossed,
} from "lucide-react";
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { PollReadError } from "@/components/PollReadError";
import { PrivateOmittedLine } from "@/components/PrivateOmittedLine";
import { useQuickActionLoading, useQuickActions, type QuickAction } from "@/components/QuickActions";
import { api, sessionEpoch, SESSION_ENDED_EVENT } from "@/lib/api";
import { calendarEventPath } from "@/lib/calendarRoutes";
import { useFeatureFlags, useOperatorFlag } from "@/lib/featureFlags";
import { NAV_GROUPS, navAliasMatches, primaryNavGroups } from "@/lib/nav";
import { useUnitCapabilities } from "@/lib/capabilities";
import { useUnitRole } from "@/lib/roles";
import type { SearchHit, SearchResults } from "@/lib/types";
import { cn } from "@/lib/utils";
import { useAuth } from "@/providers/AuthProvider";
import { useActiveMember } from "@/providers/ActiveMemberProvider";
import { BROWSER_BOUNDARY_EVENT } from "@/lib/browserSession";
import { regimenItemPath } from "@/lib/linkedItem";
import { onPrivateKeyArrived } from "@/lib/privateOmitted";
import { useUnit } from "@/providers/UnitProvider";

type IconType = typeof User;

const ICON: Record<SearchHit["kind"], IconType> = {
  member: User,
  document: FileText,
  collection: Images,
  record: Stethoscope,
  lab_panel: FlaskConical,
  supplement: Pill,
  food: UtensilsCrossed,
  workout: Dumbbell,
  event: CalendarClock,
  measurement: Activity,
  care_provider: Stethoscope,
};

/** A selectable palette command — a search hit, a nav destination, or a quick action. */
interface Cmd {
  id: string;
  label: string;
  sublabel?: string;
  icon: IconType;
  /** Tint the icon (quick actions that create — matches the design's teal accents). */
  accent?: boolean;
  /** Not ready yet: shown, but neither a click nor Enter runs it. */
  disabled?: boolean;
  run: () => void;
}

/** Resolve a search hit to its most specific supported destination. */
export function searchHitTarget(hit: SearchHit, flag: (key: string) => boolean, operatorFlag = flag): string | null {
  const m = hit.member_id;
  if (hit.kind === "document") return `/documents/${hit.id}`;
  if (hit.kind === "collection") return `/collections/${hit.id}`;
  if (hit.kind === "supplement") {
    if (!m || (hit.regimen_kind !== "medication" && hit.regimen_kind !== "supplement")) return null;
    if (!operatorFlag(hit.regimen_kind === "medication" ? "medications" : "supplements")) return null;
    return regimenItemPath({ id: hit.id, member_id: m, kind: hit.regimen_kind });
  }
  if (hit.kind === "food" && m) return `/nutrition?member=${m}`;
  if (hit.kind === "workout" && m) return `/exercise?member=${m}`;
  if (hit.kind === "lab_panel" && m) return flag("labs") ? `/labs/${m}` : `/people/${m}`;
  if (hit.kind === "event") return calendarEventPath(hit.id);
  if (hit.kind === "care_provider") return flag("care_team") ? "/care-team" : "/people";
  if (m) return `/people/${m}`;
  return "/people";
}

/**
 * Header global search — a ⌘K **command palette** (matches the redesign): a search-styled
 * trigger in the header opens a modal that searches people/records/documents (decrypted
 * titles), lets you "jump to" any page, and runs quick actions (which reuse the shared
 * quick-add dialogs). Opens on click or ⌘K / Ctrl+K. One component, used in AppShell.
 */
export function GlobalSearch() {
  const { user } = useAuth();
  const { activeUnit } = useUnit();
  const { selfId, activeMemberId } = useActiveMember();
  const [boundary, setBoundary] = useState(0);
  useEffect(() => {
    const retire = () => setBoundary(value => value + 1);
    window.addEventListener(SESSION_ENDED_EVENT, retire);
    window.addEventListener(BROWSER_BOUNDARY_EVENT, retire);
    return () => {
      window.removeEventListener(SESSION_ENDED_EVENT, retire);
      window.removeEventListener(BROWSER_BOUNDARY_EVENT, retire);
    };
  }, []);
  // Twins: native SearchScreen. Search plaintext belongs only to this mounted owner/run.
  return <SearchPalette key={JSON.stringify([user?.id, activeUnit?.id, selfId, activeMemberId, sessionEpoch(), boundary])} />;
}

function SearchPalette() {
  const { activeUnit } = useUnit();
  const familyId = activeUnit?.id;
  const navigate = useNavigate();
  const flag = useFeatureFlags();
  const operatorFlag = useOperatorFlag();
  const latestOperatorFlag = useRef(operatorFlag);
  latestOperatorFlag.current = operatorFlag;
  const { canEdit } = useUnitRole();
  const openAction = useQuickActions();
  const actionLoading = useQuickActionLoading()("dose");

  const { fallbackRef, requestHeadingFocus, deferHeadingFocus } = useRouteFocus();
  const launcher = useRef<HTMLButtonElement>(null);
  const continuation = useRef<"action" | "navigation" | null>(null);
  const release = useRef<((discard?: boolean) => void) | null>(null);
  const [open, setOpen] = useState(false);
  const [raw, setRaw] = useState("");
  const [q, setQ] = useState("");
  const [revision, setRevision] = useState(0);
  const [debouncedRevision, setDebouncedRevision] = useState(0);
  const [activeIndex, setActiveIndex] = useState(0);
  const listRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (open) { continuation.current = null; release.current ??= deferHeadingFocus(); }
  }, [open, deferHeadingFocus]);
  useEffect(() => () => { release.current?.(); }, []);

  // ⌘K / Ctrl+K toggles the palette from anywhere.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        changeOpen(!opened.current);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  // Twins: Android/iOS SearchScreen restart on raw edits. Every edit retires the old request,
  // so whitespace and edit-back must start a new run even when the trimmed query is unchanged.
  useEffect(() => {
    const t = setTimeout(() => { setQ(raw.trim()); setDebouncedRevision(revision); }, 200);
    return () => clearTimeout(t);
  }, [raw, revision]);

  const [results, setResults] = useState<SearchResults | null>(null);
  const [phase, setPhase] = useState<"idle" | "pending" | "failed" | "known">("idle");
  const [retry, setRetry] = useState(0);
  // Hits found without the private key are short too, and live outside the query cache.
  useEffect(() => onPrivateKeyArrived(() => setRetry((n) => n + 1)), []);
  const [selectionError, setSelectionError] = useState<string | null>(null);
  const [retryHit, setRetryHit] = useState<SearchHit | null>(null);
  const [selecting, setSelecting] = useState(false);
  const selection = useRef<AbortController | null>(null);
  const searchRequest = useRef<AbortController | null>(null);
  const epoch = useRef(sessionEpoch());
  const live = useRef(true);
  const opened = useRef(open);
  opened.current = open;
  useLayoutEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
      searchRequest.current?.abort();
      selection.current?.abort();
    };
  }, []);
  const current = () => live.current && opened.current && epoch.current === sessionEpoch();
  const changeOpen = (value: boolean) => {
    opened.current = value;
    if (!value) {
      searchRequest.current?.abort();
      selection.current?.abort(); selection.current = null;
      setRaw(""); setQ(""); setResults(null); setPhase("idle");
      setSelectionError(null); setRetryHit(null); setSelecting(false);
    }
    setOpen(value);
  };

  useEffect(() => {
    if (!open || !familyId || q.length < 2) { setResults(null); setPhase("idle"); return; }
    const controller = new AbortController();
    searchRequest.current = controller;
    setResults(null); setPhase("pending");
    void api.search(familyId, q, true, controller.signal).then(data => {
      if (current() && !controller.signal.aborted) { setResults(data); setPhase("known"); }
    }, () => {
      if (current() && !controller.signal.aborted) { setResults(null); setPhase("failed"); }
    });
    return () => controller.abort();
  }, [open, familyId, q, debouncedRevision, retry]);
  const hits = (results?.hits ?? []).filter(hit => hit.kind !== "supplement" ||
    !["medication", "supplement"].includes(hit.regimen_kind ?? "") || !!searchHitTarget(hit, flag, operatorFlag));

  async function goHit(hit: SearchHit) {
    if (!current() || selection.current) return;
    setSelectionError(null); setRetryHit(null);
    let target = searchHitTarget(hit, flag, latestOperatorFlag.current);
    if (hit.kind === "supplement" && !target) {
      if (!hit.member_id) { setSelectionError("This item is no longer available."); return; }
      if (hit.regimen_kind === "medication" || hit.regimen_kind === "supplement") {
        setSelectionError("This item is currently unavailable."); return;
      }
      const controller = new AbortController();
      selection.current = controller; setSelecting(true);
      try {
        const rows = await api.listSupplements(familyId!, {member_id: hit.member_id, include_inactive: true}, controller.signal);
        if (!current() || controller.signal.aborted) return;
        const item = rows.find(row => row.id === hit.id && row.member_id === hit.member_id);
        if (!item || (item.kind !== "medication" && item.kind !== "supplement")) {
          setSelectionError("This item is no longer available."); return;
        }
        target = searchHitTarget({...hit, regimen_kind: item.kind}, flag, latestOperatorFlag.current);
        if (!target) { setSelectionError("This item is currently unavailable."); return; }
      } catch {
        if (current() && !controller.signal.aborted) {
          setSelectionError("Couldn't open this item. Try again."); setRetryHit(hit);
        }
        return;
      } finally {
        if (selection.current === controller) { selection.current = null; setSelecting(false); }
      }
    }
    if (current() && target) goNav(target);
  }
  const runAction = (a: QuickAction) => {
    continuation.current = openAction(a, launcher) ? "action" : null;
    changeOpen(false);
  };
  const goNav = (to: string) => {
    continuation.current = "navigation";
    changeOpen(false);
    navigate(to);
  };

  const ql = q.toLowerCase();
  const capabilities = useUnitCapabilities();

  // "Go to" — the real nav, flag-filtered, then narrowed by the query.
  const gotoCmds: Cmd[] = useMemo(
    () =>
      [...primaryNavGroups(flag, capabilities).flatMap((g) => g.items),
        ...NAV_GROUPS.flatMap((g) => g.items).filter((i) => i.placement === "pinned"),
        {to: "/settings#features", label: "More features", icon: Search}]

        // A hub expands into one command per ENABLED child ("supplements" and
        // "pregnancy" are their own pages — mirrors the sidebar sub-menu). Each child carries
        // its parent hub's own label along for matching too ("nutrition" must still find the
        // Nutrition hub's children, not just "today"/"trends").
        .flatMap((i) =>
          i.hub
            ? i.hub
                .filter((c) => flag(c.flag))
                .map((c) => ({ to: c.to, label: c.label, icon: c.icon, parentLabel: i.label }))
            : [{ to: i.to, label: i.label, icon: i.icon, parentLabel: undefined as string | undefined }],
        )
        .filter(
          (i) =>
            !ql ||
            i.label.toLowerCase().includes(ql) ||
            i.parentLabel?.toLowerCase().includes(ql) ||
            navAliasMatches(i.to, ql),
        )
        .map((i) => ({
          id: `nav:${i.to}:${i.label}`,
          label: i.label,
          sublabel: i.parentLabel,
          icon: i.icon,
          run: () => goNav(i.to),
        })),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [ql, flag, capabilities.soloMembers, capabilities.soloUsers],
  );

  // "Quick actions" — create flows reuse the shared quick-add dialogs; the rest navigate.
  // Create flows (`write`) are hidden from read-only viewers.
  const quickCmds: Cmd[] = useMemo(() => {
    const waiting = actionLoading ? { disabled: true, sublabel: "Loading people…" } : {};
    const all: (Cmd & { flag?: string; write?: boolean })[] = [
      { id: "qa:measurement", label: "Log a reading", icon: Activity, accent: true, write: true, run: () => runAction("measurement"), ...waiting },
      { id: "qa:dose", label: "Log a dose", icon: Syringe, accent: true, write: true, run: () => runAction("dose"), ...waiting },
      { id: "qa:document", label: "Upload a document", icon: Upload, accent: true, write: true, flag: "documents", run: () => runAction("document") },
      { id: "qa:assistant", label: "Ask the assistant", icon: MessageSquare, accent: true, flag: "assistant", run: () => goNav("/assistant") },
      { id: "qa:datatable", label: "Measurement data table", icon: Table, run: () => goNav("/measurements/table") },
    ];
    return all
      .filter((a) => !a.write || canEdit)
      .filter((a) => !a.flag || flag(a.flag))
      .filter((a) => !ql || a.label.toLowerCase().includes(ql));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ql, flag, canEdit, openAction, actionLoading]);

  const hitCmds: Cmd[] = hits.map((h) => ({
    id: `${h.kind}:${h.id}`,
    label: h.title,
    sublabel: h.subtitle ?? undefined,
    icon: ICON[h.kind],
    run: () => goHit(h),
  }));

  const groups: { title: string; items: Cmd[] }[] = [];
  if (q.length >= 2) groups.push({ title: "Results", items: hitCmds });
  groups.push({ title: "Go to", items: gotoCmds });
  groups.push({ title: "Quick actions", items: quickCmds });
  const flat = groups.flatMap((g) => g.items);

  // Keep the highlighted row valid as the result set changes.
  useEffect(() => {
    setActiveIndex(0);
  }, [q, open]);
  useEffect(() => {
    if (activeIndex > flat.length - 1) setActiveIndex(flat.length ? flat.length - 1 : 0);
  }, [flat.length, activeIndex]);

  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setActiveIndex((i) => Math.min(i + 1, flat.length - 1));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setActiveIndex((i) => Math.max(i - 1, 0));
    } else if (e.key === "Enter") {
      e.preventDefault();
      if (!flat[activeIndex]?.disabled) flat[activeIndex]?.run();
    }
  };

  // Scroll the active row into view as you arrow through.
  useEffect(() => {
    listRef.current
      ?.querySelector<HTMLElement>(`[data-idx="${activeIndex}"]`)
      ?.scrollIntoView({ block: "nearest" });
  }, [activeIndex]);

  // A failed search is said as a failure, never as "No matches": a read that didn't come back
  // is not an answer (and with page shortcuts still matching, the missing results were silent).
  const searched = q.length >= 2;
  const searching = searched && phase === "pending";
  const searchFailed = searched && phase === "failed";
  const showSearchEmpty = searched && phase === "known" && !results?.truncated && flat.length === 0;
  let runningIdx = -1;

  return (
    <>
      {/* Search-styled trigger — opens the palette (matches the design's header field). */}
      <button
        type="button"
        ref={launcher}
        onClick={() => changeOpen(true)}
        aria-label="Search or jump to"
        aria-keyshortcuts="Meta+K Control+K"
        className="flex h-11 w-11 min-h-[44px] min-w-[44px] shrink-0 justify-center sm:w-full sm:max-w-sm sm:justify-start items-center gap-2.5 rounded-xl border border-input bg-card px-0 sm:px-3.5 text-left text-ink-3 transition-colors hover:border-border hover:text-foreground"
      >
        <Search className="size-[18px] shrink-0" />
        <span className="hidden flex-1 truncate text-[13px] font-medium sm:block">
          Search people, records, documents…
        </span>
        <span className="hidden shrink-0 rounded-md border border-border bg-muted px-1.5 py-0.5 text-[10px] font-semibold text-ink-3 sm:block">
          ⌘K
        </span>
      </button>

      <Dialog open={open} onOpenChange={changeOpen} returnFocusRef={launcher} fallbackFocusRef={fallbackRef}>
          <DialogContent
            hideClose
            overlayClassName="bg-black/40"
            onCloseAutoFocus={event => {
              if (continuation.current) event.preventDefault();
              if (continuation.current === "navigation") requestHeadingFocus();
              release.current?.();
              release.current = null;
            }}
            aria-describedby={undefined}
            onKeyDown={onKeyDown}
            className="p-0 gap-0 max-w-none translate-y-0 fixed left-1/2 top-[11vh] z-50 flex max-h-[70vh] w-[min(580px,92vw)] -translate-x-1/2 flex-col overflow-hidden rounded-2xl border border-input bg-card shadow-2xl data-[state=open]:animate-slide-up"
          >
            <DialogTitle className="sr-only">Search or jump to</DialogTitle>
            <div className="flex items-center gap-2.5 border-b border-border px-4 py-3">
              <Search className="size-[18px] shrink-0 text-ink-3" />
              <input
                ref={inputRef}
                autoFocus
                value={raw}
                onChange={(e) => {
                  searchRequest.current?.abort();
                  selection.current?.abort(); selection.current = null;
                  setSelecting(false); setSelectionError(null); setRetryHit(null);
                  setResults(null); setPhase("idle"); setRaw(e.target.value);
                  setRevision(value => value + 1);
                }}
                placeholder="Search or jump to…"
                aria-label="Search or jump to"
                className="flex-1 bg-transparent text-sm font-medium text-foreground outline-none placeholder:text-ink-3"
              />
              <kbd className="shrink-0 rounded-md bg-muted px-1.5 py-0.5 text-[10px] font-semibold text-ink-3">
                ESC
              </kbd>
            </div>

            <div ref={listRef} className="min-h-0 flex-1 overflow-y-auto p-2">
              {searching && (
                <p className="px-3 py-6 text-center text-sm text-muted-foreground">Searching…</p>
              )}
              {searchFailed && (
                // The palette runs the highlighted row on Enter; let Enter press Try again.
                <div
                  className="px-1 py-2"
                  onKeyDown={(e) => {
                    if (e.key === "Enter") e.stopPropagation();
                  }}
                >
                  {/* Not checking: searchFailed is already false while a re-read is in flight. */}
                  <PollReadError
                    message="Couldn’t search right now."
                    onRetry={() => {
                      setRetry(value => value + 1);
                      // The notice unmounts while the re-read runs; keep focus in the search box
                      // rather than dropping it to the dialog.
                      inputRef.current?.focus();
                    }}
                    checking={false}
                  />
                </div>
              )}
              {selecting && <p role="status" className="px-3 py-2 text-sm">Opening item…</p>}
              {selectionError && <div className="px-3 py-2" onKeyDown={e => { if (e.key === "Enter") e.stopPropagation(); }}>
                {retryHit ? <PollReadError message={selectionError} checking={false} onRetry={() => void goHit(retryHit)} />
                  : <p role="status" className="text-sm">{selectionError}</p>}
              </div>}
              {searched && phase === "known" && (
                <div className="px-3 pt-2"><PrivateOmittedLine resources={["search"]} familyId={familyId} /></div>
              )}
              {showSearchEmpty && (
                <p className="px-3 py-6 text-center text-sm text-muted-foreground">
                  No matches for “{q}”.
                </p>
              )}
              {groups.map((group) =>
                group.items.length === 0 ? null : (
                  <div key={group.title} className="mb-1">
                    <p className="px-2.5 py-1.5 text-[10px] font-semibold uppercase tracking-wider text-ink-3">
                      {group.title}
                    </p>
                    <ul>
                      {group.items.map((cmd) => {
                        runningIdx += 1;
                        const idx = runningIdx;
                        const Icon = cmd.icon;
                        return (
                          <li key={cmd.id}>
                            <button
                              type="button"
                              data-idx={idx}
                              onMouseMove={() => setActiveIndex(idx)}
                              onClick={cmd.run}
                              disabled={cmd.disabled}
                              className={cn(
                                "flex w-full items-center gap-2.5 rounded-lg px-2.5 py-2 text-left text-sm disabled:opacity-50",
                                idx === activeIndex ? "bg-accent" : "hover:bg-accent/60",
                              )}
                            >
                              <Icon
                                className={cn(
                                  "size-[18px] shrink-0",
                                  cmd.accent ? "text-primary" : "text-muted-foreground",
                                )}
                              />
                              <span className="min-w-0 flex-1">
                                <span className="block truncate font-medium">{cmd.label}</span>
                                {cmd.sublabel && (
                                  <span className="block truncate text-xs text-muted-foreground">
                                    {cmd.sublabel}
                                  </span>
                                )}
                              </span>
                              {idx === activeIndex && (
                                <CornerDownLeft className="size-3.5 shrink-0 text-ink-3" />
                              )}
                            </button>
                          </li>
                        );
                      })}
                    </ul>
                  </div>
                ),
              )}
              {/* Twins: Android/iOS SearchScreen. A scan cap can leave zero hits. */}
              {results?.truncated && (
                <p className="px-3 py-2 text-center text-xs text-muted-foreground">
                  Some results are not shown. Refine your search.
                </p>
              )}
              <p className="px-3 py-2 text-xs text-muted-foreground">
                Search includes document text and records available for processing. Your own private medications and supplements are included while this app is unlocked. Other private entries are excluded.
              </p>
            </div>
          </DialogContent>
      </Dialog>
    </>
  );
}
