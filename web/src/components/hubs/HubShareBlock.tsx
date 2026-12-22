import { useFormatPreferences } from "@/lib/formatPreferences";
import { useId } from "react";
import { HubGrid } from "@/components/hubs/HubGrid";
import { HubTileView } from "@/components/hubs/HubTileView";
import type { ScreeningSubject } from "@/components/hubs/RichTileViews";
import { resolvedWindowDates } from "@/lib/hubChart";
import { DROP_REASON_COPY, HubCopy } from "@/lib/hubs";
import type { HubShare, HubSharePreview } from "@/lib/hubTypes";
import { formatDate, formatDateTime } from "@/lib/utils";

/** "Left out of the shared view" — for the hub's OWNER only (a
 *  clinician is never told a private item exists). One line per dropped item, named by the
 *  dropped series, else the server's `tile_title`, else the owner's own tile heading. PURE. */
export function LeftOutNote({
  dropped,
  labelFor,
}: {
  dropped: HubSharePreview["dropped"];
  labelFor?: (tileId: string) => string | null;
}) {
  if (!dropped || dropped.length === 0) return null;
  const lines = [
    ...new Set(
      dropped.map((d) => {
        const label = d.series_label ?? d.tile_title ?? labelFor?.(d.tile_id) ?? null;
        const why = DROP_REASON_COPY[d.reason];
        return label ? `${label} — ${why}` : why;
      }),
    ),
  ];
  return (
    <div className="rounded-md border bg-muted/30 p-3 text-xs">
      <p className="font-medium">{HubCopy.leftOutHeading}</p>
      <ul className="mt-1 list-disc pl-4 text-muted-foreground">
        {lines.map((l) => (
          <li key={l}>{l}</li>
        ))}
      </ul>
    </div>
  );
}

/**
 * A hub as a clinician sees it — `ReportOut.hub` on the public report page, or the
 * print route's egress `hub-data` wrapped the same way — rendered with the app's own tile
 * renderers, so what you print is what you'd share. It lists NOTHING that was left out.
 * PURE (the viewer bundles ReportView).
 */
export function HubShareBlock({ hub, subject, numberLocale, recordId }: { hub: HubShare; subject?: ScreeningSubject | null; numberLocale?: string; recordId?: string | null }) {
  useFormatPreferences();
  const headingId = useId();
  if (hub.unavailable || !hub.data) {
    return (
      <section aria-labelledby={headingId} className="mb-6">
        <h2 id={headingId} className="font-serif text-xl font-semibold">
          {hub.title || "Hub"}
        </h2>
        <p className="mt-1 text-sm text-muted-foreground">This hub is no longer available.</p>
      </section>
    );
  }
  const { tz, generated_at: generatedAt } = hub.data;
  const results = new Map(hub.data.tiles.map((r) => [r.tile_id, r]));
  const dates = resolvedWindowDates(hub.data.window, tz);
  return (
    <section aria-labelledby={headingId} className="mb-6 space-y-3">
      <div>
        <h2 id={headingId} className="font-serif text-xl font-semibold">
          {hub.title}
        </h2>
        <p className="text-xs text-muted-foreground">
          {formatDate(dates.start)} – {formatDate(dates.end)} · as of{" "}
          {formatDateTime(hub.data.generated_at)}
        </p>
      </div>
      <HubGrid
        tiles={hub.tiles}
        scopeKey={JSON.stringify([headingId, hub.title, subject, hub.data.window, hub.data.generated_at])}
        renderTile={(t, _i, report) => <HubTileView tile={t} result={results.get(t.id)} memberId="shared" recordId={recordId} subject={subject} timeZone={tz} generatedAt={generatedAt} numberLocale={numberLocale} onPresentation={report} />}
      />
    </section>
  );
}
