import { useFormatPreferences } from "@/lib/formatPreferences";
/**
 * About this archive — what it is, what is in it, and what this viewer does and doesn't show.
 *
 * The page that makes the whole thing honest. A reader who opens a folder years later needs
 * three answers: where did this come from, what does the folder contain, and is anything
 * missing from what I'm looking at? All three come from the archive's own `manifest.json`
 * (delivered through boot) and from this build's `COVERAGE` — the same module the exporter
 * stamps into `viewer-manifest.json`, so the page cannot claim more than the manifest does.
 */
import { EmptyState } from "@/components/ui/feedback";
import { formatDate, formatDateTime } from "@/lib/utils";
import { Card } from "@dossiermd/shared/ui/card";
import { Table, TBody, TD, TH, THead, TR } from "@dossiermd/shared/ui/table";
import { Info } from "lucide-react";
import { PageHeader } from "~/components/PageHeader";
import { COVERAGE } from "~/coverage";
import { BOOT_PROTOCOL } from "~/data/contract";
import { useBoot, useViewerContext } from "~/data/hooks";
import { DATASET_TILES, NAV_NA } from "~/registry";

export function About() {
  useFormatPreferences();
  const boot = useBoot();
  const ctx = useViewerContext();
  if (!boot) {
    return (
      <div className="mx-auto max-w-3xl">
        <PageHeader title="About this archive" />
        <EmptyState icon={<Info />} title="This archive's own header didn't load" />
      </div>
    );
  }
  const { manifest } = boot;
  const layout = Object.entries(manifest.layout ?? {});
  const counts = Object.entries(manifest.counts ?? {}).sort((a, b) => b[1] - a[1]);
  const hidden = ctx ? hiddenSections(ctx.flags, ctx.hidden_features) : [];
  const excluded = Object.entries(COVERAGE.datasets_excluded);

  return (
    <div className="mx-auto max-w-3xl">
      <PageHeader
        title="About this archive"
        subtitle={`${manifest.family.name} · exported ${formatDateTime(manifest.created_at)}`}
      />
      <div className="space-y-8">
        <Card className="p-4">
          <p className="text-sm">
            This is a complete, read-only copy of the {manifest.family.name} record, made with{" "}
            {manifest.application} on {formatDate(manifest.created_at)}
            {ctx ? ` by ${ctx.user.display_name}` : ""}. It needs no account, no server and no
            network: everything on these pages is read from files in this folder.
          </p>
          <p className="mt-2 text-sm text-muted-foreground">
            <strong>Your data lives in the folders, not in this viewer.</strong> The{" "}
            <code className="rounded bg-muted px-1 py-0.5 text-foreground">data/</code> folder
            holds one JSON file per resource type and{" "}
            <code className="rounded bg-muted px-1 py-0.5 text-foreground">documents/</code>{" "}
            holds every uploaded file in its original format. Both are readable without this
            page — you could delete{" "}
            <code className="rounded bg-muted px-1 py-0.5 text-foreground">viewer/</code> and
            lose nothing.
          </p>
        </Card>

        <section aria-labelledby="about-versions">
          <h2
            id="about-versions"
            className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
          >
            Provenance
          </h2>
          <div className="mt-3">
            <Table>
              <THead>
                <TR>
                  <TH>Field</TH>
                  <TH>Value</TH>
                </TR>
              </THead>
              <TBody>
                <Row label="Format" value={manifest.format} />
                <Row label="Schema version" value={String(manifest.schema_version)} />
                <Row label="Exported" value={formatDateTime(manifest.created_at)} />
                <Row label="Family" value={`${manifest.family.name} (${manifest.family.id})`} />
                {manifest.viewer && (
                  <Row label="Viewer version" value={manifest.viewer.version} />
                )}
                <Row
                  label="Boot protocol"
                  value={
                    manifest.viewer
                      ? `${manifest.viewer.boot_protocol} (this viewer speaks ${BOOT_PROTOCOL})`
                      : String(BOOT_PROTOCOL)
                  }
                />
                {!ctx && (
                  <Row
                    label="Date & time"
                    value={
                      manifest.display_format
                        ? "Using the family owner's date and time format"
                        : "Using this device's date and time format"
                    }
                  />
                )}
                {!ctx && manifest.display_format?.timezone && (
                  <Row label="Time zone" value={manifest.display_format.timezone} />
                )}
                {ctx && <Row label="Exported by" value={ctx.user.display_name} />}
                {ctx?.user.timezone && <Row label="Time zone" value={ctx.user.timezone} />}
                {ctx?.user.unit_system && <Row label="Units" value={ctx.user.unit_system} />}
              </TBody>
            </Table>
          </div>
        </section>

        {layout.length > 0 && (
          <section aria-labelledby="about-layout">
            <h2
              id="about-layout"
              className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
            >
              What each folder is
            </h2>
            <div className="mt-3">
              <Table>
                <THead>
                  <TR>
                    <TH>Path</TH>
                    <TH>What it holds</TH>
                  </TR>
                </THead>
                <TBody>
                  {layout.map(([path, description]) => (
                    <TR key={path}>
                      <TD>
                        <code className="rounded bg-muted px-1 py-0.5">{path}</code>
                      </TD>
                      <TD>{description}</TD>
                    </TR>
                  ))}
                </TBody>
              </Table>
            </div>
          </section>
        )}

        <section aria-labelledby="about-counts">
          <h2
            id="about-counts"
            className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
          >
            What&rsquo;s in it
          </h2>
          <div className="mt-3">
            <Table>
              <THead>
                <TR>
                  <TH>Resource</TH>
                  <TH align="right">Rows</TH>
                  <TH>Shown in this viewer</TH>
                </TR>
              </THead>
              <TBody>
                {counts.map(([key, count]) => (
                  <TR key={key}>
                    <TD>{DATASET_TILES[key]?.label ?? key}</TD>
                    <TD align="right" className="tabular-nums">
                      {count}
                    </TD>
                    <TD>
                      {COVERAGE.datasets_excluded[key]
                        ? COVERAGE.datasets_excluded[key]
                        : key === "photos" || COVERAGE.datasets.includes(key)
                          ? "Yes"
                          : "Not on any page — the rows are in data/"}
                    </TD>
                  </TR>
                ))}
              </TBody>
            </Table>
          </div>
          {excluded.length > 0 && (
            <p className="mt-2 text-xs text-ink-3">
              {excluded.length} resource{excluded.length === 1 ? "" : "s"} are deliberately not
              rendered here; the reason is in the table.
            </p>
          )}
        </section>

        <section aria-labelledby="about-hidden">
          <h2
            id="about-hidden"
            className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
          >
            Sections
          </h2>
          <div className="mt-3 space-y-3">
            <Card className="p-4">
              <p className="text-sm">
                {hidden.length === 0
                  ? "Every section this viewer has is showing."
                  : `${hidden.length} section${
                      hidden.length === 1 ? " was" : "s were"
                    } switched off by whoever exported this archive (${hidden.join(
                      ", ",
                    )}), so the copy hides ${hidden.length === 1 ? "it" : "them"} too. Nothing was left out of the export — use “show hidden sections” in the menu to read ${
                      hidden.length === 1 ? "it" : "them"
                    }.`}
              </p>
            </Card>
            <Card className="p-4">
              <p className="text-sm font-medium">What the app has and this viewer never will</p>
              <ul className="mt-2 space-y-1 text-sm text-muted-foreground">
                {Object.entries(NAV_NA).map(([route, reason]) => (
                  <li key={route}>
                    <span className="font-medium text-foreground">{route}</span> — {reason}
                  </li>
                ))}
              </ul>
            </Card>
          </div>
        </section>
      </div>
    </div>
  );
}

function Row({ label, value }: { label: string; value: string }) {
  return (
    <TR>
      <TD>{label}</TD>
      <TD className="break-all">{value}</TD>
    </TR>
  );
}

/** The feature keys the export-time snapshot switched off — the same composition the shell
 *  applies (`(flags[key] ?? true) && !hidden_features.includes(key)`), read from the snapshot
 *  itself so this page reports what the archive says, not what the nav happens to render. */
function hiddenSections(flags: Record<string, boolean>, hiddenFeatures: string[]): string[] {
  const off = new Set<string>(hiddenFeatures);
  for (const [key, on] of Object.entries(flags)) if (!on) off.add(key);
  // This flag gates live actions; saved archive explanations remain readable.
  off.delete("record_explanations");
  return [...off].sort();
}
