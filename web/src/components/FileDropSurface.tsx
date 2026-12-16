import { Upload } from "lucide-react";
import { useEffect, useState, type DragEvent, type ReactNode } from "react";
import { buttonVariants } from "@/components/ui/button";
import { Spinner } from "@/components/ui/feedback";
import { cn } from "@/lib/utils";

/**
 * True when the viewer is on a touch/pen pointer.
 *
 * ONE media rule — `(pointer: coarse)` — deliberately NOT a width breakpoint: "drop a file"
 * is meaningless on a phone whatever its width, and a narrow desktop window still has a
 * mouse. Tailwind 3 (web/package.json) has no `pointer-coarse:` variant, and rendering both
 * headlines with one CSS-hidden would put two copies of the text in the accessibility tree —
 * so this is a matchMedia subscription instead. Kept next to its only caller rather than in
 * web/src/lib/, which is the archive viewer's module graph (viewer/build/plugins.ts).
 */
export function useCoarsePointer(): boolean {
  const [coarse, setCoarse] = useState(false);
  useEffect(() => {
    const mq = window.matchMedia?.("(pointer: coarse)");
    if (!mq) return;
    setCoarse(mq.matches);
    const onChange = (e: MediaQueryListEvent) => setCoarse(e.matches);
    mq.addEventListener?.("change", onChange);
    return () => mq.removeEventListener?.("change", onChange);
  }, []);
  return coarse;
}

/**
 * The hero's file drop / choose surface — the single new component in the Import data
 * rebuild. Web-only by design (Android has `GetContent`, iOS has `.fileImporter`, and both
 * already reach the cloud storage where exports actually live), which makes it a
 * SUBSTITUTION, not a cross-platform parity gap.
 *
 * Accessibility, all essential:
 * - a real `<input type="file">` is the keyboard path. It is `sr-only` (focusable), never
 *   `hidden`/`display:none` (not focusable), and carries a fixed `aria-label` so its name
 *   can't drift with the surrounding copy.
 * - the `<label>` for that input is the inner `max-w-[46ch] p-2` content column (icon,
 *   headline, "Choose a file"), not the full `p-8` card — so a pointer user can click the
 *   icon/text/button but not the outer padding ring.
 * - the input is the label's `peer`, so keyboard focus paints a visible ring on the card.
 * - the "Choose a file" affordance is a styled `<span>`, not a nested `<button>` — a button
 *   inside a label is a nested-interactive a11y failure.
 *
 * The input's value is reset on every change so re-picking the SAME export still fires
 * (the idiom `DataExportPage.tsx` uses for archive import).
 *
 * Drag-over state is never colour-only (WCAG 1.4.1): the headline itself swaps to
 * "Release to add this file" while a drag is over the surface, in addition to the
 * border/background colour change — so the state is legible without colour
 * perception (colourblindness, a monochrome display). Both changes are instant
 * (no new transition is introduced beyond the pre-existing `transition-colors`,
 * which is already zeroed under `prefers-reduced-motion: reduce` by the global
 * rule in `index.css`).
 */
export function FileDropSurface({
  accept,
  hint,
  disabled = false,
  busy = false,
  onFile,
}: {
  /** The `accept` list — data-driven by the page's format registry, never hardcoded here. */
  accept: string;
  /** The one-line "CSV, ZIP or XML · up to N MB" note. N comes from the server. */
  hint: ReactNode;
  disabled?: boolean;
  /** A preview is in flight: swap the glyph for a spinner and refuse new files. */
  busy?: boolean;
  onFile: (file: File) => void;
}) {
  const coarse = useCoarsePointer();
  const [over, setOver] = useState(false);
  const inert = disabled || busy;
  // Drag-over is signalled by more than colour: the headline itself changes (see the
  // component doc comment) so the state reads without colour perception.
  const headline = over
    ? "Release to add this file"
    : coarse
      ? "Choose a health export"
      : "Drop a health export here";

  const take = (file: File | null | undefined) => {
    if (inert || !file) return;
    onFile(file);
  };

  const onDrop = (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    setOver(false);
    take(e.dataTransfer?.files?.[0]);
  };

  return (
    <div
      onDragOver={(e) => {
        if (inert) return;
        e.preventDefault();
        setOver(true);
      }}
      onDragLeave={() => setOver(false)}
      onDrop={onDrop}
      className={cn(
        "rounded-xl border border-dashed p-8 text-center transition-colors",
        over ? "border-primary bg-accent" : "border-border bg-muted/40",
        inert && "opacity-60",
      )}
    >
      <input
        id="import-file"
        type="file"
        accept={accept}
        aria-label="Choose a health export file"
        disabled={inert}
        className="peer sr-only"
        onChange={(e) => {
          const picked = e.target.files?.[0] ?? null;
          e.target.value = ""; // re-picking the same export must still fire
          take(picked);
        }}
      />
      <label
        htmlFor="import-file"
        className={cn(
          "mx-auto flex max-w-[46ch] flex-col items-center gap-3 rounded-xl p-2",
          "peer-focus-visible:ring-2 peer-focus-visible:ring-ring peer-focus-visible:ring-offset-2 peer-focus-visible:ring-offset-background",
          inert ? "cursor-not-allowed" : "cursor-pointer",
        )}
      >
        <span
          className="grid size-12 place-items-center rounded-full bg-accent text-primary [&_svg]:size-5"
          aria-hidden="true"
        >
          {busy ? <Spinner decorative className="size-5 text-primary" /> : <Upload />}
        </span>
        <span className="font-serif text-[22px] font-medium leading-tight tracking-tight">
          {headline}
        </span>
        <span className={cn(buttonVariants({ variant: "outline" }), "pointer-events-none")}>
          {busy ? "Reading your file…" : "Choose a file"}
        </span>
        <span className="text-[13px] text-muted-foreground">{hint}</span>
      </label>
    </div>
  );
}
