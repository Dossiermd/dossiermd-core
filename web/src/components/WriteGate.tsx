import type { ReactNode } from "react";
import { useUnitRole } from "@/lib/roles";
import { cn } from "@/lib/utils";
import { useAuth } from "@/providers/AuthProvider";

/**
 * Gate a write trigger (Add/Edit/Delete buttons, dialog triggers) on the caller's role.
 * Two modes:
 * - Demo (`user.is_demo`, checked FIRST — the demo user is also a viewer): render the
 *   control DISABLED-VISIBLE with a sign-up tooltip. Hiding half the product would
 *   undersell it.
 * - Role (default): renders `children` for members and above, else `fallback` (usually
 *   nothing) — so a read-only viewer never sees controls the server would 403.
 * One shared gate, wrapped around trigger sites everywhere; never fork the dialogs.
 */
export function WriteGate({
  children,
  fallback,
  className,
  block = false,
  anyRole = false,
}: {
  children: ReactNode;
  fallback?: ReactNode;
  /** Layout classes for the demo wrapper (e.g. `ml-auto` where the child is a positioned
   * flex item — the wrapper becomes the flex child in demo mode; or `space-y-4` in `block`
   * mode when the gated siblings relied on the parent's vertical rhythm). */
  className?: string;
  /** Set when the gated children are BLOCK content (a section, card, form rows) rather than
   * button triggers: the demo wrapper stays a normal block div so the children keep their
   * own layout — the default inline-flex wrapper (right for buttons) would collapse block
   * children into a shrunk inline row (the demo-mode spacing bug). */
  block?: boolean;
  /** Set when the control acts on the person's own sign-in rather than family data: every role
   * keeps it, and only the shared demo account is gated. */
  anyRole?: boolean;
}) {
  const { canEdit } = useUnitRole();
  const { user } = useAuth();
  if (user?.is_demo) {
    if (block) {
      return (
        <div
          aria-disabled="true"
          title="Read-only demo — create your own account to try this"
          className={cn("cursor-not-allowed opacity-60", className)}
        >
          <div className="pointer-events-none">{children}</div>
        </div>
      );
    }
    return (
      <span
        aria-disabled="true"
        title="Read-only demo — create your own account to try this"
        className={cn("inline-block cursor-not-allowed opacity-60", className)}
      >
        {/* Interaction is blocked on the child side so the tooltip still hovers. The inner
            span is a flex row (gap-2) so MULTIPLE wrapped buttons keep their spacing — a
            bare span would collapse them together (non-demo renders a fragment that inherits
            the parent's gap; the demo wrapper must reproduce it). */}
        <span className="pointer-events-none inline-flex flex-wrap items-center gap-2">
          {children}
        </span>
      </span>
    );
  }
  return canEdit || anyRole ? <>{children}</> : <>{fallback ?? null}</>;
}
