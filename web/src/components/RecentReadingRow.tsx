import { measurementForComputation, measurementReviewLabel } from "@/lib/units";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { Pencil, Trash2 } from "lucide-react";
import { Link } from "react-router-dom";
import { ReadingDocument } from "@/components/ReadingDocument";
import { WriteGate } from "@/components/WriteGate";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dot } from "@/components/ui/section";
import { readingStatus, type SummaryState } from "@/lib/measurementSummary";
import { rangeVerdictLabel } from "@/lib/ranges";
import { formatReading, measurementSourceLabel } from "@/lib/schedule";
import type { Measurement } from "@/lib/types";
import { formatDateTime } from "@/lib/utils";

/**
 * One recent reading — the canonical "measurement row" shared by the Measurements page and the
 * person-page MeasurementsCard (two copies had drifted to date-only rows and a
 * systolic-only dot on one of them). Date AND time, so two readings on the same day are
 * distinguishable; the source humanised ("Manual", never the raw enum); a blood
 * pressure is in range only when BOTH values are. Edit/delete are optional and write-gated.
 *
 * The range dot classifies this reading's own canonical values against the delivered
 * server policy (`readingStatus`); without an eligible policy the dot is simply absent.
 */
export function RecentReadingRow({
  reading: m,
  policy,
  onEdit,
  onDelete,
  deleting = false,
}: {
  reading: Measurement;
  /** The validated server policy covering this reading (`useReadingPolicies`). */
  policy: SummaryState;
  onEdit?: () => void;
  onDelete?: () => void;
  /** This reading's delete is in flight: a second click would send a second DELETE, whose 404
   *  is a false "Could not remove" after the first one committed. */
  deleting?: boolean;
}) {
  useFormatPreferences();
  const checked = measurementForComputation(m);
  const source = measurementSourceLabel(m);
  const status = readingStatus(m, policy);
  const inRange = status === null ? null : status === "normal";
  return (
    <div className="flex items-center justify-between gap-3 border-b border-border py-2.5">
      <div className="min-w-0">
        <div className="flex flex-wrap items-center gap-1.5">
          <p className="text-sm font-semibold tabular-nums">{formatReading(m)}</p>
          {source && <Badge variant="outline" className="font-normal">
            {source}
          </Badge>}
        </div>
        <p className="text-[12px] font-medium text-muted-foreground">
          {formatDateTime(m.measured_at)}
          {m.notes ? ` · ${m.notes}` : ""}
          {m.document_id && <span className="block"><ReadingDocument documentId={m.document_id} /></span>}
          {!checked && <span className="block">{measurementReviewLabel("unconvertible")}</span>}
        </p>
      </div>
      <div className="flex items-center gap-1.5">
        {inRange != null && status && (
          <span
            title={rangeVerdictLabel(status)}
            className="inline-flex items-center gap-1.5 whitespace-nowrap text-[11px] font-semibold text-foreground"
          >
            <Dot tone={inRange ? "sage" : "ochre"} aria-hidden="true" />
            <span>{rangeVerdictLabel(status)}</span>
          </span>
        )}
        {(onEdit || onDelete) && (
          <WriteGate>
            {onEdit && (
              <Button
                variant="ghost"
                size="icon"
                aria-label="Edit measurement"
                title={`Edit ${formatReading(m)} from ${formatDateTime(m.measured_at)}`}
                onClick={onEdit}
              >
                <Pencil aria-hidden="true" />
              </Button>
            )}
            {onDelete && (
              <Button
                variant="ghost"
                size="icon"
                aria-label="Delete measurement"
                title={`Delete ${formatReading(m)} from ${formatDateTime(m.measured_at)}`}
                disabled={deleting}
                onClick={onDelete}
              >
                <Trash2 aria-hidden="true" />
              </Button>
            )}
          </WriteGate>
        )}
      </div>
    </div>
  );
}

/**
 * The way out of a recent-readings list that shows fewer rows than exist: the data table,
 * opened on this series. `total` is printed only when it is EXACT — a capped probe's length
 * is its limit, not the series' size.
 */
export function ViewAllReadingsLink({
  memberId,
  seriesKey,
  total,
}: {
  memberId: string;
  /** The series key (`weight`, `other:mood`) — the data table reads it from `?metric=`. */
  seriesKey: string;
  total: number | null;
}) {
  return (
    <Link
      to={`/measurements/table?member=${memberId}&metric=${encodeURIComponent(seriesKey)}`}
      className="mt-2 inline-block text-[13px] font-medium text-primary hover:underline"
    >
      {total != null
        ? `View all ${total} readings in the data table →`
        : "View all readings in the data table →"}
    </Link>
  );
}
