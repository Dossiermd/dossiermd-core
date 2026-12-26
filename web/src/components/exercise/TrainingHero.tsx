import type { ReactNode } from "react";
import { useRouteHeading } from "@/components/RouteFocus";
import { LoadGauge } from "./LoadGauge";
import { StatIndex } from "./StatIndex";

/**
 * The Exercise hub's "instrument" hero — a deep-ink band carrying the week at a glance:
 * a progress ring, a plain-language headline, the acute:chronic {@link LoadGauge}, and a
 * hairline {@link StatIndex}. One shared component across every view; each view supplies its
 * own ring metric, headline and stats (Strength → sets/volume, Cardio → distance, …).
 *
 * Android/iOS twins to follow (tracked as an issue).
 */
export function TrainingHero({
  eyebrow,
  headline,
  as = "h2",
  ringValue,
  ringMax,
  ringUnit,
  load,
  note,
  stats,
  topLeft,
  actions,
}: {
  eyebrow: string;
  headline: string;
  as?: "h1" | "h2";
  ringValue: number;
  ringMax: number;
  ringUnit: string;
  load: { ratio: number | null; building: boolean } | null;
  note?: string;
  stats: { label: string; value: string }[];
  /** Slot rendered at the hero's top-left — e.g. the day navigator. */
  topLeft?: ReactNode;
  /** Slot rendered at the hero's top-right — e.g. Start workout / Log actions. */
  actions?: ReactNode;
}) {
  const Heading = as;
  const routeHeading = useRouteHeading();
  const pct = ringMax > 0 ? Math.min(1, ringValue / ringMax) : 0;
  const r = 34;
  const circ = 2 * Math.PI * r;

  return (
    <section
      aria-label={eyebrow}
      className="ink-band rounded-2xl bg-[hsl(38_22%_11%)] p-6 text-[hsl(40_30%_92%)] sm:p-7"
    >
      {(topLeft || actions) && (
        <div className="mb-6 flex flex-wrap items-center justify-between gap-3">
          <div className="flex min-w-0 items-center gap-3">{topLeft}</div>
          {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
        </div>
      )}
      <div className="flex flex-wrap items-center gap-x-7 gap-y-6">
        {/* Progress ring */}
        <div className="relative shrink-0" aria-hidden>
          <svg width="96" height="96" viewBox="0 0 96 96" className="-rotate-90">
            <circle cx="48" cy="48" r={r} fill="none" strokeWidth="6" className="stroke-white/10" />
            <circle
              cx="48"
              cy="48"
              r={r}
              fill="none"
              strokeWidth="6"
              strokeLinecap="round"
              strokeDasharray={circ}
              strokeDashoffset={circ * (1 - pct)}
              className="stroke-[hsl(var(--teal-bright))]"
            />
          </svg>
          <span className="absolute inset-0 grid place-items-center text-center leading-none">
            <span>
              <span className="block font-serif text-2xl font-semibold tabular-nums text-white">
                {Math.round(ringValue)}
              </span>
              <span className="mt-1 block text-[9px] uppercase tracking-wide text-white/55">
                of {ringMax} {ringUnit}
              </span>
            </span>
          </span>
        </div>

        {/* Headline + load gauge */}
        <div className="min-w-[240px] flex-1">
          <p className="text-[11px] font-bold uppercase tracking-[0.14em] text-sage">{eyebrow}</p>
          <Heading
            ref={as === "h1" ? routeHeading : undefined}
            tabIndex={as === "h1" ? -1 : undefined}
            className="mt-1.5 font-serif text-2xl font-semibold leading-tight text-[hsl(40_34%_95%)] sm:text-[28px]"
          >
            {headline}
          </Heading>
          {load && (
            <div className="mt-4 max-w-sm">
              <LoadGauge ratio={load.ratio} building={load.building} tone="dark" />
              {note && <p className="mt-2 text-[13px] leading-snug text-white/55">{note}</p>}
            </div>
          )}
        </div>

        {stats.length > 0 && <StatIndex items={stats} tone="dark" className="self-start" />}
      </div>
    </section>
  );
}
