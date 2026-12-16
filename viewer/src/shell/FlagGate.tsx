/**
 * "You hid this page — here it is anyway, if you want it."
 *
 * The nav already drops a section the export-time snapshot hid (`shell/Nav`), but an address
 * is not a menu: a bookmark, a search result or a hand-typed hash lands on the page itself.
 * Rendering it as if it had never been hidden would make the copy look unlike the app it came
 * from; refusing outright would break the archive's own rule that **hiding must never mean
 * unreachable**. So a hidden section says so, and offers the same reveal switch the nav does.
 *
 * Applied once, in `App.tsx`, around every section the registry gives a `flag` — never
 * per-section, so no page can forget it.
 */
import { EyeOff } from "lucide-react";
import type { ReactNode } from "react";
import { useViewerContext } from "~/data/hooks";
import { composeFlags } from "./flags";
import { useReveal } from "./reveal";
import { useRouteHeading } from "./RouteFocus";

export function FlagGate({
  flag,
  label,
  children,
}: {
  /** The feature key gating this section, or undefined for an always-on page. */
  flag?: string;
  label: string;
  children: ReactNode;
}) {
  const ctx = useViewerContext();
  const { reveal, setReveal } = useReveal();
  // No key list is needed: only `flag()` is read here, and `hiddenKeys` (what the nav counts)
  // would walk the whole app nav on every render for nothing.
  const { flag: on } = composeFlags(ctx, reveal, []);
  const headingRef = useRouteHeading();
  if (!flag || on(flag)) return <>{children}</>;
  return (
    <div className="mx-auto max-w-2xl px-2 py-12 text-center">
      <span className="mx-auto mb-3 flex size-12 items-center justify-center rounded-full bg-accent text-accent-foreground">
        <EyeOff className="size-6" aria-hidden />
      </span>
      <h1 ref={headingRef} tabIndex={-1} className="font-serif text-xl font-semibold tracking-tight">{label} was hidden</h1>
      <p className="mx-auto mt-2 max-w-md text-sm text-muted-foreground">
        Whoever exported this archive had this section switched off, so the copy hides it too.
        Nothing was left out of the export — the data is in the archive either way.
      </p>
      <button
        type="button"
        onClick={() => setReveal(true)}
        className="mt-4 rounded-xl bg-primary px-4 py-2 text-sm font-semibold text-primary-foreground transition-opacity hover:opacity-90"
      >
        Show it anyway
      </button>
    </div>
  );
}
