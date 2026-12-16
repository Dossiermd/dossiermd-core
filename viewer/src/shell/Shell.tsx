/**
 * The chrome every section renders inside: sidebar, banner, header, content.
 *
 * A deliberately smaller relative of web's `AppShell` — no account menu, no quick-add, no
 * notification badges, because none of those mean anything in a copy. What it keeps is the
 * shape of the app (same groups, same order, same tokens) so a reader recognises where they
 * are, plus the three controls an offline reader actually needs: who they're looking at,
 * search, and light/dark.
 *
 * Focus follows web's shell: a navigation focuses the destination's heading, a
 * dismissed search or drawer returns to the button that opened it, and a dialog whose launcher
 * is gone falls back to the route heading — never to the page body. The drawer is the shared
 * `Dialog`, so it traps focus and keeps the page behind it inert; only one navigation is ever
 * exposed (the sidebar from `md`, the drawer below it).
 */
import { BrandMark } from "@dossiermd/shared/brand/BrandMark";
import { Menu, Printer, Search, X } from "lucide-react";
import { useEffect, useRef, useState, type RefObject } from "react";
import { Link, Outlet, useLocation } from "react-router-dom";
import { Dialog, DialogContent, DialogTitle } from "@dossiermd/shared/ui/dialog";
import { focusFirstAvailable } from "@dossiermd/shared/ui/focus";
import { useBoot } from "~/data/hooks";
import { useMemberScope } from "~/data/scope";
import { ArchiveBanner } from "./ArchiveBanner";
import { Nav } from "./Nav";
import { ARCHIVE_HEADING, ArchiveRouteFocus, RouteFocusFallback, useRouteFocus } from "./RouteFocus";
import { SearchDialog } from "./SearchDialog";
import { ThemeToggle } from "./ThemeToggle";

/** The stored marker for "everyone" — a `<select>` has no null value. */
const EVERYONE = "__everyone__";

/** The sidebar replaces the drawer from Tailwind's `md` (the viewer's breakpoint, not web's `lg`). */
const DESKTOP = "(min-width:768px)";

function Brand({ family, onNavigate }: { family: string; onNavigate?: () => void }) {
  return (
    <Link to="/" onClick={onNavigate} className="flex items-center gap-2.5 px-1" aria-label={`${family} archive home`}>
      <BrandMark boxed size={36} />
      <span className="min-w-0">
        <span className="block truncate text-[15px] font-semibold leading-tight tracking-tight">
          {family}
        </span>
        <span className="block text-[11px] leading-tight text-ink-3">archive</span>
      </span>
    </Link>
  );
}

/** Who the sections are about. "Everyone" is an explicit choice, not the absence of one. */
function ScopePicker() {
  const { members, memberId, setMemberId } = useMemberScope();
  if (members.length < 2) return null;
  return (
    <select
      aria-label="Show data for"
      value={memberId ?? EVERYONE}
      onChange={(event) =>
        setMemberId(event.target.value === EVERYONE ? null : event.target.value)
      }
      className="h-11 max-w-[10rem] truncate rounded-xl border border-border bg-card px-2.5 text-[12.5px] font-semibold text-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring"
    >
      <option value={EVERYONE}>Everyone</option>
      {members.map((member) => (
        <option key={member.id} value={member.id}>
          {member.display_name}
        </option>
      ))}
    </select>
  );
}

export function Shell() {
  // The main landmark is the destination region: route focus lets a target the destination
  // focused itself (an exact `?item=` card) win over the heading.
  const main = useRef<HTMLElement>(null);
  return (
    <ArchiveRouteFocus regionRef={main}>
      <ShellContent main={main} />
    </ArchiveRouteFocus>
  );
}

function ShellContent({ main }: { main: RefObject<HTMLElement | null> }) {
  const boot = useBoot();
  const [mobileOpen, setMobileOpen] = useState(false);
  const [searchOpen, setSearchOpen] = useState(false);
  const menuButton = useRef<HTMLButtonElement>(null);
  const searchButton = useRef<HTMLButtonElement>(null);
  const desktopNav = useRef<HTMLElement>(null);
  const drawerReturn = useRef<HTMLElement | null>(null);
  const drawerNavigating = useRef(false);
  const releaseDrawer = useRef<((discard?: boolean) => void) | null>(null);
  const { fallbackRef, requestHeadingFocus, deferHeadingFocus } = useRouteFocus();
  const family = boot?.manifest.family.name ?? "This archive";

  // A link chosen in the drawer is a navigation: the destination heading takes focus, not Open menu.
  const closeDrawerForNavigation = () => {
    drawerNavigating.current = true;
    setMobileOpen(false);
  };
  // Browser Back (or a typed hash) while the drawer is open is a navigation too.
  const location = useLocation();
  // The page the drawer opened over. A link to that same page (the brand on "/", the current
  // row) changes no route, so route focus has no heading to give: that close is a plain dismissal
  // and returns to Open menu.
  const currentPath = useRef(location.pathname);
  currentPath.current = location.pathname;
  const drawerOpenedOn = useRef<string | null>(null);
  const previousLocation = useRef(location);
  useEffect(() => {
    if (previousLocation.current !== location && mobileOpen) closeDrawerForNavigation();
    previousLocation.current = location;
  }, [location, mobileOpen]);
  // Twin: web AppShell's breakpoint lifecycle. Crossing to the sidebar closes a stale drawer and
  // hands focus to the visible active row; crossing back moves focus out of the now-hidden sidebar.
  useEffect(() => {
    const desktop = globalThis.matchMedia?.(DESKTOP);
    if (!desktop) return;
    // Chrome can blur a row that just became display:none (focus fixup) BEFORE the media query
    // reports its change, so "the sidebar held focus" is the last focusin, not only activeElement.
    let sidebarHeldFocus = false;
    // The same fixup in the other direction: a closed drawer's trigger becomes display:none when
    // the viewport widens, and Chrome may drop its focus before the change is reported.
    let menuHeldFocus = false;
    const trackFocus = (event: FocusEvent) => {
      sidebarHeldFocus = !!desktopNav.current?.contains(event.target as Node | null);
      menuHeldFocus = event.target === menuButton.current;
    };
    document.addEventListener("focusin", trackFocus);
    const changeLayout = () => {
      if (!desktop.matches) {
        const active = document.activeElement;
        const lostWithSidebar = desktopNav.current?.contains(active)
          || (sidebarHeldFocus && (active === null || active === document.body));
        if (lostWithSidebar) focusFirstAvailable([menuButton.current, fallbackRef.current]);
        return;
      }
      drawerReturn.current = desktopNav.current?.querySelector<HTMLElement>('[aria-current="page"]') ?? fallbackRef.current;
      // A dismissed drawer has no further close event to move its now-hidden trigger's focus.
      const active = document.activeElement;
      if (active === menuButton.current || (menuHeldFocus && (active === null || active === document.body))) {
        focusFirstAvailable([drawerReturn.current, fallbackRef.current]);
      }
      setMobileOpen(false);
    };
    desktop.addEventListener("change", changeLayout);
    return () => {
      desktop.removeEventListener("change", changeLayout);
      document.removeEventListener("focusin", trackFocus);
    };
  }, [fallbackRef]);
  useEffect(() => () => { releaseDrawer.current?.(); }, []);

  return (
    <div className="min-h-screen bg-background">
      <a href="#main" className="skip-link print:hidden">
        Skip to content
      </a>

      {/* Sidebar — a drawer under md, where there isn't room for it. Dropped when printing:
          the Report page is a handout, and a handout has no navigation. */}
      <aside ref={desktopNav} className="fixed inset-y-0 left-0 hidden w-64 flex-col border-r border-border bg-sidebar px-3.5 py-[18px] md:flex print:hidden">
        <Brand family={family} />
        <div className="mt-4 flex min-h-0 flex-1 flex-col">
          <Nav />
        </div>
      </aside>

      <Dialog open={mobileOpen} onOpenChange={setMobileOpen} returnFocusRef={drawerReturn} fallbackFocusRef={fallbackRef}>
        <DialogContent
          hideClose
          aria-describedby={undefined}
          className="inset-y-0 left-0 flex h-dvh max-h-dvh w-64 max-w-[calc(100%-2rem)] translate-x-0 translate-y-0 flex-col gap-0 overflow-hidden rounded-none border-r bg-sidebar px-4 py-5 data-[state=open]:animate-none print:hidden"
          onCloseAutoFocus={(event) => {
            const navigated = drawerNavigating.current && currentPath.current !== drawerOpenedOn.current;
            drawerNavigating.current = false;
            if (navigated) {
              event.preventDefault();
              requestHeadingFocus();
            }
            releaseDrawer.current?.(!navigated);
            releaseDrawer.current = null;
          }}
        >
          <DialogTitle className="sr-only">Navigation</DialogTitle>
          <div className="flex items-center justify-between gap-2">
            <Brand family={family} onNavigate={closeDrawerForNavigation} />
            <button
              type="button"
              onClick={() => setMobileOpen(false)}
              aria-label="Close menu"
              className="flex size-11 min-h-[44px] min-w-[44px] shrink-0 items-center justify-center rounded-xl text-muted-foreground transition-colors hover:bg-accent/60 hover:text-foreground"
            >
              <X className="size-[18px]" aria-hidden />
            </button>
          </div>
          <div className="mt-5 flex min-h-0 flex-1 flex-col">
            <Nav onNavigate={closeDrawerForNavigation} />
          </div>
        </DialogContent>
      </Dialog>

      <div className="md:pl-64 print:pl-0">
        {/* The banner rides with the header so the two stack instead of overlapping. */}
        <div className="sticky top-0 z-30 print:hidden">
          <ArchiveBanner />
          {/* 44 px controls; the row wraps rather than overflowing at 320 px. */}
          <header className="flex min-h-16 flex-wrap items-center gap-2 border-b border-border bg-background/90 px-4 py-2 backdrop-blur sm:px-7">
            <button
              ref={menuButton}
              type="button"
              onClick={() => {
                drawerNavigating.current = false;
                drawerOpenedOn.current = currentPath.current;
                drawerReturn.current = menuButton.current;
                releaseDrawer.current?.();
                releaseDrawer.current = deferHeadingFocus();
                setMobileOpen(true);
              }}
              aria-label="Open menu"
              className="flex size-11 min-h-[44px] min-w-[44px] shrink-0 items-center justify-center rounded-xl text-muted-foreground transition-colors hover:bg-accent/60 hover:text-foreground md:hidden"
            >
              <Menu className="size-[18px]" aria-hidden />
            </button>
            <ScopePicker />
            <span className="flex-1" />
            <button
              ref={searchButton}
              type="button"
              onClick={() => setSearchOpen(true)}
              aria-label="Search this archive"
              title="Search this archive (Ctrl/⌘ K)"
              className="flex h-11 min-w-[44px] shrink-0 items-center justify-center gap-2 rounded-xl border border-border bg-card px-2.5 text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
            >
              <Search className="size-[18px]" aria-hidden />
              <span className="hidden text-[12.5px] font-medium sm:inline">Search</span>
            </button>
            <Link
              to="/report"
              aria-label="Print report"
              title="Print report"
              className="flex h-11 min-w-[44px] shrink-0 items-center justify-center gap-2 rounded-xl border border-border bg-card px-2.5 text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
            >
              <Printer className="size-[18px]" aria-hidden />
              <span className="hidden text-[12.5px] font-medium sm:inline">Print report</span>
            </Link>
            <ThemeToggle />
          </header>
        </div>

        <main ref={main} id="main" className="px-4 py-6 sm:px-7 print:p-0">
          <RouteFocusFallback label={ARCHIVE_HEADING} />
          <Outlet />
        </main>
      </div>

      <SearchDialog open={searchOpen} onOpenChange={setSearchOpen} destinationRef={main} launcherRef={searchButton} />
    </div>
  );
}
