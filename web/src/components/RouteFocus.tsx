import { focusFirstAvailable } from "@dossiermd/shared/ui/focus";
import { createContext, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode, type RefCallback, type RefObject } from "react";
import { useLocation } from "react-router-dom";

type RouteFocus = {
  headingRef: RefObject<HTMLHeadingElement | null>;
  fallbackRef: RefObject<HTMLHeadingElement | null>;
  requestHeadingFocus(): void;
  /** Release at teardown, discarding navigation focus when a dialog restored its launcher. */
  deferHeadingFocus(): (discard?: boolean) => void;
  /** A dialog just restored focus to its launcher: drop any heading focus still queued, even when
   *  its hold was released already (a routed editor that opened and closed within one frame). */
  discardHeadingFocus(): void;
  register(node: HTMLHeadingElement | null, previous: HTMLHeadingElement | null): void;
  registerFallback: RefCallback<HTMLHeadingElement>;
  hasHeading: boolean;
};
const noop = () => {};
const outside: RouteFocus = {
  headingRef: { current: null }, fallbackRef: { current: null },
  requestHeadingFocus: noop, deferHeadingFocus: () => noop, discardHeadingFocus: noop, register: noop,
  registerFallback: noop, hasHeading: false,
};
const Context = createContext<RouteFocus>(outside);

/** True when, since the transition began, the destination moved focus to its own target inside
 *  `region` (the archive viewer's exact `?item=`/`?record=` card): that target wins over the heading. */
function destinationOwnsFocus(region: HTMLElement | null | undefined, before: Element | null,
  headings: readonly (HTMLElement | null)[]): boolean {
  const active = region?.ownerDocument.activeElement;
  return !!region && !!active && active !== before && region.contains(active) && !headings.includes(active as HTMLElement);
}

/** The pathname the last unmounted provider showed, for one commit. A route that renders its own
 *  AppShell (Help) swaps the whole shell on navigation: the old DOM, and the focus in it, is gone,
 *  and the new provider never sees a pathname change, so it would leave focus on <body>. */
let retiredShellPath: string | null = null;

export function RouteFocusProvider({ children, regionRef }: {
  children: ReactNode;
  /** The offline viewer's main landmark (viewer/src/shell/RouteFocus.tsx). Web passes none, so its
   *  navigation always focuses the heading. */
  regionRef?: RefObject<HTMLElement | null>;
}) {
  const { pathname } = useLocation();
  const headingRef = useRef<HTMLHeadingElement | null>(null);
  const fallbackRef = useRef<HTMLHeadingElement | null>(null);
  const shellHeading = useRef<HTMLHeadingElement | null>(null);
  const [heading, setHeading] = useState<HTMLHeadingElement | null>(null);
  const [revision, setRevision] = useState(0);
  const previousPath = useRef(pathname);
  const pending = useRef(false);
  const waitingOnHeading = useRef(false);
  const holds = useRef(new Set<object>());
  // Focus as the transition began; only a regionRef consumer reads it (destinationOwnsFocus).
  const transitionFocus = useRef<Element | null>(null);
  const mounted = useRef(true);
  useLayoutEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const wake = useCallback(() => { if (mounted.current) setRevision(v => v + 1); }, []);
  useLayoutEffect(() => {
    // A shell replaced at another pathname is a navigation; the same pathname (a user or unit key
    // change, StrictMode replay) is not and keeps its focus rules.
    if (retiredShellPath !== null && retiredShellPath !== previousPath.current) {
      transitionFocus.current = document.activeElement;
      pending.current = true;
      wake();
    }
    retiredShellPath = null;
    return () => {
      retiredShellPath = previousPath.current;
      queueMicrotask(() => { retiredShellPath = null; });
    };
  }, [wake]);
  const requestHeadingFocus = useCallback(() => {
    transitionFocus.current = document.activeElement;
    pending.current = true;
    wake();
  }, [wake]);
  const deferHeadingFocus = useCallback(() => {
    const token = {}; holds.current.add(token);
    return (discard = false) => {
      if (!holds.current.delete(token)) return;
      if (discard) { pending.current = false; waitingOnHeading.current = false; }
      wake();
    };
  }, [wake]);
  const discardHeadingFocus = useCallback(() => { pending.current = false; waitingOnHeading.current = false; }, []);
  const register = useCallback((node: HTMLHeadingElement | null, previous: HTMLHeadingElement | null) => {
    if (!node && headingRef.current !== previous) return;
    // A slow route may replace the fallback, but must not steal a draft's new focus. A dialog that
    // closed before the page's heading arrived may have put focus on the fallback too.
    const onFallback = !!shellHeading.current && document.activeElement === shellHeading.current;
    if (node && (waitingOnHeading.current || onFallback)) {
      pending.current = onFallback;
      waitingOnHeading.current = false;
    }
    headingRef.current = node;
    fallbackRef.current = node ?? shellHeading.current;
    setHeading(node);
  // Re-register even when React reuses a PageHeader across pathname transitions.
  }, [pathname]);
  const registerFallback = useCallback((node: HTMLHeadingElement | null) => {
    shellHeading.current = node;
    fallbackRef.current = headingRef.current ?? node;
  }, []);
  useLayoutEffect(() => {
    if (previousPath.current === pathname) return;
    previousPath.current = pathname;
    transitionFocus.current = document.activeElement;
    pending.current = true;
    waitingOnHeading.current = false;
    wake();
  }, [pathname, wake]);
  useEffect(() => {
    if (!pending.current || holds.current.size) return;
    const frame = requestAnimationFrame(() => {
      if (!mounted.current || !pending.current || holds.current.size) return;
      // Ordinary route dialogs can also own focus; no polling or DOM-wide heading search.
      if (document.querySelector('[role="dialog"][data-state="open"]')) {
        pending.current = false;
        waitingOnHeading.current = false;
        return;
      }
      if (destinationOwnsFocus(regionRef?.current, transitionFocus.current, [headingRef.current, shellHeading.current])) {
        pending.current = false;
        waitingOnHeading.current = false;
        return;
      }
      const target = focusFirstAvailable([headingRef.current, shellHeading.current]);
      if (target) {
        target.scrollIntoView({ block: "nearest", behavior: "instant" });
        pending.current = false;
        waitingOnHeading.current = target === shellHeading.current;
      }
    });
    return () => cancelAnimationFrame(frame);
  }, [pathname, heading, revision]);
  const value = useMemo(() => ({ headingRef, fallbackRef, requestHeadingFocus, deferHeadingFocus, discardHeadingFocus,
    register, registerFallback, hasHeading: !!heading }),
  [requestHeadingFocus, deferHeadingFocus, discardHeadingFocus, register, registerFallback, heading]);
  return <Context.Provider value={value}>{children}</Context.Provider>;
}

/** The shell's declared heading for a route with none of its own. The offline viewer passes
 *  "Archive" (viewer/src/shell/Shell.tsx); one component for both shells. */
export function RouteFocusFallback({ label = "Health record" }: { label?: string }) {
  const { hasHeading, registerFallback } = useContext(Context);
  return hasHeading ? null : <h1 ref={registerFallback} tabIndex={-1} className="sr-only">{label}</h1>;
}
export function useRouteFocus() { return useContext(Context); }
export function useRouteHeading(): RefCallback<HTMLHeadingElement> {
  const { register } = useContext(Context);
  return useMemo(() => {
    let previous: HTMLHeadingElement | null = null;
    return (node: HTMLHeadingElement | null) => { register(node, previous); previous = node; };
  }, [register]);
}
