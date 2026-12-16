import { type ReactNode, useId } from "react";
import { StatIndex } from "@/components/exercise/StatIndex";
import type { SignalSeverity } from "@/lib/signals";
import { cn } from "@/lib/utils";

/**
 * THE page verdict band — "what this page is telling you", stated as a sentence.
 *
 * Every other domain page in the app opens the same way: a serif title, an "Add X" button, then
 * cards of rows. That reads as a CRUD front-end — the user has to do the interpreting. Exercise
 * is the exception: it opens with a dark ink band that states a CONCLUSION ("Load's balanced — a
 * good week to push.") with the key figures beside it, and it's the one page that feels like a
 * product rather than a table. This is that band, generalised, so Sleep / Nutrition / Labs can
 * each lead with the finding they ALREADY compute client-side instead of burying it.
 *
 * Extracted from `components/exercise/TrainingHero` — same ink surface, same eyebrow → serif
 * headline → hairline {@link StatIndex} rhythm — with the Exercise-specific parts (the minutes
 * ring, the acute:chronic gauge) demoted to the generic `children` slot. TrainingHero is
 * deliberately left alone for now; folding it onto this is a follow-on.
 *
 * Rules that keep it honest:
 *  - **The headline is a sentence, and it carries the whole finding in words.** Colour only ever
 *    reinforces it (rail + dot, both decorative and `aria-hidden`), so the verdict survives
 *    greyscale, colour-blindness and a screen reader. Never encode the conclusion in `tone` alone.
 *  - **It states, it doesn't advise.** Same bar as `lib/signals.ts`: point at a number and where
 *    to look. This is a record, not a clinician.
 *  - **Presentational only.** No queries, no domain knowledge — the page computes the verdict
 *    (it has to: the values are Tier-1, decrypted client-side) and hands over strings.
 *
 * ```tsx
 * <PageVerdict
 *   eyebrow="Last 30 nights"
 *   tone="good"
 *   headline="Consistent sleeper — 7h 32m average."
 *   detail="You're within half an hour of your usual bedtime on 24 of the last 30 nights."
 *   metrics={[
 *     { label: "Average", value: "7h 32m" },
 *     { label: "Quality", value: "81", hint: "/ 100" },
 *     { label: "Nights logged", value: "28 / 30" },
 *   ]}
 * />
 * ```
 *
 * Android/iOS twins to follow once the shape settles on web (the usual parity rule).
 */

/**
 * How alarmed the band looks. The words are {@link SignalSeverity}'s, minus `info` → `neutral`,
 * so the verdict band and the signal sweep speak one language (see {@link verdictToneForSeverity}).
 *
 * `neutral` is the honest default: "we don't have enough to say yet" is a real verdict and must
 * not be dressed up as good news.
 */
export type VerdictTone = "good" | "watch" | "attention" | "urgent" | "neutral";

/** One key figure in the band's right-hand index. `hint` is a small qualifier printed after the
 *  value ("/ 100", "of 7", "+12%") — not a second stat. */
export interface VerdictMetric {
  label: string;
  value: ReactNode;
  hint?: string;
}

/**
 * Tone → accent colour, on the app's editorial palette (no new colours).
 *
 * The ramp is monotone in alarm — sage → ochre → clay → destructive — which is the escalation
 * the Exercise hero's own `LoadGauge` already uses (optimal/sage, off-target/ochre, spike/clay);
 * `steel` is the blue-grey "informational, nothing to conclude" tone. NOTE this deliberately
 * differs from `SignalList`'s row palette, where `watch` is steel and `attention` ochre: a row in
 * a list is a pointer, but a band is a judgement, and a judgement's colours have to escalate in
 * one direction. Worth reconciling in one place eventually — flagged here so it's a decision, not
 * a drift.
 *
 * These are used ONLY on non-text graphics (the rail and the dot), which need 3:1 rather than
 * 4.5:1 — the light theme's accent values sit at ~3.1–4.4:1 on the ink surface, and the dark
 * theme's are brighter still. All *text* in the band is near-white on ink (≥5.8:1), so nothing
 * legible depends on an accent.
 */
const TONE_ACCENT: Record<VerdictTone, string> = {
  good: "bg-sage",
  watch: "bg-ochre",
  attention: "bg-clay",
  urgent: "bg-destructive",
  neutral: "bg-steel",
};

/** Map a swept {@link SignalSeverity} onto a band tone, so a page that leads with its worst
 *  signal doesn't invent a second vocabulary on the way to the hero. */
export function verdictToneForSeverity(severity: SignalSeverity): VerdictTone {
  return severity === "info" ? "neutral" : severity;
}

export function PageVerdict({
  headline,
  eyebrow,
  detail,
  tone = "neutral",
  metrics,
  action,
  children,
  className,
}: {
  /** The verdict, as one sentence. This is the whole point of the component — a label and a
   *  number ("Sleep: 7h 32m") is what every other page already does. */
  headline: string;
  /** Small-caps context for the headline — the window it's true over ("Last 30 nights"). */
  eyebrow?: string;
  /** One supporting clause under the headline: the evidence, so the verdict is checkable. */
  detail?: ReactNode;
  tone?: VerdictTone;
  /** The key figures, set as a hairline index to the right of the headline (wraps below it on
   *  narrow screens). Keep it to ~3 — this is a glance, not a table. */
  metrics?: VerdictMetric[];
  /** Top-right slot for the page's primary action ("Log a night"). Style it for a dark surface. */
  action?: ReactNode;
  /** Slot under the headline for a page-specific instrument — Exercise's load gauge, a macro
   *  bar, a nights strip. Sized by whatever you put in it; pass `tone="dark"` variants. */
  children?: ReactNode;
  className?: string;
}) {
  const headingId = useId();

  return (
    // A labelled landmark whose name IS the verdict, so a screen reader announces the finding on
    // entry rather than "banner".
    <section
      aria-labelledby={headingId}
      className={cn(
        // A fixed ink surface in EVERY theme (light, dark, and both high-contrast variants) —
        // the band is a printed panel, not a card, so it doesn't track --card/--background. That
        // also means its internal contrast is constant and can't be broken by a theme change; the
        // hairline picks up `.high-contrast *`'s forced border colour, which is what makes the
        // panel edge unmistakable in that mode.
        "relative rounded-2xl border border-white/10 bg-[hsl(38_22%_11%)] p-6 pl-7 text-[hsl(40_30%_92%)] sm:p-7 sm:pl-8",
        className,
      )}
    >
      {/* Tone rail — reinforcement only; the headline already says it in words. */}
      <span
        aria-hidden="true"
        className={cn("absolute inset-y-5 left-0 w-1 rounded-r-full", TONE_ACCENT[tone])}
      />

      {(eyebrow || action) && (
        <div className="mb-5 flex flex-wrap items-center justify-between gap-3">
          {eyebrow ? (
            <p className="flex items-center gap-2 text-[11px] font-bold uppercase tracking-[0.14em] text-white/70 [.high-contrast_&]:text-white">
              <span
                aria-hidden="true"
                className={cn("size-2 shrink-0 rounded-full", TONE_ACCENT[tone])}
              />
              {eyebrow}
            </p>
          ) : (
            <span />
          )}
          {action && <div className="flex flex-wrap items-center gap-2">{action}</div>}
        </div>
      )}

      {/* `flex-wrap` + a flex-basis (not a min-width) on the headline column is what makes this
          responsive without a breakpoint: the index sits beside the headline while both fit, drops
          below it when they don't, and `min-w-0` lets a long word wrap instead of overflowing. */}
      <div className="flex flex-wrap items-start gap-x-10 gap-y-6">
        {/* `grow`, not `flex-1` — the latter is the `flex` shorthand and would reset the basis
            back to 0, which is the whole mechanism here. */}
        <div className="min-w-0 grow basis-[16rem]">
          <h2
            id={headingId}
            className="text-balance break-words font-serif text-2xl font-semibold leading-tight text-[hsl(40_34%_95%)] sm:text-[28px]"
          >
            {headline}
          </h2>
          {detail && (
            <p className="mt-2 max-w-[62ch] text-sm leading-snug text-white/70 [.high-contrast_&]:text-white">
              {detail}
            </p>
          )}
          {children && <div className="mt-5">{children}</div>}
        </div>

        {/* The same hairline index the Exercise hero uses — one stat-index implementation, not a
            second one that drifts. (It lives under components/exercise/ only because that's where
            it was born; it should move up here when Exercise adopts this band.) */}
        {metrics && metrics.length > 0 && (
          <StatIndex
            tone="dark"
            className="min-w-0 self-start"
            items={metrics.map((m) => ({
              label: m.label,
              value: m.hint ? (
                <>
                  {m.value}{" "}
                  <span className="text-[12px] font-medium text-white/60">{m.hint}</span>
                </>
              ) : (
                m.value
              ),
            }))}
          />
        )}
      </div>
    </section>
  );
}
