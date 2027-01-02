import { Loader2 } from "lucide-react";
import { useEffect, useId, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { sanitizeRequestId, type ReadFailure } from "@/lib/readFailure";
import { readFailureMessage } from "@/lib/readState";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";

// `decorative` suppresses the screen-reader announcement — use it when the spinner sits next
// to its own visible/labelled text (a button's "Saving…", LoadingScreen's "Loading…") to avoid
// a double announcement. Standalone spinners default to an announced live `status`.
export function Spinner({
  className,
  decorative = false,
}: {
  className?: string;
  decorative?: boolean;
}) {
  return (
    <Loader2
      role={decorative ? undefined : "status"}
      aria-label={decorative ? undefined : "Loading"}
      aria-hidden={decorative || undefined}
      className={cn("size-5 animate-spin text-muted-foreground", className)}
    />
  );
}

export function LoadingScreen({ label = "Loading…" }: { label?: string }) {
  return (
    <div
      role="status"
      className="flex min-h-64 flex-col items-center justify-center gap-3 text-muted-foreground"
    >
      <Spinner decorative className="size-7" />
      <p className="text-sm">{label}</p>
    </div>
  );
}

/**
 * A single shimmering placeholder block — the building block for loading states. It shows the
 * *shape* of content that's coming, never fake data (unlike `BlurredPreview`, which is a
 * first-run empty state over blurred sample visuals). Decorative — the `role="status"` cue
 * lives on the `PageSkeleton` wrapper.
 */
export function Skeleton({
  className,
  style,
}: {
  className?: string;
  style?: CSSProperties;
}) {
  return (
    <div className={cn("animate-pulse rounded-md bg-muted", className)} style={style} aria-hidden />
  );
}

/** The loading placeholders a page shows while its API call is in flight. `kind` picks a
 *  layout that mirrors the real content so the swap to data barely shifts the page. */
export type SkeletonKind = "list" | "cards" | "chart" | "table" | "form";

function SkeletonCardShell({ children }: { children: ReactNode }) {
  return <div className="rounded-2xl border bg-card p-4 shadow-card">{children}</div>;
}

function ListSkeleton({ rows }: { rows: number }) {
  return (
    <SkeletonCardShell>
      <div className="divide-y divide-border">
        {Array.from({ length: rows }).map((_, i) => (
          <div key={i} className="flex items-center gap-3 py-3">
            <Skeleton className="size-10 shrink-0 rounded-full" />
            <div className="min-w-0 flex-1 space-y-2">
              <Skeleton className="h-3" style={{ width: `${70 - (i % 3) * 12}%` }} />
              <Skeleton className="h-2.5 w-1/3" />
            </div>
            <Skeleton className="h-6 w-14 rounded-full" />
          </div>
        ))}
      </div>
    </SkeletonCardShell>
  );
}

function CardsSkeleton({ rows }: { rows: number }) {
  return (
    <div className="grid gap-4 [grid-template-columns:repeat(auto-fit,minmax(min(100%,320px),1fr))]">
      {Array.from({ length: rows }).map((_, i) => (
        <SkeletonCardShell key={i}>
          <Skeleton className="h-4 w-1/2" />
          <Skeleton className="mt-3 h-3 w-3/4" />
          <Skeleton className="mt-2 h-3 w-2/3" />
          <Skeleton className="mt-4 h-24 w-full rounded-xl" />
        </SkeletonCardShell>
      ))}
    </div>
  );
}

function ChartSkeleton() {
  return (
    <SkeletonCardShell>
      <Skeleton className="h-3 w-32" />
      <Skeleton className="mt-4 h-44 w-full rounded-xl" />
    </SkeletonCardShell>
  );
}

function TableSkeleton({ rows }: { rows: number }) {
  return (
    <SkeletonCardShell>
      <Skeleton className="h-8 w-full rounded-lg" />
      <div className="mt-2 space-y-2">
        {Array.from({ length: rows }).map((_, i) => (
          <Skeleton key={i} className="h-6 w-full" />
        ))}
      </div>
    </SkeletonCardShell>
  );
}

function FormSkeleton({ rows }: { rows: number }) {
  return (
    <SkeletonCardShell>
      {Array.from({ length: rows }).map((_, i) => (
        <div key={i} className="mb-4 space-y-1.5">
          <Skeleton className="h-2.5 w-24" />
          <Skeleton className="h-9 w-full rounded-lg" />
        </div>
      ))}
    </SkeletonCardShell>
  );
}

export function PageSkeleton({ kind = "list", rows = 4 }: { kind?: SkeletonKind; rows?: number }) {
  return (
    <div role="status" aria-label="Loading">
      {kind === "cards" ? (
        <CardsSkeleton rows={rows} />
      ) : kind === "chart" ? (
        <ChartSkeleton />
      ) : kind === "table" ? (
        <TableSkeleton rows={rows} />
      ) : kind === "form" ? (
        <FormSkeleton rows={rows} />
      ) : (
        <ListSkeleton rows={rows} />
      )}
    </div>
  );
}

export function EmptyState({
  icon,
  title,
  description,
  action,
}: {
  icon?: ReactNode;
  title: string;
  description?: string;
  action?: ReactNode;
}) {
  return (
    <div className="flex flex-col items-center justify-center rounded-2xl border bg-card px-6 py-12 text-center">
      {icon && (
        <div className="mb-3 flex size-12 items-center justify-center rounded-full bg-accent text-accent-foreground [&_svg]:size-6">
          {icon}
        </div>
      )}
      <h3 className="font-serif text-base font-medium">{title}</h3>
      {description && <p className="mt-1 max-w-sm text-sm text-muted-foreground">{description}</p>}
      {action && <div className="mt-4">{action}</div>}
    </div>
  );
}

/**
 * The canonical failed-read state (one concept, one component). Render it INSTEAD of an
 * empty / absence / all-clear state whenever a read failed — a failed read must never look
 * like "nothing here" or "all fine". Copy is always the caller's FIXED title/description:
 * there is deliberately no prop for an error object or message, so server detail
 * (`ApiError.message`) can't reach the screen. "panel" takes EmptyState's place; "inline" is
 * one line inside a card. The text prints (so a printout says what's missing); the retry
 * button doesn't. The retry is `type="button"` (never submits a surrounding form) and calls
 * `onRetry()` with no arguments (the click event is not forwarded).
 */
export function LoadError({
  title, description, onRetry, retrying = false, variant = "panel", icon, className,
  failure, includeReason = false, checkingLabel,
}: {
  title: string;
  description?: string;
  onRetry?: () => void;
  retrying?: boolean;
  variant?: "panel" | "inline";
  icon?: ReactNode;
  className?: string;
  failure?: ReadFailure;
  includeReason?: boolean;
  checkingLabel?: string;
}) {
  const id = useId();
  // Designed sentences stand alone; generic read adapters explicitly add the fixed reason.
  const reason = includeReason && failure && readFailureMessage(failure);
  const text = [title, description, reason].filter(Boolean).join(" ");
  const previousText = useRef(text);
  const [announcementRevision, setAnnouncementRevision] = useState(0);
  const explicit = useRef(false);
  const wasChecking = useRef(false);
  useEffect(() => {
    if (retrying) wasChecking.current = true;
    else if (wasChecking.current) {
      wasChecking.current = false;
      if (explicit.current) {
        explicit.current = false;
        if (previousText.current === text) setAnnouncementRevision((old) => old + 1);
      }
    }
    previousText.current = text;
  }, [retrying, text]);
  const reference = sanitizeRequestId(failure?.requestId);
  return (
    <div className={cn(
      variant === "inline"
        ? "flex flex-wrap items-center gap-3 rounded-lg border border-dashed px-3 py-2 text-sm text-muted-foreground"
        : "flex flex-col items-center justify-center rounded-2xl border bg-card px-6 py-12 text-center",
      className,
    )}>
      {icon && <div aria-hidden="true">{icon}</div>}
      {/* Twins: Android SectionReadError ↔ iOS PollReadError. Current copy is independent of repeat announcements. */}
      <p id={id} role="alert" className="min-w-0 flex-1 [overflow-wrap:anywhere]">
        <span key={announcementRevision}><span className="font-medium text-foreground">{title}</span>{description && <> <span>{description}</span></>}{reason && <> <span>{reason}</span></>}</span>
      </p>
      {reference && <p className="min-w-0 max-w-full select-text text-xs [overflow-wrap:anywhere]">Reference: {reference}</p>}
      {onRetry && <Button type="button" variant="outline" className="min-h-11 min-w-11 print:hidden"
        aria-describedby={id} aria-busy={retrying || undefined} disabled={retrying}
        onClick={() => { explicit.current = true; onRetry(); }}>
        {retrying && !includeReason && <Spinner decorative className="size-4" />}
        {retrying && checkingLabel ? checkingLabel : includeReason && failure ? (retrying ? "Checking…" : "Retry") : "Try again"}
      </Button>}
    </div>
  );
}

/** The built-in sample visuals drawn — blurred — behind a first-run prompt, so a new
 *  user sees what a page becomes once they add data. They are purely decorative
 *  (`aria-hidden` on the wrapper), so the fake numbers are never read out. */
export type SampleKind = "chart" | "rings" | "list" | "calendar" | "workout";

function SampleCard({ children }: { children: ReactNode }) {
  return <div className="rounded-2xl border bg-card p-4 shadow-card">{children}</div>;
}

function SampleChart() {
  const vals = [34, 28, 31, 22, 25, 17, 21, 13, 18, 11, 15, 9];
  const w = 520;
  const h = 170;
  const pad = 14;
  const max = 38;
  const step = (w - pad * 2) / (vals.length - 1);
  const xy = vals.map((v, i) => [pad + i * step, pad + (v / max) * (h - pad * 2)] as const);
  const line = xy.map((p, i) => `${i ? "L" : "M"}${p[0]},${p[1]}`).join(" ");
  const area = `${line} L${xy[xy.length - 1][0]},${h - pad} L${xy[0][0]},${h - pad} Z`;
  return (
    <SampleCard>
      <div className="mb-3 h-3 w-32 rounded-full bg-muted" />
      <svg viewBox={`0 0 ${w} ${h}`} className="h-44 w-full">
        <path d={area} className="fill-primary/15" />
        <path d={line} className="fill-none stroke-primary" strokeWidth={2.5} />
        {xy.map((p, i) => (
          <circle key={i} cx={p[0]} cy={p[1]} r={3} className="fill-primary" />
        ))}
      </svg>
    </SampleCard>
  );
}

function SampleRings() {
  return (
    <SampleCard>
      <div className="flex items-center gap-6">
        <svg viewBox="0 0 80 80" className="size-24">
          <circle cx="40" cy="40" r="32" className="fill-none stroke-muted" strokeWidth="8" />
          <circle
            cx="40"
            cy="40"
            r="32"
            className="fill-none stroke-primary"
            strokeWidth="8"
            strokeLinecap="round"
            strokeDasharray="150 200"
            transform="rotate(-90 40 40)"
          />
        </svg>
        <div className="flex-1 space-y-3">
          {[0.7, 0.45, 0.6].map((p, i) => (
            <div key={i}>
              <div className="mb-1 h-2.5 w-20 rounded-full bg-muted" />
              <div className="h-2.5 w-full rounded-full bg-muted">
                <div className="h-2.5 rounded-full bg-primary/60" style={{ width: `${p * 100}%` }} />
              </div>
            </div>
          ))}
        </div>
      </div>
    </SampleCard>
  );
}

function SampleList() {
  return (
    <SampleCard>
      <div className="divide-y divide-border">
        {[0.9, 0.6, 0.75, 0.5].map((p, i) => (
          <div key={i} className="flex items-center gap-3 py-3">
            <div className="size-10 shrink-0 rounded-full bg-accent" />
            <div className="min-w-0 flex-1 space-y-1.5">
              <div className="h-3 rounded-full bg-muted" style={{ width: `${p * 100}%` }} />
              <div className="h-2.5 w-1/3 rounded-full bg-muted" />
            </div>
            <div className="h-6 w-14 rounded-full bg-accent" />
          </div>
        ))}
      </div>
    </SampleCard>
  );
}

function SampleCalendar() {
  return (
    <SampleCard>
      <div className="mb-3 h-3 w-28 rounded-full bg-muted" />
      <div className="grid grid-cols-7 gap-1.5">
        {Array.from({ length: 35 }).map((_, i) => (
          <div
            key={i}
            className={cn(
              "aspect-square rounded-md",
              i % 5 === 0 ? "bg-primary/40" : i % 3 === 0 ? "bg-accent" : "bg-muted/60",
            )}
          />
        ))}
      </div>
    </SampleCard>
  );
}

/** A taller composite — a session list over a trend chart — so an empty state can cover the
 *  space of several sections at once (e.g. the Exercise day view: sessions + volume trend). */
function SampleWorkout() {
  return (
    <div className="space-y-4">
      <SampleList />
      <SampleChart />
    </div>
  );
}

function SampleMock({ kind }: { kind: SampleKind }) {
  if (kind === "rings") return <SampleRings />;
  if (kind === "list") return <SampleList />;
  if (kind === "calendar") return <SampleCalendar />;
  if (kind === "workout") return <SampleWorkout />;
  return <SampleChart />;
}

/**
 * A first-run "empty" state that previews the page filled with (blurred, decorative)
 * sample data — the pattern the Cycle page introduced, generalised into one shared
 * component (one concept, one component). Pass `sample` as a built-in kind or your own
 * node to render behind the prompt. The phones draw the
 * prompt alone: `FirstRunCard` (Android `ui/Common.kt`, iOS `UI/Common.swift`).
 */
export function BlurredPreview({
  icon,
  title,
  description,
  action,
  sample = "chart",
}: {
  icon?: ReactNode;
  title: string;
  description?: string;
  action?: ReactNode;
  sample?: SampleKind | ReactNode;
}) {
  const content = typeof sample === "string" ? <SampleMock kind={sample as SampleKind} /> : sample;
  // Stack the blur + the prompt in ONE grid cell so the container grows to whichever is taller,
  // and make the blurred sample STRETCH to fill that cell (its own `grid` + a full-height child)
  // so the prompt is always sitting over blurred background — never overhanging past it, however
  // tall the message is. (An `absolute` overlay was bounded by the sample's height and spilled.)
  return (
    <div className="grid">
      <div
        className="pointer-events-none col-start-1 row-start-1 grid select-none overflow-hidden opacity-90 blur-[6px] [&>*]:h-full"
        aria-hidden
      >
        {content}
      </div>
      <div className="col-start-1 row-start-1 flex items-center justify-center p-4">
        <div className="max-w-sm rounded-2xl border border-border bg-card/95 p-6 text-center shadow-card backdrop-blur-sm">
          {icon && (
            <span className="mx-auto mb-3 flex size-12 items-center justify-center rounded-full bg-accent text-primary [&_svg]:size-6">
              {icon}
            </span>
          )}
          <h3 className="font-serif text-lg font-medium">{title}</h3>
          {description && <p className="mt-1.5 text-sm text-muted-foreground">{description}</p>}
          {action && <div className="mt-4 flex justify-center">{action}</div>}
        </div>
      </div>
    </div>
  );
}
