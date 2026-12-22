import { ArrowDown, ArrowUp, Pencil, Plus, Trash2 } from "lucide-react";
import { useMemo, useRef, useState, type ReactNode } from "react";
import { AddTileDialog } from "@/components/hubs/AddTileDialog";
import { HubConflictDialog } from "@/components/hubs/HubConflictDialog";
import { HubGrid } from "@/components/hubs/HubGrid";
import { tileKindFlag } from "@/components/hubs/HubRichTile";
import { HubTileView } from "@/components/hubs/HubTileView";
import { TimeRangeChips } from "@/components/TimeRangeChips";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input, Select } from "@/components/ui/input";
import { LoadError, LoadingScreen } from "@/components/ui/feedback";
import { Field } from "@/components/ui/label";
import { ApiError } from "@/lib/api";
import { useFeatureFlagResolution, useFeatureFlags } from "@/lib/featureFlags";
import { useHubCapability } from "@/lib/useHubs";
import { tileHeading } from "@/lib/hubChart";
import {
  draftProblem,
  draftToTile,
  hubWindowToSel,
  moveTile,
  moveTileTo,
  removeTile,
  selToHubWindow,
  SIZE_OPTIONS,
  sizeKey,
  tileToDraft,
  type TileDraft,
} from "@/lib/hubEditor";
import { HubCopy, TILE_KIND_LABELS } from "@/lib/hubs";
import type { Hub, HubTile as HubTileConfig, HubUpdate, HubWindow } from "@/lib/hubTypes";
import type { Member } from "@/lib/types";
import { useHubData, useHubTemplates } from "@/lib/useHubs";

const MAX_TILES = 24;

/**
 * Edit mode: add / configure / reorder (drag, or Move up/down for keyboards) /
 * resize / remove tiles on a LOCAL draft, then ONE `PUT` with the hub's version. A 409 offers
 * Load theirs / Keep mine; both use the 409's `current` hub or re-read it, and Keep mine
 * re-sends this draft on that version. Nothing is written until Save; Cancel drops the draft.
 */
export function HubEditor({
  familyId,
  member,
  hub,
  window,
  onWindowChange,
  inApp,
  openTemplates = false,
  onSave,
  onReload,
  onSaved,
  onLoadTheirs,
  onCancel,
  footer,
  offline = false,
}: {
  familyId: string;
  member: Member;
  hub: Hub;
  window: HubWindow;
  onWindowChange: (w: HubWindow) => void;
  inApp?: Parameters<typeof HubTileView>[0]["inApp"];
  openTemplates?: boolean;
  onSave: (update: HubUpdate) => Promise<Hub>;
  onReload: () => Promise<Hub>;
  onSaved: (hub: Hub) => void;
  onLoadTheirs: (hub: Hub) => void;
  onCancel: () => void;
  footer?: ReactNode;
  offline?: boolean;
}) {
  const { canBuild, readiness } = useHubCapability();
  const flag = useFeatureFlags();
  const visibility = useFeatureFlagResolution();
  const available = canBuild && !offline;
  const availableNow = useRef(available);
  availableNow.current = available;
  const [baseHub] = useState(hub);
  const [title, setTitle] = useState(hub.title);
  const [draft, setDraft] = useState<TileDraft[]>(() => hub.tiles.map(tileToDraft));
  const [adding, setAdding] = useState(false);
  const [editing, setEditing] = useState<TileDraft | null>(null);
  const [dragId, setDragId] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [conflict, setConflict] = useState(false);
  // the 409 body carries the current hub (`{detail: {code, current}}`); when it doesn't
  // (an older server, a proxy), Load theirs / Keep mine re-read it instead.
  const [conflictHub, setConflictHub] = useState<Hub | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [templatesOpen, setTemplatesOpen] = useState(openTemplates);
  const templates = useHubTemplates(familyId, templatesOpen && available);

  const tiles = useMemo(() => draft.map(draftToTile), [draft]);
  const valid = useMemo(() => draft.filter((d) => draftProblem(d) == null).map(draftToTile), [draft]);
  const visible = (tile: HubTileConfig) => {
    const key = tileKindFlag(tile.kind);
    return readiness === "resolved" && (!key || flag(key));
  };
  const visibleTiles = tiles.filter(visible);
  const visibleValid = valid.filter(visible);
  const data = useHubData(familyId, member.id, available && visibleValid.length ? { tiles: visibleValid } : null, window);
  const results = new Map((data.data?.tiles ?? []).map((r) => [r.tile_id, r]));
  const denied = data.denied;

  const save = async (version: number) => {
    if (!availableNow.current || saving) return;
    const broken = draft.find((d) => draftProblem(d) != null);
    if (broken) {
      setError(`Finish setting up the “${broken.title || TILE_KIND_LABELS[broken.kind]}” tile first.`);
      return;
    }
    setSaving(true);
    setError(null);
    try {
      const saved = await onSave({
        version,
        title: title.trim(),
        default_window: window,
        tiles: draft.map(draftToTile),
        record_id: baseHub.record_id ?? null,
        position: baseHub.position,
      });
      onSaved(saved);
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        setConflictHub((e.detail as { current?: Hub } | undefined)?.current ?? null);
        setConflict(true);
      } else setError(e instanceof ApiError ? e.message : "Couldn't save this hub. Check your connection and try again.");
    } finally {
      setSaving(false);
    }
  };

  const reloadThen = async (then: (fresh: Hub) => void | Promise<void>) => {
    if (!availableNow.current || saving) return;
    setSaving(true);
    try {
      const fresh = conflictHub ?? (await onReload());
      if (!availableNow.current) return;
      setConflict(false);
      setConflictHub(null);
      await then(fresh);
    } catch {
      setError("Couldn't fetch the latest version of this hub. Try again.");
    } finally {
      setSaving(false);
    }
  };

  const toolbar = (tile: HubTileConfig, index: number) => {
    const name = tileHeading(tile, results.get(tile.id));
    return (
      <div className="flex items-center gap-1">
        <Button type="button" variant="ghost" size="icon" className="size-7" aria-label={`${HubCopy.moveUp}: ${name}`} disabled={!available || index === 0} onClick={() => setDraft((d) => moveTile(d, tile.id, -1))}>
          <ArrowUp />
        </Button>
        <Button type="button" variant="ghost" size="icon" className="size-7" aria-label={`${HubCopy.moveDown}: ${name}`} disabled={!available || index === draft.length - 1} onClick={() => setDraft((d) => moveTile(d, tile.id, 1))}>
          <ArrowDown />
        </Button>
        <Select
          aria-label={`${HubCopy.size}: ${name}`}
          disabled={!available}
          className="h-7 w-auto py-0 text-xs"
          value={sizeKey(tile.width ?? "half", tile.height ?? "short")}
          onChange={(e) => {
            const o = SIZE_OPTIONS.find((x) => sizeKey(x.width, x.height) === e.target.value);
            if (o) setDraft((d) => d.map((t) => (t.id === tile.id ? { ...t, width: o.width, height: o.height } : t)));
          }}
        >
          {SIZE_OPTIONS.map((o) => (
            <option key={sizeKey(o.width, o.height)} value={sizeKey(o.width, o.height)}>
              {o.label}
            </option>
          ))}
        </Select>
        <Button type="button" variant="ghost" size="icon" className="size-7" aria-label={`${HubCopy.editTile}: ${name}`} disabled={!available} onClick={() => setEditing(draft.find((d) => d.id === tile.id) ?? null)}>
          <Pencil />
        </Button>
        <Button type="button" variant="ghost" size="icon" className="size-7" aria-label={`${HubCopy.removeTile}: ${name}`} disabled={!available} onClick={() => setDraft((d) => removeTile(d, tile.id))}>
          <Trash2 />
        </Button>
      </div>
    );
  };

  const preview = (tile: HubTileConfig, result: Parameters<typeof HubTileView>[0]["result"], loading: boolean, timeZone?: string, failed = false) => (
    <HubGrid tiles={[tile]} editing scopeKey={JSON.stringify([familyId, member.id, hub.id, window, "preview"])}
      renderTile={(t, _i, report) => <HubTileView tile={t} result={result} loading={loading} failed={failed} memberId={member.id} recordId={hub.record_id ?? null}
        subject={member} timeZone={timeZone} inApp={inApp} onPresentation={report} />} />
  );

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end gap-3">
        <div className="min-w-[14rem] flex-1">
          <Field label={HubCopy.hubName} htmlFor="hub-title">
            <Input id="hub-title" value={title} maxLength={120} disabled={!available} onChange={(e) => setTitle(e.target.value)} />
          </Field>
        </div>
        <Button type="button" onClick={() => setAdding(true)} disabled={!available || draft.length >= MAX_TILES}>
          <Plus /> {HubCopy.addTile}
        </Button>
        {draft.length === 0 && (
          <Button type="button" variant="outline" disabled={!available} onClick={() => setTemplatesOpen(true)}>
            {HubCopy.startFromTemplate}
          </Button>
        )}
        <div className="ml-auto flex gap-2">
          <Button type="button" variant="ghost" onClick={onCancel}>
            {HubCopy.cancel}
          </Button>
          <Button type="button" onClick={() => void save(baseHub.version)} disabled={!available || saving || !title.trim()}>
            {HubCopy.save}
          </Button>
        </div>
      </div>
      <fieldset disabled={!available}>
        <TimeRangeChips value={hubWindowToSel(window)} onChange={(s) => { if (available) onWindowChange(selToHubWindow(s)); }} />
      </fieldset>
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
      {draft.length >= MAX_TILES && <p className="text-xs text-muted-foreground">A hub holds up to {MAX_TILES} tiles.</p>}

      {readiness === "pending" ? <LoadingScreen /> : readiness === "error" ? (
        <LoadError title="Couldn't check whether this page is available. Try again." onRetry={() => void visibility.refetch()} />
      ) : tiles.length > 0 && visibleTiles.length === 0 && <p className="text-sm text-muted-foreground">{HubCopy.noVisibleTiles}</p>}
      {data.isError && <LoadError title={denied ? "You don't have access to this." : "Couldn't load this hub's data"} onRetry={() => void data.refetch()} />}
      {!denied &&
      <HubGrid
        tiles={visibleTiles}
        editing
        scopeKey={JSON.stringify([familyId, member.id, hub.id, window, data.data?.window])}
        itemProps={(tile) => ({
          draggable: available,
          onDragStart: (e) => {
            if (!available) return;
            setDragId(tile.id);
            e.dataTransfer?.setData("text/plain", tile.id); // Firefox won't start a drag without data
          },
          onDragOver: (e) => e.preventDefault(),
          onDrop: (e) => {
            e.preventDefault();
            if (available && dragId) setDraft((d) => moveTileTo(d, dragId, tile.id));
            setDragId(null);
          },
          onDragEnd: () => setDragId(null),
          className: dragId === tile.id ? "opacity-50" : undefined,
        })}
        renderTile={(tile, _index, report) => (
          <HubTileView
            tile={tile}
            result={results.get(tile.id)}
            loading={data.isLoading}
            failed={data.isError}
            memberId={member.id}
            recordId={hub.record_id ?? null}
            subject={member}
            timeZone={data.data?.tz}
            generatedAt={data.data?.generated_at}
            inApp={available ? inApp : undefined}
            onPresentation={report}
            actions={toolbar(tile, tiles.findIndex((t) => t.id === tile.id))}
          />
        )}
      />
      }

      {footer}

      <AddTileDialog
        open={adding || editing != null}
        onOpenChange={(o) => {
          if (!o) {
            setAdding(false);
            setEditing(null);
          }
        }}
        familyId={familyId}
        memberId={member.id}
        window={window}
        existingIds={draft.map((d) => d.id)}
        initial={editing}
        allowAnalysis={canBuild}
        onSubmit={(d) => {
          if (!available) return;
          setDraft((all) => (all.some((t) => t.id === d.id) ? all.map((t) => (t.id === d.id ? d : t)) : [...all, d]));
          setAdding(false);
          setEditing(null);
        }}
        renderPreview={preview}
      />

      <Dialog open={templatesOpen} onOpenChange={setTemplatesOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{HubCopy.startFromTemplate}</DialogTitle>
            <DialogDescription>{HubCopy.templateBody}</DialogDescription>
          </DialogHeader>
          <div className="mt-2 grid gap-2">
            {templates.isPending && <p role="status">{HubCopy.loadingTemplates}</p>}
            {templates.isError && <LoadError variant="inline" title={HubCopy.templatesReadError} onRetry={available ? () => void templates.refetch() : undefined} />}
            {templates.isSuccess && templates.data.length === 0 && <p>{HubCopy.noTemplates}</p>}
            {(templates.isSuccess ? templates.data : []).map((t) => (
              <Button
                key={t.key}
                type="button"
                variant="outline"
                className="justify-start"
                disabled={!available}
                onClick={() => {
                  if (!available) return;
                  setDraft(t.tiles.map(tileToDraft));
                  if (!title.trim()) setTitle(t.title); // the template's seed title
                  setTemplatesOpen(false);
                }}
              >
                {t.label}
              </Button>
            ))}
          </div>
        </DialogContent>
      </Dialog>

      <HubConflictDialog
        open={conflict}
        busy={saving || !available}
        onDismiss={() => {
          setConflict(false);
          setConflictHub(null);
        }}
        onLoadTheirs={() => void reloadThen((fresh) => onLoadTheirs(fresh))}
        onKeepMine={() => void reloadThen((fresh) => save(fresh.version))}
      />
    </div>
  );
}
