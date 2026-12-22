import { useFormatPreferences } from "@/lib/formatPreferences";
/**
 * Episodes — the flares, attacks and bad days a person logged.
 *
 * The kind vocabulary and the duration line are the app's (`@/lib/episodes`
 * `episodeKindLabel` / `episodeDuration`), so a migraine reads the same offline.
 *
 * **Two things the app shows here that an archive can't.** The *trigger tiers* on the app's
 * Episodes page (`@/lib/triggers` `TIER_LABEL`/`tierBadgeClass`) come from the server's
 * case-crossover engine — an episode row carries no association of its own, so there is
 * nothing to badge and the page says so rather than colouring a guess. And the app's
 * "episodes per month" strip counts back from TODAY (`episodesPerMonth`), which in a
 * two-year-old export would be six empty months: offline the severity chart is anchored on
 * the episodes themselves, exactly as every other archive chart is.
 */
import { MeasurementChart } from "@/components/MeasurementChart";
import { episodeDuration, episodeKindLabel } from "@/lib/episodes";
import type { BucketPoint } from "@/lib/rollup";
import { formatDate, formatDateTime, titleCase } from "@/lib/utils";
import { Card } from "@dossiermd/shared/ui/card";
import { Table, TBody, TD, TH, THead, TR } from "@dossiermd/shared/ui/table";
import { Zap } from "lucide-react";
import { useMemo } from "react";
import { PageHeader } from "~/components/PageHeader";
import { SectionEmpty } from "~/components/SectionEmpty";
import type { DatasetRows } from "~/data/datasets";
import { useMemberRows } from "~/data/hooks";
import { useMemberScope } from "~/data/scope";

type EpisodeRow = DatasetRows["episodes"];

export function Episodes() {
  useFormatPreferences();
  const { memberId, members } = useMemberScope();
  const { rows, status } = useMemberRows("episodes", memberId);
  const kinds = useMemo(() => groupByKind(rows), [rows]);
  const showMember = memberId == null && members.length > 1;
  const name = (id: string) => members.find((m) => m.id === id)?.display_name ?? "Someone";

  return (
    <div className="mx-auto max-w-4xl">
      <PageHeader
        title="Episodes"
        subtitle="Flares, attacks and bad days as they were logged — newest first, grouped by what they were."
      />
      {rows.length === 0 ? (
        <SectionEmpty
          status={status}
          icon={<Zap />}
          loading="Loading episodes…"
          title="No episodes in this archive"
          description="Episodes logged in the app appear here with their window, severity and notes."
        />
      ) : (
        <div className="space-y-8">
          <section aria-labelledby="episode-kinds">
            <h2
              id="episode-kinds"
              className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
            >
              By kind
            </h2>
            <div className="mt-3">
              <Table>
                <THead>
                  <TR>
                    <TH>Kind</TH>
                    <TH align="right">Logged</TH>
                    <TH align="right">Typical severity</TH>
                    <TH>First</TH>
                    <TH>Last</TH>
                  </TR>
                </THead>
                <TBody>
                  {kinds.map((kind) => (
                    <TR key={kind.kind}>
                      <TD>{episodeKindLabel(kind.kind)}</TD>
                      <TD align="right" className="tabular-nums">
                        {kind.rows.length}
                      </TD>
                      <TD align="right" className="tabular-nums">
                        {kind.medianSeverity ?? "—"}
                      </TD>
                      <TD>{formatDate(kind.first)}</TD>
                      <TD>{formatDate(kind.last)}</TD>
                    </TR>
                  ))}
                </TBody>
              </Table>
            </div>
          </section>

          {kinds.map((kind) => (
            <SeverityTrend key={kind.kind} kind={kind.kind} rows={kind.rows} />
          ))}

          <section aria-labelledby="episode-list">
            <h2
              id="episode-list"
              className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
            >
              Every episode
            </h2>
            <div className="mt-3 space-y-3">
              {[...rows]
                .sort((a, b) => b.started_at.localeCompare(a.started_at))
                .map((episode) => (
                  <EpisodeCard
                    key={episode.id}
                    episode={episode}
                    who={showMember ? name(episode.member_id) : null}
                  />
                ))}
            </div>
          </section>

          <p className="text-xs text-ink-3">
            The app also shows which everyday factors an episode is associated with. That
            comparison is computed on the server, so an archive leaves it out rather than
            guessing at it.
          </p>
        </div>
      )}
    </div>
  );
}

function EpisodeCard({ episode, who }: { episode: EpisodeRow; who: string | null }) {
  useFormatPreferences();
  const fields = Object.entries(episode.fields ?? {}).filter(([, value]) => value);
  return (
    <Card className="p-4">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <span className="font-semibold">{episodeKindLabel(episode.kind)}</span>
        {who && <span className="text-xs text-muted-foreground">{who}</span>}
        <span className="text-sm text-muted-foreground">
          {formatDateTime(episode.started_at)}
        </span>
        <span className="text-sm text-muted-foreground">{episodeDuration(episode)}</span>
        {episode.severity != null && (
          <span className="text-sm tabular-nums text-muted-foreground">
            severity {episode.severity}/10
          </span>
        )}
      </div>
      {episode.notes && <p className="mt-1 text-sm text-muted-foreground">{episode.notes}</p>}
      {fields.length > 0 && (
        <dl className="mt-2 grid gap-x-6 gap-y-1 sm:grid-cols-2">
          {fields.map(([key, value]) => (
            <div key={key} className="flex justify-between gap-4 text-xs">
              <dt className="text-muted-foreground">{titleCase(key)}</dt>
              <dd className="font-medium">{titleCase(value)}</dd>
            </div>
          ))}
        </dl>
      )}
    </Card>
  );
}

/** One kind's severity over time. Two or more graded episodes is where a line says
 *  something; below that the cards already carry the number. */
function SeverityTrend({ kind, rows }: { kind: string; rows: EpisodeRow[] }) {
  const points = useMemo(() => toPoints(rows), [rows]);
  const label = episodeKindLabel(kind);
  if (points.length < 2) return null;
  return (
    <Card className="p-4">
      <h2 className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3">
        {label} severity over time
      </h2>
      <div className="mt-3">
        <MeasurementChart
        spokenTrend
          data={points}
          showControls={false}
          refLow={null}
          refHigh={null}
          yLabel={`${label} severity (0–10)`}
          xLabel="Date"
        />
      </div>
    </Card>
  );
}

// --- helpers -------------------------------------------------------------------------

interface KindGroup {
  kind: string;
  rows: EpisodeRow[];
  first: string;
  last: string;
  medianSeverity: number | null;
}

function groupByKind(rows: EpisodeRow[]): KindGroup[] {
  const byKind = new Map<string, EpisodeRow[]>();
  for (const row of rows) {
    const list = byKind.get(row.kind);
    if (list) list.push(row);
    else byKind.set(row.kind, [row]);
  }
  const groups: KindGroup[] = [];
  for (const [kind, list] of byKind) {
    const sorted = [...list].sort((a, b) => a.started_at.localeCompare(b.started_at));
    groups.push({
      kind,
      rows: sorted,
      first: sorted[0].started_at,
      last: sorted[sorted.length - 1].started_at,
      medianSeverity: median(sorted.map((e) => e.severity)),
    });
  }
  return groups.sort((a, b) => b.last.localeCompare(a.last));
}

function median(values: (number | null)[]): number | null {
  const present = values.filter((v): v is number => v != null).sort((a, b) => a - b);
  if (present.length === 0) return null;
  const mid = Math.floor(present.length / 2);
  return present.length % 2 ? present[mid] : Math.round(((present[mid - 1] + present[mid]) / 2) * 10) / 10;
}

/** Graded episodes as chart points, at the instant they started. */
function toPoints(rows: EpisodeRow[]): BucketPoint[] {
  return rows
    .filter((e) => e.severity != null)
    .map((e) => ({
      id: e.id,
      member_id: e.member_id,
      metric_type: "other",
      custom_metric: e.kind,
      unit: null,
      measured_at: e.started_at,
      value: e.severity as number,
      value2: null,
      notes: e.notes,
      source: "manual",
      source_id: null,
      source_label: null,
    }));
}
