import { Check } from "lucide-react";
import { HomeCard } from "@/components/home/HomeCard";
import type { Lookback } from "@/lib/homeTimeline";
import type { Signal } from "@/lib/signals";

/**
 * New / still going / cleared up over the look-back — the digest's diff (`diffSignals`) as one
 * card. Counts come from the same result the timeline draws, so the two never disagree. With
 * nothing to compare it says why (nothing logged, or a read failed), never a row of zeros.
 */
export function WhatChanged({
  fresh,
  ongoing,
  resolved,
  lookback,
  checked,
  incomplete,
  showMember,
}: {
  fresh: number;
  ongoing: number;
  resolved: Signal[];
  lookback: Lookback;
  /** The sweep had something to check (lib/signals.signalCoverage). */
  checked: boolean;
  incomplete: boolean;
  showMember: boolean;
}) {
  const total = fresh + ongoing + resolved.length;
  const parts = [
    { n: fresh, label: "new", bar: "bg-foreground", figure: "text-foreground" },
    { n: ongoing, label: "still going", bar: "bg-muted-foreground/50", figure: "text-muted-foreground" },
    { n: resolved.length, label: "cleared up", bar: "bg-sage", figure: "text-sage" },
  ];
  return (
    <HomeCard title="What changed" meta={`Last ${lookback} days`}>
      {total === 0 ? (
        <p className="text-[14px] text-muted-foreground">
          {incomplete
            ? "Some records couldn't be loaded, so changes may be missing."
            : checked
              ? `Nothing new, still going or cleared up in the last ${lookback} days.`
              : "Not enough logged to compare yet."}
        </p>
      ) : (
        <>
          <div aria-hidden="true" className="mt-2 flex h-3 gap-1">
            {parts.filter((p) => p.n > 0).map((p) => (
              <div key={p.label} className={`${p.bar} rounded-full`} style={{ flexGrow: p.n }} />
            ))}
          </div>
          <dl className="mt-2 grid grid-cols-3 gap-2">
            {parts.map((p) => (
              <div key={p.label} className="flex flex-row-reverse items-baseline justify-end gap-2">
                <dt className="text-[12.5px] font-semibold text-foreground/75">{p.label}</dt>
                <dd className={`font-serif text-[24px] font-semibold leading-tight tabular-nums ${p.figure}`}>{p.n}</dd>
              </div>
            ))}
          </dl>
          {resolved.length > 0 && (
            <div className="mt-4 rounded-2xl bg-sage-tint p-3.5">
              <p className="pb-1.5 text-[11px] font-bold uppercase tracking-[0.12em] text-sage">Cleared up</p>
              <ul className="flex flex-col gap-2.5">
                {resolved.map((s) => (
                  <li key={s.id} className="flex items-start gap-2.5 text-[14px]">
                    <span className="mt-px flex size-[22px] shrink-0 items-center justify-center rounded-full bg-sage text-background" aria-hidden="true">
                      <Check className="size-3" strokeWidth={3.2} />
                    </span>
                    <span>
                      {showMember && <span className="font-bold">{s.memberName} · </span>}
                      {s.headline}
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          )}
          {incomplete && (
            <p className="mt-3 text-[12.5px] text-muted-foreground">
              Some records couldn't be loaded, so these counts may be missing things.
            </p>
          )}
        </>
      )}
    </HomeCard>
  );
}
