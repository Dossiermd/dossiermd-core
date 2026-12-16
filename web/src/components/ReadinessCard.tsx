import { measurementForComputation } from "@/lib/units";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { ChevronDown } from "lucide-react";
import { api } from "@/lib/api";
import {
  computeReadiness,
  computeResilience,
  type ReadinessBand,
  type ReadinessContributor,
} from "@/lib/readiness";
import { cn, today } from "@/lib/utils";

/**
 * The daily "how recovered are you" tile — the one thing worth opening the app for on a day
 * when nothing happened.
 *
 * Deliberately NOT a bare number. The score is a button that expands into the contributors
 * that produced it, so "why 72?" is always one tap away and the arithmetic is inspectable.
 * That transparency is the whole differentiator against the closed recovery scores; if the
 * expansion ever gets dropped to save space, the feature has lost its point.
 *
 * Renders NOTHING when there isn't enough signal (`computeReadiness` returns null) rather
 * than showing an empty gauge or a guessed number — same contract as the score itself.
 */

/** Days of history fetched to build the personal baseline. Matches BASELINE_WINDOW_DAYS. */
const WINDOW_DAYS = 30;

// Semantic palette, same vocabulary the trend pills use: sage = good, ochre = worth attention,
// steel = informational.
const BAND_TONE: Record<ReadinessBand, string> = {
  primed: "text-sage",
  ready: "text-sage",
  steady: "text-steel",
  take_it_easy: "text-ochre",
};

const BAND_RING: Record<ReadinessBand, string> = {
  primed: "stroke-sage",
  ready: "stroke-sage",
  steady: "stroke-steel",
  take_it_easy: "stroke-ochre",
};

const CONTRIB_TONE: Record<ReadinessContributor["tone"], string> = {
  good: "text-sage",
  bad: "text-ochre",
  neutral: "text-muted-foreground",
};

function isoDaysAgo(n: number): string {
  return new Date(Date.now() - n * 86_400_000).toISOString().slice(0, 10);
}

/** A dependency-free ring gauge. Decorative — the number beside it is the accessible value. */
function Ring({ score, band }: { score: number; band: ReadinessBand }) {
  const r = 26;
  const c = 2 * Math.PI * r;
  return (
    <svg viewBox="0 0 64 64" className="h-16 w-16 shrink-0 -rotate-90" aria-hidden="true">
      <circle cx="32" cy="32" r={r} className="fill-none stroke-border" strokeWidth="6" />
      <circle
        cx="32"
        cy="32"
        r={r}
        className={cn("fill-none transition-[stroke-dashoffset]", BAND_RING[band])}
        strokeWidth="6"
        strokeLinecap="round"
        strokeDasharray={c}
        strokeDashoffset={c * (1 - score / 100)}
      />
    </svg>
  );
}

export function ReadinessCard({ familyId, memberId }: { familyId: string; memberId: string }) {
  const [open, setOpen] = useState(false);
  // Readiness consumes UTC daily inputs; account-zone rendering does not change that policy.
  const start = isoDaysAgo(WINDOW_DAYS);
  const on = today();

  // Queries filter on the first-class metric types. Legacy `other:hrv` rows are relabelled by
  // an earlier migration (which dev applies on startup and prod applies at deploy), and the series-key
  // fold in `seriesRows` still covers any straggler inside a response.
  const hrv = useQuery({
    queryKey: ["measurements", familyId, memberId, "hrv", start],
    queryFn: () =>
      api.listMeasurements(familyId, { member_id: memberId, metric_type: "hrv", start, tz: "UTC" }),
    enabled: !!familyId && !!memberId,
  });
  const restingHr = useQuery({
    queryKey: ["measurements", familyId, memberId, "resting_heart_rate", start],
    queryFn: () =>
      api.listMeasurements(familyId, {
        member_id: memberId,
        metric_type: "resting_heart_rate",
        start,
        tz: "UTC",
      }),
    enabled: !!familyId && !!memberId,
  });
  const sleep = useQuery({
    queryKey: ["sleep-entries", familyId, memberId, start],
    queryFn: () => api.listSleep(familyId, memberId, { start, limit: 40 }),
    enabled: !!familyId && !!memberId,
  });
  const checkin = useQuery({
    queryKey: ["assessments", familyId, memberId, "readiness_checkin"],
    queryFn: () =>
      api.listAssessments(familyId, {
        member_id: memberId,
        questionnaire_key: "readiness_checkin",
      }),
    enabled: !!familyId && !!memberId,
  });

  // Still loading: render nothing rather than a skeleton that may resolve to nothing at all.
  if (hrv.isLoading || restingHr.isLoading || sleep.isLoading) return null;

  const subjective = checkin.data?.find((a) => a.taken_on === on)?.score ?? null;
  const readiness = computeReadiness({
    hrv: hrv.data,
    restingHr: restingHr.data,
    sleep: sleep.data,
    subjective,
    on,
  });
  const excluded = [...hrv.data ?? [], ...restingHr.data ?? []].filter(m => !measurementForComputation(m)).length;
  if (!readiness) return excluded ? <p>{excluded} excluded from calculations — Unit needs review. Readiness unavailable.</p> : null;

  const resilience = computeResilience(hrv.data, on);

  return (
    <div className="mb-6 rounded-2xl border bg-card p-4">
      {excluded > 0 && <p>{excluded} excluded from calculations — Unit needs review.</p>}
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        className="flex w-full items-center gap-4 text-left"
      >
        <div className="relative">
          <Ring score={readiness.score} band={readiness.band} />
          <span
            className={cn(
              "absolute inset-0 grid place-items-center font-serif text-[19px] font-semibold tabular-nums",
              BAND_TONE[readiness.band],
            )}
          >
            {readiness.score}
          </span>
        </div>
        <div className="min-w-0 flex-1">
          <p className="text-[11px] font-semibold uppercase tracking-[0.12em] text-muted-foreground">
            Readiness today
          </p>
          <p className="mt-0.5 truncate font-serif text-[17px] font-semibold leading-snug">
            {readiness.headline}
          </p>
          <p className="mt-0.5 text-[12.5px] text-muted-foreground">
            Based on {readiness.sensors.join(", ")} · tap to see why
          </p>
        </div>
        <ChevronDown
          className={cn(
            "h-4 w-4 shrink-0 text-muted-foreground transition-transform",
            open && "rotate-180",
          )}
          aria-hidden="true"
        />
      </button>

      {open && (
        <div className="mt-4 border-t pt-3">
          <ul className="flex flex-col gap-2.5">
            {readiness.contributors.map((c) => (
              <li key={c.key} className="flex items-baseline justify-between gap-3 text-[13px]">
                <span className="min-w-0">
                  <span className="font-medium">{c.label}</span>{" "}
                  <span className="text-muted-foreground">— {c.detail}</span>
                </span>
                {/* Rounded HERE, not in the module: the weighted average uses the precise
                    sub-scores, so rounding upstream would nudge the headline number. */}
                <span className={cn("shrink-0 font-semibold tabular-nums", CONTRIB_TONE[c.tone])}>
                  {Math.round(c.score)}
                </span>
              </li>
            ))}
          </ul>
          <p className="mt-3 text-[12px] leading-relaxed text-muted-foreground">
            Each signal is scored out of 100 against your own recent normal, then weighted and
            averaged. Sitting exactly at your baseline scores 70 — that's a normal day, not a
            warning. Computed on this device.
          </p>
          {resilience && (
            <p className="mt-2 text-[12.5px]">
              <span className="font-medium">This week: </span>
              <span className="text-muted-foreground">
                {resilience.headline.toLowerCase()} (HRV varied {resilience.cvPercent}% across{" "}
                {resilience.nights} nights).
              </span>
            </p>
          )}
        </div>
      )}
    </div>
  );
}
