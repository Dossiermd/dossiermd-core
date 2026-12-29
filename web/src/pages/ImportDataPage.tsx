import { useFormatPreferences } from "@/lib/formatPreferences";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, FileUp, Smartphone, Trash2 } from "lucide-react";
import { useState, type ReactNode } from "react";
import { toast } from "sonner";
import { FileDropSurface } from "@/components/FileDropSurface";
import { ImportPreviewCard } from "@/components/ImportPreviewCard";
import { PageHeader } from "@/components/PageHeader";
import { WriteGate } from "@/components/WriteGate";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Disclosure } from "@/components/ui/disclosure";
import {
  ActionLink,
  CardNote,
  DividedList,
  IconTile,
  ListRow,
  SectionCard,
} from "@/components/ui/section";
import { api, ApiError } from "@/lib/api";
import { readBudgetErrorMessage } from "@/lib/readBudgetMessages";
import { useFeatureFlags } from "@/lib/featureFlags";
import { integrationFlagKey } from "@/lib/integrations";
import type { HealthSource, ImportPreview, ImportRun, SourceKind } from "@/lib/types";
import { formatDate } from "@/lib/utils";
import { useActiveMember } from "@/providers/ActiveMemberProvider";
import { useMemberRoute } from "@/lib/memberRoute";
import { importForPersonBanner } from "@/lib/measurementBackEntry";
import { ownWrite } from "@/lib/realtime";
import { seriesLabel } from "@/lib/schedule";
import { useNavigate, useSearchParams } from "react-router-dom";
import { useUnit } from "@/providers/UnitProvider";

/**
 * The seven parsers the backend actually ships, with the "where do I get this file"
 * guidance harvested from a now-retired import dialog's FORMATS.
 *
 * Mirrors `app/services/health_import.py IMPORTERS` key for key — if a parser is added or
 * removed there, change this in the same unit of work. Detection itself is SERVER-side and
 * has no client twin: the format list has already drifted 4-vs-7 twice, and a
 * heuristic replicated in TypeScript, Kotlin and Swift is that same mechanism. What lives
 * here is label + accept + guidance, none of which can drift into wrong data.
 *
 * Exported for ONE reason: `ImportDataPage.test.tsx` reads `IMPORTERS` out of
 * `app/services/health_import.py` at test time and asserts these seven `value`s are exactly
 * that set. That guard is what stops the 4-vs-7 drift a third time — the contract cannot do it
 * (`format` is a plain `str` on every import DTO), so do not replace it with a literal, and do
 * not un-export this to tidy the module.
 */
export const FORMATS: { value: string; label: string; accept: string; hint: ReactNode }[] = [
  {
    value: "apple_health",
    label: "Apple Health",
    accept: ".zip,.xml",
    hint: (
      <>
        On iPhone: Health app → your profile → <em>Export All Health Data</em>. Upload the{" "}
        <span className="font-mono text-xs">export.zip</span> (or its{" "}
        <span className="font-mono text-xs">export.xml</span>). A full export is often larger
        than the upload limit — if it is, sync from the iPhone app instead, which reads
        HealthKit on-device.
      </>
    ),
  },
  {
    value: "google_fit",
    label: "Google Fit",
    accept: ".csv,.zip",
    hint: (
      <>
        From <span className="font-mono text-xs">takeout.google.com</span> → Fit. Upload{" "}
        <span className="font-mono text-xs">Daily activity metrics.csv</span> (or the whole
        Takeout zip).
      </>
    ),
  },
  {
    value: "fitbit",
    label: "Fitbit",
    accept: ".zip,.json",
    hint: (
      <>
        From <span className="font-mono text-xs">takeout.google.com</span> → Fitbit. Upload the
        Takeout zip (or a metric <span className="font-mono text-xs">.json</span>). Imports
        weight, resting heart rate, and daily steps.
      </>
    ),
  },
  {
    value: "garmin",
    label: "Garmin Connect",
    accept: ".csv,.zip",
    hint: (
      <>
        On <span className="font-mono text-xs">connect.garmin.com</span>, open a metric page
        (Weight, Heart Rate, Steps) → <em>Export to CSV</em>, then upload it here.
      </>
    ),
  },
  {
    value: "dexcom",
    label: "Dexcom (Clarity)",
    accept: ".csv",
    hint: (
      <>
        From <span className="font-mono text-xs">clarity.dexcom.com</span> → <em>Export</em>.
        Imports your glucose (EGV) history.
      </>
    ),
  },
  {
    value: "libreview",
    label: "FreeStyle Libre (LibreView)",
    accept: ".csv",
    hint: (
      <>
        From <span className="font-mono text-xs">libreview.com</span> → account →{" "}
        <em>Download glucose data</em>. Imports your glucose history. (For live Libre 2 data,
        point Juggluco / xDrip+ at Health Connect and sync from the phone.)
      </>
    ),
  },
  {
    value: "csv",
    label: "Generic CSV",
    accept: ".csv,text/csv",
    hint: (
      <>
        Columns for metric, value, and date (e.g.{" "}
        <span className="font-mono text-xs">metric,value,unit,date</span>); blood pressure can
        be <span className="font-mono text-xs">120/80</span>.
      </>
    ),
  },
];

/** The union of every format's `accept`. There is no format picker before the upload —
 *  the server sniffs the file and asks for one confirming tap only when it isn't certain. */
const ACCEPT = ".csv,.zip,.xml,.json,text/csv,application/zip,application/xml,application/json";

/** Absorbed from the retired health-sources provenance card — this is
 *  now its only copy. */
const KIND_LABEL: Record<SourceKind, string> = {
  google_health: "Google Health",
  apple_health: "Apple Health",
  device: "Device",
  file_import: "File import",
  other: "Other",
};

/** History list. The limit is part of the key so "View all" is a wider page, not a route. */
export const importRunsKey = (familyId: string, limit: number) => ["import-runs", familyId, limit];

/**
 * The staged dry run. It lives in the query cache rather than component state because it IS
 * server state — a real `ImportRun` row sits in `pending` on the server until it is committed
 * or reaped by the expiry cron — and because that makes every preview state renderable in
 * Storybook without a network.
 */
export const importStagingKey = (familyId: string) => ["import-staging", familyId];

export interface ImportStaging {
  /** The picked file, kept so changing the person or the format can RE-RUN the preview: a
   *  staged run's member_id is immutable server-side, and every figure on screen was computed
   *  by deduping against that person's history. */
  file: File;
  preview: ImportPreview;
  /** Set once the staged run has been committed — the card then reads its figures from here. */
  run: ImportRun | null;
}

/**
 * "Import data" — the single home for file-based health-data ingestion. `/integrations` keeps
 * only the ongoing, automated connections (OAuth wearables, phone sync, and the LibreView card,
 * whose live pull runs on-device in the phone apps — web collects no credentials for it);
 * everything one-off and file-shaped lives here: all seven parsers, the dry-run
 * preview, the persisted import history, and the provenance inventory.
 *
 * Realtime: `RealtimeBridge` invalidates `[resource, family_id]` generically, so the server's
 * `import-runs` publish refreshes the history list here with no wiring of its own.
 */
export function ImportDataPage() {
  useFormatPreferences();
  const { activeUnit } = useUnit();
  const { members, selfId } = useActiveMember();
  // `?member=` (a measurement page's "Import readings from a file") picks the person,
  // and the header switcher rewrites it; `?metric=` is context only — the importer has no metric
  // filter, so nothing here claims to restrict the file to that series.
  const { activeMember: routeMember } = useMemberRoute({ basePath: "/import-data", selfId, mode: "query" });
  const [search] = useSearchParams();
  const requestedMetric = search.get("metric");
  // The one validated target: only a person on this family's roster may be uploaded for.
  // A person whose health details live in another family (linked_unit_name) is never an import
  // target here. TWIN: Android ImportDataScreen / iOS ImportDataScreen roster check.
  const target = members.find((m) => m.id === routeMember && !m.linked_unit_name);
  const activeMemberId = target?.id ?? "";
  const qc = useQueryClient();
  const flag = useFeatureFlags();
  const familyId = activeUnit?.id;
  const importEnabled = flag(integrationFlagKey("file_import"));

  const navigate = useNavigate();
  const [expanded, setExpanded] = useState(false);
  const [confirmSource, setConfirmSource] = useState<HealthSource | null>(null);
  const limit = expanded ? 100 : 20;

  const runs = useQuery({
    queryKey: importRunsKey(familyId ?? "", limit),
    queryFn: () => api.listImportRuns(familyId!, { limit }),
    enabled: !!familyId,
  });
  const sources = useQuery({
    queryKey: ["health-sources", familyId, activeMemberId],
    queryFn: () => api.listHealthSources(familyId!, activeMemberId),
    enabled: !!familyId && !!activeMemberId,
  });
  // Never fetches: the cache is the store for the staged run (see importStagingKey).
  const staging = useQuery<ImportStaging | null>({
    queryKey: importStagingKey(familyId ?? ""),
    queryFn: async () => null,
    enabled: false,
  });
  const stage = staging.data ?? null;

  const preview = useMutation({
    mutationFn: (v: { file: File; memberId: string; format?: string }) =>
      api.previewMeasurementImport(familyId!, v.memberId, v.file, v.format),
    onSuccess: (res, v) =>
      qc.setQueryData<ImportStaging | null>(importStagingKey(familyId!), () => ({
        file: v.file,
        preview: res,
        run: null,
      })),
    // A refusal (e.g. import_dedup_window_too_large) keeps the staged file, person and preview.
    onError: (err) =>
      toast.error(readBudgetErrorMessage(err) ?? (err instanceof ApiError ? err.message : "We couldn't read that file.")),
  });

  const commit = useMutation({
    mutationFn: (runId: string) =>
      ownWrite(qc, familyId!, ["measurements", "import-runs"], () => api.commitMeasurementImport(familyId!, runId),
        // A file with nothing new changes no reading, and the server says so.
        (run, resource) => resource === "import-runs" || run.created > 0),
    onSuccess: (run) => {
      qc.setQueryData<ImportStaging | null>(importStagingKey(familyId!), (prev) =>
        prev ? { ...prev, run } : null,
      );
      qc.invalidateQueries({ queryKey: ["health-sources", familyId] });
      toast.success(`Imported ${run.created} reading${run.created === 1 ? "" : "s"}`);
    },
    onError: (err) => toast.error(readBudgetErrorMessage(err)
      ?? (err instanceof ApiError ? err.message : "The import could not be saved. Try again.")),
  });

  const removeSource = useMutation({
    mutationFn: (id: string) => api.deleteHealthSource(familyId!, id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["health-sources", familyId] });
      toast.success("Source removed");
    },
    onError: () => toast.error("Could not remove source."),
    onSettled: () => setConfirmSource(null),
  });

  if (!activeUnit) return null;

  const limits = runs.data?.limits;
  const allRuns = runs.data?.runs ?? [];
  const visibleRuns = expanded ? allRuns : allRuns.slice(0, 3);
  const activeMember = target;
  const busy = preview.isPending || commit.isPending;

  const clearStage = () => qc.setQueryData<ImportStaging | null>(importStagingKey(familyId!), null);

  // `status="failed"` is written ONLY by `mark_import_run_failed` — the parse succeeded (these
  // Tier-0 counts are real) and the COMMIT write raised. Say so: this must never read as a file
  // problem ("couldn't read") when the file read fine and the SAVE is what failed. Binding
  // three-client twin (root CLAUDE.md) — Android `ImportRuns.kt` / iOS `ImportRuns.swift`
  // `importRunSummary` carry the identical literal.
  const runSummary = (r: ImportRun) =>
    r.status === "failed"
      ? `Import failed · 0 of ${(r.rows + r.truncated + r.skipped).toLocaleString()} saved`
      : `${r.created.toLocaleString()} new · ${r.duplicates.toLocaleString()} already there` +
        (r.skipped > 0 ? ` · ${r.skipped.toLocaleString()} unreadable` : "");

  return (
    <div className="">
      <PageHeader
        title="Import data"
        description="Bring readings in from a file you already have."
      />

      <div className="space-y-6">
        {importEnabled && (
          <div className="overflow-hidden rounded-xl border border-border bg-card">
            <div className="p-6">
              {requestedMetric && target && !stage && (
                <div role="note" className="mb-4 space-y-1 rounded-lg border border-border bg-muted/40 px-4 py-3 text-sm">
                  <p>{importForPersonBanner(target.display_name)}</p>
                  <p className="text-muted-foreground">Opened from: {seriesLabel(requestedMetric)}</p>
                </div>
              )}
              {stage ? (
                <ImportPreviewCard
                  key={stage.preview.run_id}
                  preview={stage.preview}
                  result={stage.run}
                  members={members}
                  formats={FORMATS}
                  busy={busy}
                  onMemberChange={(memberId) =>
                    preview.mutate({
                      file: stage.file,
                      memberId,
                      format: stage.preview.format,
                    })
                  }
                  onFormatChange={(format) =>
                    preview.mutate({
                      file: stage.file,
                      memberId: stage.preview.member_id,
                      format,
                    })
                  }
                  onCommit={() => commit.mutate(stage.preview.run_id)}
                  onDone={clearStage}
                  onViewReadings={() => navigate(`/measurements/${stage.preview.member_id}`)}
                />
              ) : (
                !target ? (members.length === 0 ? (
                  <p className="rounded-xl border border-dashed border-border bg-muted/40 p-8 text-center text-sm text-muted-foreground">Checking who these readings are for…</p>
                ) : (
                  <p role="alert" className="rounded-xl border border-dashed border-border bg-muted/40 p-8 text-center text-sm text-muted-foreground">
                    We couldn&rsquo;t find that person in this family. Choose who these readings are for with
                    the person switcher at the top of the page.
                  </p>
                )) : <WriteGate
                  block
                  fallback={
                    <div className="rounded-xl border border-dashed border-border bg-muted/40 p-8 text-center">
                      <p className="text-sm text-muted-foreground">
                        You have view-only access — importing needs edit access. Ask someone
                        with edit access to import it for you.
                      </p>
                    </div>
                  }
                >
                  <FileDropSurface
                    accept={ACCEPT}
                    busy={preview.isPending}
                    hint={
                      limits
                        ? `CSV, ZIP or XML · up to ${limits.max_upload_mb} MB`
                        : "CSV, ZIP or XML"
                    }
                    onFile={(file) => {
                      // Rechecked on use as well as render: never a fallback to self.
                      if (target && flag(integrationFlagKey("file_import"))) preview.mutate({ file, memberId: target.id });
                    }}
                  />
                </WriteGate>
              )}
            </div>

            {!stage && (
              <>
                <div className="flex flex-wrap items-center gap-x-3 gap-y-2 border-t border-border px-6 py-4">
                  {FORMATS.map((f) => (
                    <span
                      key={f.value}
                      className="rounded-full bg-muted px-3 py-1 text-xs font-medium text-muted-foreground"
                    >
                      {f.label}
                    </span>
                  ))}
                  <a
                    href="#supported-formats"
                    className="ml-auto text-[12px] font-semibold text-primary hover:underline"
                  >
                    See guides
                  </a>
                </div>
                <div className="border-t border-border bg-muted/40 px-6 py-3">
                  <p className="flex items-center gap-2 text-[13px] font-medium text-sage">
                    <CheckCircle2 className="size-4 shrink-0" aria-hidden="true" />
                    Safe to re-import — we skip readings you already have
                    {limits
                      ? `, up to ${limits.max_parse_rows.toLocaleString()} readings a file.`
                      : "."}
                  </p>
                </div>
              </>
            )}
          </div>
        )}

        <SectionCard
          label="Recent imports"
          action={
            allRuns.length > 3 && !expanded ? (
              <button type="button" onClick={() => setExpanded(true)}>
                <ActionLink>View all</ActionLink>
              </button>
            ) : undefined
          }
        >
          {visibleRuns.length > 0 ? (
            <DividedList>
              {visibleRuns.map((r) => (
                <ListRow
                  key={r.id}
                  leading={
                    <IconTile
                      size={32}
                      tone={r.status === "failed" ? "clay" : r.created > 0 ? "sage" : "muted"}
                    >
                      <FileUp />
                    </IconTile>
                  }
                  title={r.filename}
                  subtitle={runSummary(r)}
                  trailing={
                    <span className="shrink-0 text-[12px] text-muted-foreground">
                      {formatDate(r.created_at)}
                    </span>
                  }
                />
              ))}
            </DividedList>
          ) : (
            <p className="text-sm text-muted-foreground">
              Nothing imported yet. Every import you run is listed here with what it brought in.
            </p>
          )}
        </SectionCard>

        <SectionCard label="Where your readings come from">
          <CardNote>
            Sources feeding {activeMember?.display_name ?? "this person"}&rsquo;s record — use
            the switcher top-right to change who.
          </CardNote>
          {sources.data && sources.data.length > 0 ? (
            <DividedList>
              {sources.data.map((s) => (
                <ListRow
                  key={s.id}
                  leading={
                    <IconTile size={32} tone={s.reading_count > 0 ? "sage" : "muted"}>
                      <Smartphone />
                    </IconTile>
                  }
                  title={s.label}
                  subtitle={`${s.reading_count.toLocaleString()} reading${s.reading_count === 1 ? "" : "s"}${
                    s.last_synced_at ? ` · ${formatDate(s.last_synced_at)}` : ""
                  }`}
                  trailing={
                    <span className="flex shrink-0 items-center gap-1">
                      <Badge variant="secondary">{KIND_LABEL[s.kind]}</Badge>
                      <WriteGate>
                        <Button
                          variant="ghost"
                          size="icon"
                          className="size-7"
                          aria-label={`Remove ${s.label}`}
                          disabled={removeSource.isPending}
                          onClick={() => setConfirmSource(s)}
                        >
                          <Trash2 />
                        </Button>
                      </WriteGate>
                    </span>
                  }
                />
              ))}
            </DividedList>
          ) : (
            <p className="text-sm text-muted-foreground">
              Nothing has fed this record yet. Import a file above, or sync from the phone app —
              Health Connect on Android, HealthKit on iOS.
            </p>
          )}
        </SectionCard>

        <SectionCard id="supported-formats" label="Supported formats">
          <CardNote>Where to find the export file, service by service.</CardNote>
          <div className="space-y-2">
            {FORMATS.map((f) => (
              <Disclosure key={f.value} label={f.label}>
                <p className="text-[13px] leading-relaxed text-muted-foreground">{f.hint}</p>
              </Disclosure>
            ))}
            <Disclosure label="Something else">
              <p className="text-[13px] leading-relaxed text-muted-foreground">
                Reshape it into the generic CSV columns (
                <span className="font-mono text-xs">metric,value,unit,date</span>) and upload
                that — or, for anything your phone already collects, sync from the mobile app
                instead of exporting a file at all.
              </p>
            </Disclosure>
          </div>
        </SectionCard>
      </div>

      <ConfirmDialog
        open={!!confirmSource}
        onOpenChange={(o) => !o && !removeSource.isPending && setConfirmSource(null)}
        destructive
        title={confirmSource ? `Remove ${confirmSource.label}?` : ""}
        description="This removes it from your sources list. Readings already imported stay in your record."
        confirmLabel="Remove source"
        loading={removeSource.isPending}
        onConfirm={() => confirmSource && removeSource.mutate(confirmSource.id)}
      />
    </div>
  );
}
