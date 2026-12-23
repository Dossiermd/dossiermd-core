import { useFormatPreferences } from "@/lib/formatPreferences";
import * as Collapsible from "@radix-ui/react-collapsible";
import { ChevronDown, ChevronRight, Dna, DropletIcon, DropletsIcon, HeartPulse, type LucideIcon } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { Badge } from "@/components/ui/badge";
import { MedicalDisclaimer } from "@/components/ui/disclaimer";
import { IconTile, type Tone } from "@/components/ui/section";
import { alsoRecordedAsLabel } from "@/lib/familyHistory";
import { onsetAgeLabel } from "@/lib/recordOnset";
import { recordDateGroup, recordDateLabel } from "@/lib/records";
import { degreeLabel, formatDate } from "@/lib/utils";

/** One hereditary condition relevant to a person or to the viewer's family risk. */
export interface HereditaryItem {
  key: string;
  title: string;
  /** Who has it (a relative's name), shown when aggregating across the family. */
  relativeName?: string;
  /** Relatedness to the viewer (1 = first-degree, …); null hides the degree badge. */
  degree?: number | null;
  pattern?: string | null;
  /** Free-text notes/body — shown only in the expanded detail, not on the row. */
  body?: string | null;
  /** When the condition occurred (YYYY-MM-DD or ISO) — never when it was shared. Shown on the row. */
  date?: string | null;
  /** The date is a best guess, not exact — shown with the app's "~" prefix. */
  dateApproximate?: boolean;
  /** Date precision: a "year" item has `dateYear` and no `date` (absent = day when dated). */
  datePrecision?: string | null;
  dateYear?: number | null;
  /** Typed age at onset — separate from the date, never derived from it or a DOB. */
  onsetAgeYears?: number | null;
  onsetAgePrecision?: string | null;
  /** Provenance, e.g. "Recorded here" or "Shared by the Smiths". */
  source?: string | null;
  /** Other titles the same condition was recorded under for this person, merged into this row. */
  alsoRecordedAs?: string[];
  /** A profile to open, when we have one. */
  href?: string | null;
}

function patternLabel(p: string | null | undefined): string | null {
  if (!p) return null;
  return p
    .split("_")
    .map((w) => w[0].toUpperCase() + w.slice(1))
    .join(" ");
}

/** Closeness drives the tile tint — first-degree reads as the most relevant (clay),
 *  matching the timeline rail dots on the Family history page. */
function toneForDegree(degree: number | null | undefined): Tone {
  return degree === 1 ? "clay" : degree === 2 ? "plum" : "steel";
}

/** A best-effort category glyph keyed off the condition name, falling back to Dna. */
function iconForCondition(title: string): LucideIcon {
  const t = title.toLowerCase();
  if (/cholesterol|lipid|lipaemia|lipidemia/.test(t)) return DropletsIcon;
  if (/diabet|glucose|glyca|glyce/.test(t)) return DropletIcon;
  if (/heart|cardi|coronary|arter|aort|hypertens|vascular|stroke/.test(t)) return HeartPulse;
  return Dna;
}

/** The single condition row body, shared by the link and the expandable variants.
 *  The row stays minimal — title, who/provenance, and a date — with the
 *  inheritance pattern + notes reserved for the opened detail. */
function RowBody({ it, trailing }: { it: HereditaryItem; trailing: React.ReactNode }) {
  useFormatPreferences();
  // A year stays a year ("Around 2015"); an undated item shows no date here (its source says so).
  const group = recordDateGroup({ date_precision: it.datePrecision, occurred_on: it.date, occurred_year: it.dateYear });
  const date = group.kind === "day"
    ? `${it.dateApproximate ? "~" : ""}${formatDate(group.date, { year: "numeric", month: "short", day: "numeric" })}`
    : group.kind === "year"
      ? recordDateLabel({ date_precision: "year", occurred_year: group.year, occurred_on_approximate: it.dateApproximate })
      : null;
  const Icon = iconForCondition(it.title);
  const alsoRecordedAs = alsoRecordedAsLabel(it.alsoRecordedAs);
  return (
    <div className="flex items-start gap-3 rounded-md border bg-card p-3">
      <IconTile tone={toneForDegree(it.degree)} size={36}>
        <Icon />
      </IconTile>
      <div className="min-w-0 flex-1 break-words">
        <span className="font-medium">{it.title}</span>
        <p className="mt-0.5 text-xs text-muted-foreground">
          {[
            it.relativeName,
            it.source,
            date,
            onsetAgeLabel({ onset_age_years: it.onsetAgeYears, onset_age_precision: it.onsetAgePrecision }),
          ].filter(Boolean).join(" · ")}
        </p>
        {alsoRecordedAs && <p className="mt-0.5 text-xs text-muted-foreground">{alsoRecordedAs}</p>}
      </div>
      <div className="flex shrink-0 items-center gap-1.5">
        {it.degree != null && (
          <Badge variant={it.degree === 1 ? "warning" : "secondary"}>{degreeLabel(it.degree)}</Badge>
        )}
        {trailing}
      </div>
    </div>
  );
}

/** A condition with no profile to open expands inline to reveal its inheritance
 *  pattern + notes — kept out of the row so the row stays scannable. */
function ExpandableRow({ it }: { it: HereditaryItem }) {
  const [open, setOpen] = useState(false);
  const pattern = patternLabel(it.pattern);
  const hasDetail = !!pattern || !!it.body;
  if (!hasDetail) return <RowBody it={it} trailing={null} />;
  return (
    <Collapsible.Root open={open} onOpenChange={setOpen}>
      <Collapsible.Trigger className="block w-full text-left transition-colors hover:opacity-90">
        <RowBody
          it={it}
          trailing={<ChevronDown className={`size-4 text-muted-foreground transition-transform ${open ? "rotate-180" : ""}`} />}
        />
      </Collapsible.Trigger>
      <Collapsible.Content className="space-y-2 px-3 py-2">
        {pattern && (
          <p className="text-xs text-muted-foreground">
            Inheritance: <Badge variant="outline">{pattern}</Badge>
          </p>
        )}
        {it.body && <p className="whitespace-pre-line text-sm">{it.body}</p>}
      </Collapsible.Content>
    </Collapsible.Root>
  );
}

/**
 * Shared list of hereditary conditions — used on a person's profile (their own
 * hereditary records + conditions relatives shared about them) and on the Family
 * history page's "your risk" aggregation. One component so the two never diverge.
 *
 * The row stays minimal (title · who · date). The inheritance pattern and notes
 * surface only when the row is opened — either by navigating to the person's
 * profile (`href`) or by expanding inline.
 */
export function HereditaryConditions({
  items,
  emptyText,
}: {
  items: HereditaryItem[];
  emptyText: string;
}) {
  if (items.length === 0) {
    return <p className="py-2 text-sm text-muted-foreground">{emptyText}</p>;
  }
  return (
    <div className="space-y-2">
      {items.map((it) =>
        it.href ? (
          <Link key={it.key} to={it.href} className="block hover:opacity-90">
            <RowBody it={it} trailing={<ChevronRight className="size-4 text-muted-foreground" />} />
          </Link>
        ) : (
          <ExpandableRow key={it.key} it={it} />
        ),
      )}
      <MedicalDisclaimer>
        Hereditary risk reflects conditions recorded for blood relatives — it is informational,
        not a diagnosis or a genetic-risk assessment. Discuss your family history with a healthcare
        professional.
      </MedicalDisclaimer>
    </div>
  );
}
