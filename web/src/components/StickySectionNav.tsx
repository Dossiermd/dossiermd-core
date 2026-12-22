import { useEffect, useMemo, useRef, useState } from "react";
import { cn } from "@/lib/utils";

/** One entry in the in-page anchor nav — matches a section's DOM id. */
export type SectionNavItem = { id: string; label: string };

/**
 * A sticky, horizontally-scrollable chip bar of in-page anchor links.
 *
 * Navigational only — it never changes what a page renders, it scrolls to
 * sections that already exist. Each chip smooth-scrolls to `#<id>` (honouring
 * `prefers-reduced-motion`) and highlights whichever section is currently in
 * view via IntersectionObserver (falls back to nothing highlighted if the API
 * isn't available). Chips are ordinary anchors, so they're keyboard-reachable
 * and pick up the app's global `:focus-visible` ring.
 *
 * `onNavigate` fires with the target id whenever the nav sends the reader to a
 * section (chip click *and* an on-mount `#hash`), so a page that collapses a
 * section behind a `Disclosure` can expand it before the reader lands there.
 *
 * Sits directly under the AppShell's pinned header block (`top-16` = 64px by
 * default, re-measured on mount so a taller block — e.g. the demo banner above
 * the header — never covers the rail). The horizontal bleed
 * (`-mx-4 sm:-mx-7 px-4 sm:px-7`) lets the chip row edge-scroll on mobile
 * while staying flush with the page gutter on larger screens — matches the
 * existing AppShell padding pattern.
 */
export function StickySectionNav({
  items,
  onNavigate,
  className,
  onSelect, activeId, onActiveChange, label = "Sections on this page",
}: {
  items: SectionNavItem[];
  onSelect?: (id: string) => void;
  activeId?: string;
  onActiveChange?: (id: string) => void;
  label?: string;
  onNavigate?: (id: string) => void;
  className?: string;
}) {
  const [observedActive, setActive] = useState<string | null>(null);
  const active = activeId ?? observedActive;
  const selectRef = useRef(onSelect); selectRef.current = onSelect;
  const activeRef = useRef(onActiveChange); activeRef.current = onActiveChange;
  // Ref to the chip container so we can auto-scroll the active chip into view
  // on programmatic navigation (deep-links / observer updates).
  const containerRef = useRef<HTMLDivElement | null>(null);
  // Edge-fade visibility: true iff there's chip content scrolled off in that
  // direction. Signals "more chips this way" on narrow pages / long section
  // lists where the rail overflows and the last chips sit past the fold.
  const [showLeftFade, setShowLeftFade] = useState(false);
  const [showRightFade, setShowRightFade] = useState(false);
  // Measured height of the AppShell's pinned header block. `top-16` in the class
  // list is the fallback (and what renders outside the shell, e.g. in stories).
  const [headerHeight, setHeaderHeight] = useState<number | null>(null);
  // Kept in a ref so the mount-only hash effect below doesn't need it as a dep.
  const onNavigateRef = useRef(onNavigate);
  onNavigateRef.current = onNavigate;

  // The AppShell pins its header — and, for a demo session, the banner above it —
  // in ONE `sticky top-0` block, so its height isn't always 64px. Sit exactly
  // below whatever that block measures, or fall back to the `top-16` class when
  // there's no such block (the component is rendered outside the shell).
  useEffect(() => {
    if (typeof document === "undefined") return;
    const measure = () => {
      const block = document.querySelector("header")?.parentElement;
      const sticky = block && window.getComputedStyle(block).position === "sticky";
      const h = sticky ? Math.round(block.getBoundingClientRect().height) : 0;
      setHeaderHeight(h > 0 ? h : null);
    };
    measure();
    window.addEventListener("resize", measure);
    return () => window.removeEventListener("resize", measure);
  }, []);

  // Highlight the section currently intersecting the viewport. Only one chip
  // lit at a time — pick the entry closest to the top edge (under the sticky
  // header). Bails out silently if IntersectionObserver isn't available.
  useEffect(() => {
    if (typeof window === "undefined" || typeof IntersectionObserver === "undefined") return;
    const elements = items
      .map((it) => document.getElementById(it.id))
      .filter((el): el is HTMLElement => !!el);
    if (elements.length === 0) return;

    // A running map of id → intersection ratio so we can pick the "most visible"
    // section (the one occupying the top slot under the sticky header).
    const seen = new Map<string, number>();

    const observer = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          const id = entry.target.id;
          if (entry.isIntersecting) {
            seen.set(id, entry.intersectionRatio || 0.0001);
          } else {
            seen.delete(id);
          }
        }
        if (seen.size === 0) return;
        // Prefer the earliest visible section in document order to avoid the
        // last-listed section winning ties on tall pages.
        let best: string | null = null;
        let bestTop = Number.POSITIVE_INFINITY;
        for (const id of seen.keys()) {
          const el = document.getElementById(id);
          if (!el) continue;
          const top = el.getBoundingClientRect().top;
          if (top < bestTop) {
            bestTop = top;
            best = id;
          }
        }
        setActive(best);
        if (best) activeRef.current?.(best);
      },
      {
        // Pull the top of the "viewport" down past the AppShell header (64px by
        // default) + the sticky nav bar itself (~46px) so the highlighted section
        // is the one visually leading the page, not one still under the chrome.
        rootMargin: `-${(headerHeight ?? 64) + 46}px 0px -60% 0px`,
        threshold: [0, 0.1, 0.25, 0.5, 0.75, 1],
      },
    );

    for (const el of elements) observer.observe(el);
    return () => observer.disconnect();
  }, [items, headerHeight]);

  // Keep the active chip in view within the horizontally-scrollable rail (for
  // mobile / narrow screens). No-op on desktop where the rail doesn't overflow.
  useEffect(() => {
    const rail = containerRef.current;
    const chip = active ? rail?.querySelector<HTMLElement>(`[data-chip-id="${active}"]`) : null;
    if (!rail || !chip) return;
    // Scroll the rail itself, never chip.scrollIntoView(): that also moves the browser's
    // keyboard position, so the next Tab could jump from the page's content up to this rail.
    const railBox = rail.getBoundingClientRect();
    const chipBox = chip.getBoundingClientRect();
    const left = Math.min(0, chipBox.left - railBox.left) || Math.max(0, chipBox.right - railBox.right);
    const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    // Also when left is 0: that stops a smooth scroll still on its way to an earlier chip.
    rail.scrollBy({ left, behavior: reduce ? "auto" : "smooth" });
  }, [active]);

  const handleClick = useMemo(
    () =>
      (e: React.MouseEvent<HTMLAnchorElement>, id: string) => {
        if (selectRef.current) { e.preventDefault(); selectRef.current(id); return; }
        const el = document.getElementById(id);
        if (!el) return; // anchor href will still work as fallback
        e.preventDefault();
        // Tell the page first, so a collapsed section expands before we land on it.
        // Expanding only ever adds height *below* the section's top edge, so the
        // scroll target computed here stays correct.
        onNavigateRef.current?.(id);
        const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
        el.scrollIntoView({ behavior: reduce ? "auto" : "smooth", block: "start" });
        // Reflect the target in the URL hash (deep-linkable) without pushing history.
        if (window.history.replaceState) {
          window.history.replaceState(null, "", `#${id}`);
        }
      },
    [],
  );

  // Recompute edge-fade visibility from the rail's current scroll state. Called
  // on mount, on scroll, on window resize, and whenever the item set changes
  // (which may add/remove chips and change scrollWidth).
  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const update = () => {
      const { scrollLeft, scrollWidth, clientWidth } = el;
      // 1px slack for sub-pixel rounding at the extremes.
      setShowLeftFade(scrollLeft > 1);
      setShowRightFade(scrollLeft + clientWidth < scrollWidth - 1);
    };
    update();
    el.addEventListener("scroll", update, { passive: true });
    window.addEventListener("resize", update);
    return () => {
      el.removeEventListener("scroll", update);
      window.removeEventListener("resize", update);
    };
  }, [items]);

  // On mount, if a hash matches one of our items, scroll to it. Lets other
  // pages deep-link into a section (e.g. `/people/123#labs`).
  useEffect(() => {
    if (selectRef.current) return;
    const hash = window.location.hash.slice(1);
    if (!hash) return;
    if (!items.some((it) => it.id === hash)) return;
    const el = document.getElementById(hash);
    if (!el) return;
    // Expand the target first (a collapsed section still has to be readable when
    // it's deep-linked), then scroll once the expansion has rendered.
    onNavigateRef.current?.(hash);
    // Wait a tick for section layout to settle before scrolling.
    const t = window.setTimeout(() => {
      const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
      el.scrollIntoView({ behavior: reduce ? "auto" : "smooth", block: "start" });
    }, 60);
    return () => window.clearTimeout(t);
    // Only run once, on mount.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  if (items.length === 0) return null;

  return (
    <nav
      aria-label={label}
      style={headerHeight != null ? { top: headerHeight } : undefined}
      className={cn(
        // Stick right under the AppShell header (h-16). z above cards, below the
        // AppShell's own sticky header (z-30). `sticky` is itself a positioned
        // element for the edge-fade overlays below (don't also pass `relative` —
        // tailwind-merge treats both as `position` and drops `sticky`).
        "sticky top-16 z-20 -mx-4 mb-4 border-b border-border/60 bg-background/85 px-4 backdrop-blur sm:-mx-7 sm:px-7",
        className,
      )}
    >
      <div
        ref={containerRef}
        className="flex gap-1.5 overflow-x-auto py-2 [scrollbar-width:none] [-ms-overflow-style:none] [&::-webkit-scrollbar]:hidden"
      >
        {items.map((it) => {
          const isActive = active === it.id;
          return (
            <a
              key={it.id}
              href={`#${it.id}`}
              data-chip-id={it.id}
              onClick={(e) => handleClick(e, it.id)}
              aria-current={isActive ? "true" : undefined}
              className={cn(
                "shrink-0 whitespace-nowrap rounded-full border px-3 py-1 text-[12px] font-medium transition-colors",
                isActive
                  ? "border-primary bg-primary text-primary-foreground"
                  : "border-border bg-background text-muted-foreground hover:border-primary/40 hover:text-foreground",
              )}
            >
              {it.label}
            </a>
          );
        })}
      </div>
      {/* Edge fades: signal "more chips this way" when the rail overflows. Blend
          into the same `bg-background` the sticky nav uses so the effect reads
          as a fade-to-nav, not a coloured band. `pointer-events-none` so the
          overlay never intercepts a chip click at the edges. */}
      {showLeftFade ? (
        <div
          aria-hidden="true"
          className="pointer-events-none absolute inset-y-0 left-0 w-8 bg-gradient-to-r from-background to-transparent"
        />
      ) : null}
      {showRightFade ? (
        <div
          aria-hidden="true"
          className="pointer-events-none absolute inset-y-0 right-0 w-8 bg-gradient-to-l from-background to-transparent"
        />
      ) : null}
    </nav>
  );
}
