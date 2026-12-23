import { useEffect, useRef, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { BlurredPreview, type SampleKind } from "@/components/ui/feedback";
import {
  useMarkOnboarding,
  useOnboardingStatus,
  useShouldShowSetup,
} from "@/lib/onboarding";
import { useUnitRole } from "@/lib/roles";

/**
 * First-run setup layer for a page — the onboarding twin of `BlurredPreview` (built on top of
 * it). Shown ONCE, only while the page has no data yet, the caller can edit, and
 * `onboarding[pageKey]` is unset. It offers a focused title + one-line description, a primary
 * CTA (the page's EXISTING add/goal dialog, reused — never a new one) and a "Skip for now"
 * secondary. It marks the key "done" the moment the first item appears (empty → non-empty) or
 * when the primary flow reports success (the function-form `action` receives a `markDone`
 * callback, used where creating the item doesn't flip `empty` — e.g. saving a nutrition goal),
 * and "skipped" on Skip — so it never shows again (synced across devices). Android twin:
 * `PageSetup` in `ui/PageSetup.kt`.
 *
 * The host page renders this UNCONDITIONALLY (it self-hides) so it stays mounted across the
 * empty → non-empty transition, and hides its own normal empty state via `useShouldShowSetup`.
 */
export function PageSetup({
  pageKey,
  icon,
  title,
  description,
  sample = "list",
  empty,
  action,
  onSkip,
}: {
  pageKey: string;
  icon: ReactNode;
  title: string;
  description: string;
  sample?: SampleKind | ReactNode;
  /** True while the page still has no real data. */
  empty: boolean;
  /** The primary CTA (an existing add/goal dialog trigger). The function form receives a
   *  `markDone` to wire into the dialog's own success callback, for flows where creating the
   *  first item doesn't flip `empty` (e.g. saving a nutrition goal). */
  action: ReactNode | ((markDone: () => void) => ReactNode);
  /** Called on "Skip for now", for a page that must open even when the skip can't be saved. */
  onSkip?: () => void;
}) {
  const { canEdit } = useUnitRole();
  const status = useOnboardingStatus(pageKey);
  const mark = useMarkOnboarding();
  const show = useShouldShowSetup(pageKey, empty);

  const marked = useRef(false);
  const wasEmpty = useRef(false);
  const markDone = () => {
    if (marked.current) return;
    marked.current = true;
    void mark(pageKey, "done");
  };

  // Mark "done" once the first item appears while the setup was showing (empty → non-empty).
  // Guarded so an existing account (data present from the first render) is never auto-marked.
  useEffect(() => {
    if (!canEdit || status) return;
    if (empty) {
      wasEmpty.current = true;
    } else if (wasEmpty.current) {
      markDone();
    }
    // markDone/mark are stable enough; only the empty transition should re-run this.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [canEdit, status, empty]);

  if (!show) return null;

  const primary = typeof action === "function" ? action(markDone) : action;
  return (
    <BlurredPreview
      icon={icon}
      title={title}
      description={description}
      sample={sample}
      action={
        <div className="flex flex-col items-center gap-2">
          {primary}
          <Button variant="ghost" size="sm" onClick={() => { void mark(pageKey, "skipped"); onSkip?.(); }}>
            Skip for now
          </Button>
        </div>
      }
    />
  );
}
