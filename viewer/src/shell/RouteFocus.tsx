/**
 * Route focus for the archive: where focus goes after a navigation, and what a dialog falls
 * back to when its launcher is gone.
 *
 * The behaviour is web's (`@/components/RouteFocus`), consumed by source like
 * every other pure web module — one definition, so the copy and the app cannot disagree about
 * which heading a reader lands on. That module imports React, React Router and the shared focus
 * helper only: no provider, no API client, no storage (`build/plugins.ts` would refuse the
 * build if it ever did). What is the viewer's own is said here:
 *
 *   - the shell's main landmark is the destination region, so a target the destination focused
 *     itself (`useOriginalTarget`'s exact `?item=` / `?record=` card) wins over the heading;
 *   - the shell fallback heading reads "Archive", and renders only while the route has
 *     registered no heading of its own.
 */
import type { ReactNode, RefObject } from "react";
import { RouteFocusFallback, RouteFocusProvider, useRouteFocus, useRouteHeading } from "@/components/RouteFocus";

// The shell's declared heading for a route with none of its own is web's one fallback component,
// labelled ARCHIVE_HEADING (Shell.tsx).
export { RouteFocusFallback, useRouteFocus, useRouteHeading };

export const ARCHIVE_HEADING = "Archive";

export function ArchiveRouteFocus({
  regionRef,
  children,
}: {
  regionRef: RefObject<HTMLElement | null>;
  children: ReactNode;
}) {
  return <RouteFocusProvider regionRef={regionRef}>{children}</RouteFocusProvider>;
}
