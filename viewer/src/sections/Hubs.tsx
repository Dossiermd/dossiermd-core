import { useFormatPreferences } from "@/lib/formatPreferences";
/**
 * Hubs — each person's dashboards exactly as the app laid them out, over the four windows the
 * exporter resolved at export time (30D / 90D / 1Y / All). Rendered by the APP'S OWN
 * pure renderers (`HubGrid` + `HubTileView`, bundled by source), so a tile in the archive and a tile
 * in the app are the same code. Read-only by construction: no editing, no sharing, no live data.
 *
 * A hub's address is `/hubs/<id>` (a UUID, or a template hub's virtual `r:<record>:<n>`,
 * URL-encoded). A star saved before hubs names a condition RECORD; `/hubs/<record id>` opens that
 * record's first hub, and `/condition/<id>` (the old address) redirects there.
 */
import { EmptyState } from "@/components/ui/feedback";
import { HubGrid } from "@/components/hubs/HubGrid";
import { HubTileView } from "@/components/hubs/HubTileView";
import { hubPath } from "@/lib/hubEditor";
import type { TileResult } from "@/lib/hubTypes";
import { metricDefinition } from "@/lib/units";
import { HubCopy } from "@/lib/hubs";
import { formatDate, formatDateTime } from "@/lib/utils";
import { Card } from "@dossiermd/shared/ui/card";
import { Segmented } from "@dossiermd/shared/ui/section";
import { LayoutDashboard } from "lucide-react";
import { useMemo, useState } from "react";
import { Link, Navigate, useParams } from "react-router-dom";
import { PageHeader } from "~/components/PageHeader";
import type { HubArchiveWindow } from "~/data/datasets";
import { useBoot, useDataset, useMemberRows } from "~/data/hooks";
import { useMemberScope } from "~/data/scope";
import { archiveMeasurementPolicy } from "~/data/measurement";
import { archivePolicies } from "~/data/measurementSummary";
import { displayUnit } from "~/data/series";
import { useUnitSystem } from "~/shell/units";

const WINDOWS: { value: HubArchiveWindow; label: string }[] = [
  { value: "14d", label: "14D" },
  { value: "30d", label: "30D" },
  { value: "90d", label: "90D" },
  { value: "1y", label: "1Y" },
  { value: "all", label: "All" },
];

// --- index ---------------------------------------------------------------------------

export function HubsIndex() {
  const { memberId, members } = useMemberScope();
  // hub_data rows are {hub, window, data} — no top-level member_id, so the member scope is
  // applied on `hub.member_id` here (useMemberRows would pass every row through).
  const { rows, status } = useDataset("hub_data");
  const { rows: hubRows } = useMemberRows("hubs", memberId);
  // One row per hub: the 90-day row stands for it (every hub has all four).
  const hubs = useMemo(
    () =>
      rows
        .filter((r) => r.window === "90d" && (memberId == null || r.hub.member_id === memberId))
        .map((r) => r.hub)
        .sort((a, b) => a.position - b.position),
    [rows, memberId],
  );
  const hidden = hubRows.filter((h) => h.hidden);
  const name = (id: string) => members.find((m) => m.id === id)?.display_name ?? "Someone";
  const showMember = memberId == null && members.length > 1;

  return (
    <div className="mx-auto max-w-4xl">
      <PageHeader
        title="Condition hubs"
        subtitle={HubCopy.archiveIntro}
      />
      {hubs.length === 0 ? (
        <EmptyState
          icon={<LayoutDashboard />}
          title={status === "loading" || status === "idle" ? "Loading hubs…" : status !== "ready" ? "These saved dashboards couldn't be loaded." : HubCopy.archiveEmpty}
        />
      ) : (
        <div className="grid gap-3 sm:grid-cols-2">
          {hubs.map((h) => (
            <Card key={h.id} className="p-4 transition-colors hover:border-primary/40">
              <Link to={hubPath(h.id)} className="block hover:text-primary">
                <span className="block font-semibold">{h.title}</span>
                <span className="mt-1 block text-xs text-muted-foreground">
                  {[
                    showMember ? name(h.member_id) : null,
                    `${h.tile_count} ${h.tile_count === 1 ? "tile" : "tiles"}`,
                    h.customized ? "customised" : null,
                  ]
                    .filter(Boolean)
                    .join(" · ")}
                </span>
              </Link>
            </Card>
          ))}
        </div>
      )}
      {hidden.length > 0 && (
        <section className="mt-8">
          <h2 className="mb-2 text-xs font-semibold uppercase tracking-[0.14em] text-muted-foreground">
            Hidden in the app
          </h2>
          <ul className="space-y-1 text-sm text-muted-foreground">
            {hidden.map((h) => (
              <li key={h.id}>
                {h.title}
                {showMember ? ` · ${name(h.member_id)}` : ""}
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}

// --- one hub -------------------------------------------------------------------------

export function HubView() {
  useFormatPreferences();
  const { hubId = "" } = useParams();
  const boot = useBoot();
  const system = useUnitSystem();
  // Deliberately NOT member-scoped: a starred shortcut must open whoever it belongs to.
  const { rows, status } = useDataset("hub_data");
  const { rows: members } = useDataset("members");
  const [win, setWin] = useState<HubArchiveWindow>("90d");
  const windows = rows.filter((r) => r.hub.id === hubId);

  if (windows.length === 0) {
    const first = rows
      .filter((r) => r.hub.record_id === hubId && !r.hub.hidden)
      .sort((a, b) => a.hub.position - b.hub.position)[0];
    if (first) return <Navigate to={hubPath(first.hub.id)} replace />;
    return (
      <div className="mx-auto max-w-3xl">
        <PageHeader title="Hub" back={{ to: "/hubs", label: "All hubs" }} />
        <EmptyState
          icon={<LayoutDashboard />}
          title={status === "loading" || status === "idle" ? "Loading hubs…" : status !== "ready" ? "These saved dashboards couldn't be loaded." : "This archive has no hub at that address"}
          description={status === "ready" ? "The hub may have been made after the export, or the link is from another archive." : undefined}
        />
      </div>
    );
  }

  const row = windows.find((r) => r.window === win) ?? windows[0];
  const member = members.find((m) => m.id === row.hub.member_id) ?? null;
  const results = new Map(row.data.tiles.map((r) => [r.tile_id, r]));
  const available = WINDOWS.filter((w) => windows.some((r) => r.window === w.value));
  const policy = archiveMeasurementPolicy(boot);
  const canonicalGlucoseUnit = metricDefinition("blood_glucose", policy.registry)?.canonical_unit;
  // The exporter's glucose unit — what this archive's Measurements section shows (US: mg/dL).
  // The other measurement tiles were resolved in it already (app/services/hubs/display.py).
  const glucoseUnit = displayUnit("blood_glucose", [], system, boot?.viewer_context?.user.country ?? null);

  return (
    <div className="mx-auto max-w-5xl">
      <PageHeader title={row.hub.title} subtitle={member?.display_name} back={{ to: "/hubs", label: "All hubs" }} />
      {row.hub.inherited_private !== false && <p className="mb-3 text-xs text-muted-foreground">Private-source layout</p>}
      <div className="mb-4 flex flex-wrap items-center gap-3">
        <Segmented label="Window" options={available} value={row.window} onChange={setWin} />
        <p className="text-xs text-muted-foreground">
          {formatDate(row.data.window.start)} – {formatDate(row.data.window.end)} · as exported{" "}
          {formatDateTime(row.data.generated_at)}
        </p>
      </div>
      {row.hub.tiles.length === 0 ? <p className="py-4 text-sm text-muted-foreground">{HubCopy.emptyHubTitle}</p> : <HubGrid
        tiles={row.hub.tiles}
        scopeKey={JSON.stringify([row.hub.member_id, row.hub.id, row.window, row.data.window])}
        renderTile={(t, _i, report) => {
          let result: TileResult | undefined = results.get(t.id);
          // Glucose derives GMI/CV on render; static exported numbers need no new calculation.
          // Policy version 1 (the exported resolved policies) is read; any other is withheld.
          const unsupportedGlucose = t.kind === "glucose" && (policy.status === "unsupported" ||
            archivePolicies(boot).status === "unsupported" ||
            (policy.schema >= 4 && result?.glucose_summary != null &&
              (canonicalGlucoseUnit == null || result.glucose_summary.unit !== canonicalGlucoseUnit)));
          if (unsupportedGlucose && result && (result.status === "ok" || result.status === "client")) {
            result = { ...result, status: "unavailable", reason: "internal_error", glucose_summary: null };
          }
          return <HubTileView tile={t} result={result} memberId={row.hub.member_id} recordId={row.hub.record_id ?? null} subject={member} timeZone={row.data.tz} generatedAt={row.data.generated_at} asOfDate={boot?.manifest.created_at.slice(0, 10) ?? row.data.generated_at.slice(0, 10)} glucoseUnit={glucoseUnit} onPresentation={report} />;
        }}
      />}
    </div>
  );
}

/** The app's old hub address — the record — kept so old bookmarks and shortcuts still open. */
export function ConditionRedirect() {
  const { id = "" } = useParams();
  return <Navigate to={hubPath(id)} replace />;
}
