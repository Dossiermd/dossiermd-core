import { useQuery } from "@tanstack/react-query";
import { useEffect, useState, type ReactNode } from "react";
import { TileConfigForm } from "@/components/hubs/TileConfigForm";
import { tileKindFlag } from "@/components/hubs/HubRichTile";
import { LoadError } from "@/components/ui/feedback";
import { useFeatureFlags } from "@/lib/featureFlags";
import { useOffline } from "@/lib/offlineState";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { api } from "@/lib/api";
import { defaultWidth, draftProblem, draftToTile, newTileId, type TileDraft } from "@/lib/hubEditor";
import { HubCopy, isAnalysisKind, TILE_KIND_GROUPS, TILE_KIND_LABELS } from "@/lib/hubs";
import type { HubTile as HubTileConfig, HubWindow, TileKind, TileResult } from "@/lib/hubTypes";
import { useHubCapability, useHubData, useHubSeries } from "@/lib/useHubs";

/**
 * "Add tile": pick a kind (grouped per T4; analysis kinds only with
 * `hub_builder`), configure it, and see it LIVE — the preview resolves the draft tile through
 * `POST …/hub-data` before anything is saved. Also edits an existing tile (`initial`).
 */
export function AddTileDialog({
  open,
  onOpenChange,
  familyId,
  memberId,
  window,
  existingIds,
  initial = null,
  allowAnalysis,
  onSubmit,
  renderPreview,
}: {
  open: boolean;
  onOpenChange: (o: boolean) => void;
  familyId: string;
  memberId: string;
  window: HubWindow;
  existingIds: string[];
  initial?: TileDraft | null;
  allowAnalysis: boolean;
  onSubmit: (d: TileDraft) => void;
  renderPreview: (tile: HubTileConfig, result: TileResult | undefined, loading: boolean, timeZone?: string, failed?: boolean) => ReactNode;
}) {
  const { canBuild } = useHubCapability();
  const flag = useFeatureFlags();
  const offline = useOffline();
  const [draft, setDraft] = useState<TileDraft | null>(initial);
  useEffect(() => {
    if (open) setDraft(initial);
  }, [open, initial]);
  const kindAvailable = (kind: TileKind) => {
    const key = tileKindFlag(kind);
    return (!key || flag(key)) && (allowAnalysis || !isAnalysisKind(kind));
  };
  const available = open && canBuild && !offline;
  const selectedAvailable = available && !!draft && kindAvailable(draft.kind);
  const needsSeries = !!draft && ["stat", "chart", "adherence", "lab_trend", "overlay", "correlation", "compare", "medications", "episodes", "assessment"].includes(draft.kind);
  const series = useHubSeries(familyId, memberId, selectedAvailable && needsSeries);
  const packs = useQuery({
    queryKey: ["condition-pack-catalog", familyId],
    queryFn: () => api.getConditionPackCatalog(familyId),
    enabled: selectedAvailable && draft?.kind === "triggers",
    staleTime: Infinity,
  });
  const problem = draft ? draftProblem(draft) : null;
  const choices = draft?.kind === "triggers" ? packs : needsSeries ? series : null;
  const choicesReady = !choices || choices.isSuccess;
  const tile = selectedAvailable && draft && !problem && choicesReady ? draftToTile(draft) : null;
  const preview = useHubData(familyId, memberId, tile ? { tiles: [tile] } : null, draft?.window ?? window);
  const choose = (kind: TileKind) => setDraft({ id: initial?.id ?? newTileId(existingIds), kind, width: defaultWidth(kind) });

  if (!canBuild || offline || (draft && !kindAvailable(draft.kind))) return null;
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-3xl">
        <DialogHeader>
          <DialogTitle>{initial ? HubCopy.editTile : HubCopy.addTile}</DialogTitle>
          <DialogDescription>{draft ? TILE_KIND_LABELS[draft.kind] : "What should this tile show?"}</DialogDescription>
        </DialogHeader>
        {!draft ? (
          <div className="space-y-4">
            {TILE_KIND_GROUPS.map((g) => {
              const kinds = g.kinds.filter(kindAvailable);
              if (kinds.length === 0) return null;
              return (
                <section key={g.label}>
                  <h3 className="mb-2 text-xs font-semibold uppercase tracking-[0.12em] text-ink-3">{g.label}</h3>
                  <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
                    {kinds.map((k) => (
                      <Button key={k} type="button" variant="outline" onClick={() => choose(k)}>
                        {TILE_KIND_LABELS[k]}
                      </Button>
                    ))}
                  </div>
                </section>
              );
            })}
          </div>
        ) : choices?.isError ? (
          <LoadError variant="inline" title={HubCopy.choicesReadError} onRetry={() => void choices.refetch()} />
        ) : !choicesReady ? (
          <p role="status">{HubCopy.loadingChoices}</p>
        ) : (
          <div className="grid gap-4 md:grid-cols-2">
            <TileConfigForm
              draft={draft}
              onChange={setDraft}
              series={series.data ?? []}
              packs={(packs.data?.packs ?? []).map((p) => ({ key: p.key, label: p.label }))}
            />
            <div aria-live="polite">
              {preview.denied ? (
                <LoadError variant="inline" title="You don't have access to this." onRetry={() => void preview.refetch()} />
              ) : tile ? (
                <>
                  {renderPreview(tile, preview.data?.tiles[0], preview.isFetching, preview.data?.tz, preview.isError)}
                  {preview.isError && <Button variant="outline" onClick={() => void preview.refetch()}>Try again</Button>}
                </>
              ) : (
                <p className="text-sm text-muted-foreground">{problem}</p>
              )}
            </div>
          </div>
        )}
        <div className="mt-4 flex justify-end gap-2">
          {draft && !initial && (
            <Button type="button" variant="ghost" onClick={() => setDraft(null)}>
              Back
            </Button>
          )}
          <Button type="button" variant="ghost" onClick={() => onOpenChange(false)}>
            {HubCopy.cancel}
          </Button>
          <Button type="button" disabled={!selectedAvailable || !draft || !!problem || !choicesReady} onClick={() => draft && onSubmit(draft)}>
            {initial ? HubCopy.done : HubCopy.addTile}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
