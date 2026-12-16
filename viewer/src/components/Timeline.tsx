import { useFormatPreferences } from "@/lib/formatPreferences";
/**
 * One dated life, merged from every dataset that carries a date.
 *
 * Web has `PersonTimeline`, but it is API-bound (it fetches each category with React Query
 * and opens editing dialogs), so the build firewall rules it out — hence this small
 * viewer-local element. It is the ONE timeline in the viewer: the medical-history page and
 * the condition hubs both render it, never their own.
 *
 * Items are grouped by YEAR because that is how a reader scans decades of records, and
 * ordered newest first inside each year. `kind` is a plain word (Condition, Visit,
 * Immunisation, …) and drives a tone, not an icon set — the archive is a document, and a
 * document reads better with words.
 */
import { cn, formatDate, type FormatContext } from "@/lib/utils";
import { Card } from "@dossiermd/shared/ui/card";
import { Dot, type Tone } from "@dossiermd/shared/ui/section";
import { Link } from "react-router-dom";

export interface TimelineItem {
  id: string;
  /** A civil YYYY-MM-DD or a complete ISO instant, converted only for display. */
  date: string;
  /** The word shown on the rail: "Condition", "Appointment", "Immunisation", … */
  kind: string;
  tone?: Tone;
  title: string;
  subtitle?: string | null;
  body?: string | null;
  /** Where the full record lives in this viewer, when it has a page. */
  href?: string | null;
}

export function Timeline({ items }: { items: TimelineItem[] }) {
  const context = useFormatPreferences();
  const years = groupByYear(items, context);
  if (years.length === 0) return null;
  return (
    <div className="space-y-6">
      {years.map(([year, rows]) => (
        <section key={year} aria-labelledby={`timeline-${year}`}>
          <h3
            id={`timeline-${year}`}
            className="text-xs font-semibold uppercase tracking-[0.14em] text-ink-3"
          >
            {year}
          </h3>
          {/* The rail is a vertical hairline behind the dots — decoration, so it is drawn by
              a border on the list rather than announced as anything. */}
          <ul className="mt-2 space-y-2 border-l border-border pl-4">
            {rows.map((item) => (
              <li key={item.id} className="relative">
                <span className="absolute -left-[21px] top-3.5">
                  <Dot tone={item.tone ?? "steel"} />
                </span>
                <Card className={cn("p-3", item.href && "transition-colors hover:border-primary/40")}>
                  <Row item={item} />
                </Card>
              </li>
            ))}
          </ul>
        </section>
      ))}
    </div>
  );
}

function Row({ item }: { item: TimelineItem }) {
  useFormatPreferences();
  const body = (
    <>
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
        <span className="font-medium">{item.title}</span>
        <span className="text-[11px] uppercase tracking-[0.1em] text-ink-3">{item.kind}</span>
        <span className="text-xs text-muted-foreground">{formatDate(item.date)}</span>
      </div>
      {item.subtitle && (
        <span className="mt-0.5 block text-xs text-muted-foreground">{item.subtitle}</span>
      )}
      {item.body && <span className="mt-1 block text-sm text-muted-foreground">{item.body}</span>}
    </>
  );
  return item.href ? (
    <Link to={item.href} className="block hover:text-primary">
      {body}
    </Link>
  ) : (
    <div>{body}</div>
  );
}

/** Years newest first; inside a year, newest first. An undated item never reaches here —
 *  callers drop what they can't place. */
function groupByYear(items: TimelineItem[], context: FormatContext): [string, TimelineItem[]][] {
  // TWIN: web components/PersonTimeline.tsx. Sort/group by the same account day as the label.
  const dated = items.map(item => ({ item, day: formatDate(item.date,
    { year: "numeric", month: "2-digit", day: "2-digit" }, { ...context, dateOrder: "ymd" }) }));
  dated.sort((a, b) => b.day.localeCompare(a.day) || b.item.date.localeCompare(a.item.date));
  const byYear = new Map<string, TimelineItem[]>();
  for (const { item, day } of dated) {
    const year = day.slice(0, 4);
    const list = byYear.get(year);
    if (list) list.push(item);
    else byYear.set(year, [item]);
  }
  return [...byYear.entries()].sort((a, b) => b[0].localeCompare(a[0]));
}
