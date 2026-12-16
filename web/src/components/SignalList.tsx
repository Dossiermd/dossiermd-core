import {
  Activity,
  AlertTriangle,
  ArrowDownRight,
  ArrowRight,
  ArrowUpRight,
  CalendarClock,
  CalendarDays,
  Check,
  CircleDashed,
  FileText,
  FlaskConical,
  Pill,
  TrendingUp,
  type LucideIcon,
} from "lucide-react";
import { Link } from "react-router-dom";
import { LoadError } from "@/components/ui/feedback";
import { Sparkline } from "@/components/ui/sparkline";
import { IconTile, SectionLabel, StatusPill, type Tone } from "@/components/ui/section";
import {
  coverageSummary,
  joinPhrases,
  type ChangedSignal,
  type CoverageSource,
  type Signal,
  type SignalDomain,
  type SignalSeverity,
} from "@/lib/signals";
import { cn } from "@/lib/utils";

/**
 * How a signal is drawn — one set of components, reused by the home briefing and the digest.
 *
 * The first cut of this was a uniform list of rows (icon · bold sentence · muted evidence ·
 * "See the chart →"), which is just a database table with nicer strings: every finding got the
 * same weight, nothing was drawn, and ~30% of the pixels went on repeated furniture. This
 * version fixes the FORM:
 *  - the number is typeset as a number, not buried mid-sentence
 *  - a trend claim carries the trend SHAPE beside it, with the reference band shaded
 *  - the whole row is the link, so there's no repeated "See the chart" on every line
 *  - `SignalHero` gives the single most important finding real estate instead of one row of 12
 */

const SEVERITY: Record<
  SignalSeverity,
  { icon: typeof AlertTriangle; text: string; dot: string; spark: "primary" | "ochre" | "destructive" | "sage" | "steel" }
> = {
  urgent: { icon: AlertTriangle, text: "text-destructive", dot: "bg-destructive", spark: "destructive" },
  attention: { icon: AlertTriangle, text: "text-ochre", dot: "bg-ochre", spark: "ochre" },
  watch: { icon: TrendingUp, text: "text-steel", dot: "bg-steel", spark: "steel" },
  info: { icon: CalendarClock, text: "text-muted-foreground", dot: "bg-border", spark: "primary" },
  good: { icon: Check, text: "text-sage", dot: "bg-sage", spark: "sage" },
};

const DELTA_TONE: Record<"good" | "bad" | "neutral", string> = {
  good: "text-sage",
  bad: "text-ochre",
  neutral: "text-muted-foreground",
};

/**
 * "up 27 points on last window" — the clause that turns a number into news.
 *
 * Toned by MEANING, not direction: more time in range is sage even though it's "up"; more days
 * overdue is ochre even though the number also went up. Arrow follows the raw direction so the
 * colour and the glyph can honestly disagree.
 */
export function DeltaChip({ delta }: { delta: NonNullable<ChangedSignal["delta"]> }) {
  // "unchanged on last window" on every row is the wall-of-text problem in miniature: six
  // identical clauses that carry no information. Silence is the default; movement is the news.
  if (delta.value === 0) return null;
  const Arrow = delta.value > 0 ? ArrowUpRight : ArrowDownRight;
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1 whitespace-nowrap text-[12.5px] font-semibold",
        DELTA_TONE[delta.tone],
      )}
    >
      <Arrow className="size-[13px]" aria-hidden="true" />
      {delta.label}
    </span>
  );
}

/** What kind of record a finding is about, drawn on its tile. */
const DOMAIN_ICON: Record<SignalDomain, LucideIcon> = {
  reminders: CalendarClock,
  measurements: Activity,
  regimen: Pill,
  labs: FlaskConical,
  documents: FileText,
  calendar: CalendarDays,
};

/** The tile's tint: severity, except an overdue appointment reads clay as it does on the timeline. */
function tileTone(signal: Signal): { tone: Tone; className?: string } {
  switch (signal.severity) {
    case "urgent":
      return { tone: "clay", className: "bg-destructive/10 text-destructive" };
    case "attention":
      return { tone: signal.domain === "reminders" ? "clay" : "ochre" };
    case "watch":
      return { tone: "steel" };
    case "good":
      return { tone: "sage" };
    case "info":
      return { tone: signal.domain === "documents" ? "teal" : "muted" };
  }
}

/**
 * The compact row: a tile saying what kind of record it is, the sentence, whose it is and the
 * evidence, and on the right the one thing worth a glance — the shape and latest value, an
 * "Overdue" pill, or the action a waiting item needs. All inside one link target.
 */
export function SignalRow({ signal, showMember }: { signal: Signal; showMember?: boolean }) {
  const s = SEVERITY[signal.severity];
  const Icon = DOMAIN_ICON[signal.domain];
  const tile = tileTone(signal);
  const delta = (signal as ChangedSignal).delta;
  const spark = signal.spark && signal.spark.length > 1 ? signal.spark : null;
  const meta = [showMember ? signal.memberName : null, signal.evidence].filter(Boolean).join(" · ");
  const chips = !spark && signal.domain === "labs" ? (signal.details ?? []).slice(0, 3) : [];

  const body = (
    <>
      <IconTile tone={tile.tone} size={42} className={cn("rounded-[13px] [&_svg]:size-[19px]", tile.className)}>
        <Icon aria-hidden="true" />
      </IconTile>
      <span className="min-w-0 flex-1">
        <span className="block text-[15px] font-bold leading-snug text-foreground">{signal.headline}</span>
        {(meta || chips.length > 0) && (
          <span className="mt-1 flex flex-wrap items-center gap-x-1.5 gap-y-1 text-[12.5px] leading-snug text-muted-foreground">
            {meta && <span>{meta}</span>}
            {chips.map((d) => (
              <span key={d.label} className="rounded-full bg-ochre-tint px-2 py-0.5 text-[11.5px] font-bold text-ochre">
                {d.label} {d.value}
              </span>
            ))}
          </span>
        )}
      </span>
      {signal.domain === "reminders" ? (
        <StatusPill className={signal.severity === "urgent" ? "bg-destructive/10 text-destructive" : "bg-clay-tint text-clay"}>
          Overdue
        </StatusPill>
      ) : signal.domain === "documents" && signal.action ? (
        <span className="inline-flex min-h-[40px] shrink-0 items-center rounded-[11px] bg-primary px-4 text-[13px] font-bold text-primary-foreground">
          {signal.action.label}
        </span>
      ) : spark ? (
        <span className="flex shrink-0 flex-col items-end gap-0.5">
          <span className="hidden w-[104px] sm:block" aria-hidden="true">
            <Sparkline values={spark} band={signal.band} tone={s.spark} />
          </span>
          {signal.value && <span className="text-[12.5px] font-bold tabular-nums">{signal.value}</span>}
          {delta && <DeltaChip delta={delta} />}
        </span>
      ) : signal.value ? (
        <span className="shrink-0 text-right">
          <span className="block text-[14px] font-bold tabular-nums">{signal.value}</span>
          {delta && <DeltaChip delta={delta} />}
        </span>
      ) : null}
    </>
  );

  if (!signal.action) {
    return <div className="flex items-center gap-3.5 px-2.5 py-3">{body}</div>;
  }
  return (
    <Link
      to={signal.action.to}
      className="flex items-center gap-3.5 rounded-[14px] px-2.5 py-3 transition-colors hover:bg-muted/60"
    >
      {body}
    </Link>
  );
}

/** The DOM id a signal's row carries, so another surface (the home timeline) can point at it. */
export function signalDomId(signalId: string): string {
  return `signal-${signalId.replace(/[^A-Za-z0-9_-]/g, "_")}`;
}

export function SignalList({
  signals,
  showMember,
  className,
  selectedId,
}: {
  signals: Signal[];
  showMember?: boolean;
  className?: string;
  /** A row to ring as selected — the home timeline's picked marker. */
  selectedId?: string | null;
}) {
  return (
    <div className={cn("-mx-2.5 flex flex-col", className)}>
      {signals.map((sig) => (
        <div
          key={sig.id}
          id={signalDomId(sig.id)}
          data-selected={selectedId === sig.id}
          className={cn(
            "scroll-mt-24 rounded-[14px] transition-[background-color,box-shadow]",
            selectedId === sig.id && "bg-muted/60 shadow-[inset_0_0_0_1.5px_hsl(var(--foreground))]",
          )}
        >
          <SignalRow signal={sig} showMember={showMember} />
        </div>
      ))}
    </div>
  );
}

/**
 * The lead item — one finding given real estate. A digest without a lead is a list; with one it
 * reads like something written for you. Big number, the shape, one sentence, one action.
 */
export function SignalHero({ signal }: { signal: Signal }) {
  const s = SEVERITY[signal.severity];
  const Icon = s.icon;
  const tint =
    signal.severity === "urgent"
      ? "border-destructive/30 bg-destructive/[0.04]"
      : signal.severity === "attention"
        ? "border-ochre/30 bg-ochre-tint"
        : "border-border bg-card";

  return (
    <div className={cn("rounded-xl border p-6", tint)}>
      <div className="flex items-center gap-2">
        <span className={cn("[&_svg]:size-[17px]", s.text)} aria-hidden="true">
          <Icon />
        </span>
        <SectionLabel className="!tracking-[0.1em]">{signal.memberName}</SectionLabel>
      </div>

      <div className="mt-3 flex flex-wrap items-end justify-between gap-x-8 gap-y-4">
        <div className="min-w-[260px] flex-1">
          <p className="font-serif text-[26px] font-semibold leading-[1.15] tracking-tight">
            {signal.headline}
          </p>
          {signal.evidence && (
            <p className="mt-2 text-[14px] leading-snug text-muted-foreground">{signal.evidence}</p>
          )}
        </div>
        {signal.value && (
          <div className="text-right">
            <p className="font-serif text-[44px] font-semibold leading-none tabular-nums">
              {signal.value}
            </p>
            {(signal as ChangedSignal).delta && (
              <p className="mt-2">
                <DeltaChip delta={(signal as ChangedSignal).delta!} />
              </p>
            )}
          </div>
        )}
      </div>

      {signal.spark && signal.spark.length > 1 && (
        <div className="mt-4">
          <Sparkline values={signal.spark} band={signal.band} tone={s.spark} className="h-12" points={60} />
        </div>
      )}

      {/* No series to draw (a lab panel) — show the findings themselves instead of leaving the
          hero as a bare sentence. */}
      {!signal.spark?.length && signal.details && signal.details.length > 0 && (
        <dl className="mt-4 divide-y divide-border/70 border-y border-border/70">
          {signal.details.map((d) => (
            <div key={d.label} className="flex items-baseline justify-between gap-4 py-2">
              <dt className="text-[14px] font-medium">{d.label}</dt>
              <dd className="flex items-baseline gap-3">
                {d.note && <span className="text-[12.5px] text-muted-foreground">{d.note}</span>}
                <span className={cn("font-serif text-[17px] font-semibold tabular-nums", s.text)}>
                  {d.value}
                </span>
              </dd>
            </div>
          ))}
        </dl>
      )}

      {signal.action && (
        <Link
          to={signal.action.to}
          className="mt-4 inline-flex items-center gap-1.5 text-[14px] font-semibold text-primary hover:underline"
        >
          {signal.action.label}
          <ArrowRight className="size-[15px]" aria-hidden="true" />
        </Link>
      )}
    </div>
  );
}

/**
 * The "nothing needs you" state — a real statement, not an empty container, and only as strong
 * as what was checked. `sources` (lib/signals.signalCoverage) is REQUIRED: with nothing to check
 * the honest answer is "not enough logged", not a green tick; otherwise the sentence names what
 * was looked at, so it never claims more than the sweep saw.
 */
export function AllClear({ sources }: { sources: readonly CoverageSource[] }) {
  if (sources.length === 0) {
    return (
      <div className="flex items-start gap-3 rounded-lg border border-border bg-card p-[18px]">
        <span
          className="mt-[1px] shrink-0 text-muted-foreground [&_svg]:size-[20px]"
          aria-hidden="true"
        >
          <CircleDashed />
        </span>
        <div>
          <p className="text-[15px] font-semibold leading-snug">Not enough logged to check yet.</p>
          <p className="mt-1 text-[13px] leading-snug text-muted-foreground">
            Once readings, lab results, medications or appointments are recorded, anything that
            needs you will show here.
          </p>
        </div>
      </div>
    );
  }
  return (
    <div className="flex items-start gap-3 rounded-lg border border-sage/30 bg-sage-tint p-[18px]">
      <span className="mt-[1px] shrink-0 text-sage [&_svg]:size-[20px]" aria-hidden="true">
        <Check />
      </span>
      <div>
        <p className="text-[15px] font-semibold leading-snug">Nothing needs you today.</p>
        <p className="mt-1 text-[13px] leading-snug text-muted-foreground">
          {`Nothing flagged in ${coverageSummary(sources)}. We'll tell you when that changes.`}
        </p>
      </div>
    </div>
  );
}

/**
 * Some of the sweep's reads FAILED (lib/useSignals `failed`), so "nothing needs you" can't be
 * said. Panel: nothing could be listed — takes AllClear's place. `compact`: a one-line note under
 * a list that may be missing items. Fixed copy naming WHAT failed, never the server's message.
 */
export function SignalsUnavailable({
  failed,
  onRetry,
  compact,
}: {
  failed: readonly string[];
  onRetry: () => void;
  compact?: boolean;
}) {
  const what = joinPhrases(failed);
  return compact ? (
    <LoadError
      variant="inline"
      className="mt-3"
      title={`Some records couldn't be loaded (${what}).`}
      description="This list may be incomplete."
      onRetry={onRetry}
    />
  ) : (
    <LoadError
      title="Couldn't check everything."
      description={`We couldn't load your ${what} just now, so we can't say whether anything needs you.`}
      onRetry={onRetry}
    />
  );
}

export function SignalGroupHeader({
  label,
  count,
  action,
}: {
  label: string;
  count?: number;
  action?: React.ReactNode;
}) {
  return (
    <div className="flex items-center justify-between gap-3 pb-1">
      <div className="flex items-center gap-2">
        <SectionLabel className="!tracking-[0.1em]">{label}</SectionLabel>
        {count != null && count > 0 && (
          <span className="rounded-full bg-muted px-2 py-[1px] text-[11px] font-bold tabular-nums text-muted-foreground">
            {count}
          </span>
        )}
      </div>
      {action}
    </div>
  );
}
