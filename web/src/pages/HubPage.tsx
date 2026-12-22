import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, LayoutDashboard, Pencil, Share2, Printer } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, Navigate, useNavigate, useLocation, useParams, useSearchParams } from "react-router-dom";
import { toast } from "sonner";
import { HubEditor } from "@/components/hubs/HubEditor";
import { HubLifecycleActions } from "@/components/hubs/HubLifecycleActions";
import { FavoriteHubButton } from "@/components/FavoriteHubButton";
import { ReportShareDialog } from "@/components/ReportShareDialog";
import { PageHeader } from "@/components/PageHeader";
import { TimeRangeChips } from "@/components/TimeRangeChips";
import { WriteGate } from "@/components/WriteGate";
import { HubGrid } from "@/components/hubs/HubGrid";
import { makeInApp, tileKindFlag } from "@/components/hubs/HubRichTile";
import { HubTileView } from "@/components/hubs/HubTileView";
import { Button } from "@/components/ui/button";
import { BlurredPreview, EmptyState, LoadError, LoadingScreen } from "@/components/ui/feedback";
import { api } from "@/lib/api";
import { useFeatureFlagResolution, useFeatureFlags } from "@/lib/featureFlags";
import { DEFAULT_HUB_WINDOW, hubPath, hubWindowKey, savedHubRedirect, hubWindowToSel, selToHubWindow } from "@/lib/hubEditor";
import { HubCopy } from "@/lib/hubs";
import type { Hub } from "@/lib/hubTypes";
import { useOffline } from "@/lib/offlineState";
import type { TimeRangeSel } from "@/lib/timeRange";
import { hubKeys, useHubCapability, useInvalidateHubs, useHub, useHubData, useMemberHubs } from "@/lib/useHubs";
import { useUnit } from "@/providers/UnitProvider";

/** `/condition/:recordId` (old links, reminder deep links, starred records) → the record's
 *  first hub. The query string rides along: `?do=checkin` opens the trigger panel's check-in. */
export function ConditionHubRedirect() {
  const { recordId = "" } = useParams<{ recordId: string }>();
  const { search } = useLocation();
  const { activeUnit } = useUnit();
  const familyId = activeUnit?.id ?? "";
  const records = useFeatureQuery([], {
    queryKey: ["records", familyId],
    queryFn: ({ signal }) => api.listRecords(familyId, undefined, signal),
    enabled: !!familyId,
  });
  const record = records.data?.find((r) => r.id === recordId);
  const hubs = useMemberHubs(familyId, record?.member_id ?? "");
  if (!activeUnit || records.isLoading || (record && hubs.isLoading)) return <LoadingScreen />;
  if (records.isError || hubs.isError) return (
    <LoadError title="Couldn't load this condition's hubs." onRetry={() => {
      if (records.isError) void records.refetch();
      if (hubs.isError) void hubs.refetch();
    }} />
  );
  const first = (hubs.data ?? [])
    .filter((h) => h.record_id === recordId)
    .sort((a, b) => Number(a.hidden) - Number(b.hidden) || a.position - b.position)[0];
  if (first) return <Navigate to={`${hubPath(first.id)}${search}`} replace />;
  return (
    <div>
      <PageHeader title="Condition hub" />
      <p className="py-8 text-center text-sm text-muted-foreground">
        {record ? "No hub is available for this condition yet." : "That record wasn't found."}
      </p>
    </div>
  );
}

/** An empty custom hub: `BlurredPreview` with the two T6 starts — every time,
 *  not once (PageSetup is onboarding-keyed and takes one action; the one-time hubs PageSetup
 *  lives on the Hubs index). A viewer sees only that the hub is empty. */
function EmptyHub({ canBuild, onStart }: { canBuild: boolean; onStart: (template: boolean) => void }) {
  if (!canBuild) {
    return <EmptyState icon={<LayoutDashboard />} title={HubCopy.emptyHubTitle} />;
  }
  return (
    <BlurredPreview
      icon={<LayoutDashboard />}
      title={HubCopy.emptyHubTitle}
      description={HubCopy.emptyBuildBody}
      sample="chart"
      action={
        <div className="flex flex-wrap justify-center gap-2">
          <Button onClick={() => onStart(false)}>{HubCopy.addFirstTile}</Button>
          <Button variant="outline" onClick={() => onStart(true)}>
            {HubCopy.startFromTemplate}
          </Button>
        </div>
      }
    />
  );
}

/**
 * One hub: the hub window (the shared `timeRange` presets), then its tiles on the
 * grid. Resolver-backed tiles come from ONE `POST …/hub-data`; rich panels render their live
 * components. Edit mode is `?edit=1`.
 */
export function HubPage() {
  const navigate = useNavigate();
  const qc = useQueryClient();
  const invalidateHubs = useInvalidateHubs();
  const { hubId = "" } = useParams<{ hubId: string }>();
  const [params, setParams] = useSearchParams();
  const { activeUnit } = useUnit();
  const familyId = activeUnit?.id ?? "";
  const flag = useFeatureFlags();
  const visibility = useFeatureFlagResolution();
  const { canBuild } = useHubCapability();
  const offline = useOffline();
  const hub = useHub(familyId, hubId);
  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId),
    enabled: !!familyId,
  });
  const records = useFeatureQuery([], {
    queryKey: ["records", familyId],
    queryFn: ({ signal }) => api.listRecords(familyId, undefined, signal),
    enabled: !!familyId && !!hub.data?.record_id,
  });
  const [sel, setSel] = useState<TimeRangeSel | null>(null);
  const h: Hub | undefined = hub.data;
  // Not `window`: the page calls the global `window.open` for Print.
  const hubWindow = sel ? selToHubWindow(sel) : (h?.default_window ?? DEFAULT_HUB_WINDOW);
  const editKey = `${familyId}/${hubId}`;
  const [openEditor, setOpenEditor] = useState<string | null>(null);
  const wantsEdit = params.get("edit") === "1";
  // TWIN: Android/iOS HubScreen — capability loss disables actions, retaining the open draft.
  useEffect(() => {
    if (!wantsEdit) setOpenEditor(null);
    else if (canBuild && !offline) setOpenEditor(editKey);
  }, [wantsEdit, canBuild, offline, editKey]);
  const editing = wantsEdit && (openEditor === editKey || (canBuild && !offline));
  const memberId = h?.member_id ?? "";
  const data = useHubData(familyId, memberId, h && !editing ? { hubId } : null, hubWindow);

  if (!activeUnit || hub.isLoading) return <LoadingScreen />;
  if (hub.isError || !h) {
    return (
      <div>
        <PageHeader title="Hub" />
        <LoadError
          title="Couldn't open this hub"
          description="It may have been deleted, or you may no longer have access to it."
          onRetry={() => void hub.refetch()}
        />
      </div>
    );
  }

  const member = members.data?.find((m) => m.id === memberId) ?? null;
  const record = records.data?.find((r) => r.id === h.record_id);
  const range = hubWindowToSel(hubWindow);
  const inApp = member ? makeInApp({ familyId, member, recordId: h.record_id ?? null, range }) : undefined;
  const tiles = h.tiles.filter((t) => {
    const f = tileKindFlag(t.kind);
    return !f || flag(f);
  });
  const results = new Map((data.data?.tiles ?? []).map((r) => [r.tile_id, r]));
  const denied = data.denied;
  const startEditing = (template: boolean) => setParams(template ? { edit: "1", template: "1" } : { edit: "1" });

  return (
    <div>
      <Link
        to={memberId ? `/people/${memberId}` : "/hubs"}
        className="mb-2 inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground"
      >
        <ArrowLeft className="size-4" /> {member?.display_name ?? "Back"}
      </Link>
      {h.inherited_private && <p role="status" className="mb-3 text-sm text-muted-foreground">{HubCopy.blockedShare}</p>}
      <PageHeader
        title={h.title}
        description={record ? `Linked to ${record.title}` : undefined}
        actions={
          <div className="flex flex-wrap items-center gap-1.5">
            <FavoriteHubButton hubId={h.id} />
            {flag("reports") && member && !editing && !h.inherited_private && (
              <WriteGate>
                <ReportShareDialog
                  familyId={familyId}
                  member={member}
                  hub={{ id: h.id, title: h.title, tiles: h.tiles, window: hubWindow, savedWindow: h.default_window }}
                  trigger={
                    <Button variant="outline">
                      <Share2 className="mr-2 size-4" /> {HubCopy.share}
                    </Button>
                  }
                />
              </WriteGate>
            )}

            {flag("reports") && !editing && !h.inherited_private && (
              <Button
                variant="outline"
                onClick={() => window.open(`${hubPath(h.id)}/print?window=${encodeURIComponent(hubWindowKey(hubWindow))}`, "_blank")}
              >
                <Printer className="mr-2 size-4" /> {HubCopy.print}
              </Button>
            )}

            {canBuild && !editing && (
              <WriteGate>
                <Button
                  variant="outline"
                  onClick={() => startEditing(false)}
                  disabled={offline}
                  title={offline ? HubCopy.offline : undefined}
                >
                  <Pencil className="mr-2 size-4" /> {HubCopy.customize}
                </Button>
              </WriteGate>
            )}
          </div>
        }
      />
      {offline && canBuild && <p className="mb-3 text-xs text-muted-foreground">{HubCopy.offline}</p>}
      {editing ? (
        member ? (
          <HubEditor
            familyId={familyId}
            member={member}
            key={editKey}
            hub={h}
            offline={offline}
            window={hubWindow}
            onWindowChange={(w) => setSel(hubWindowToSel(w))}
            inApp={inApp}
            openTemplates={params.get("template") === "1"}
            onSave={(update) => api.updateHub(familyId, hubId, update)}
            onReload={async () => {
              const fresh = await api.getHub(familyId, hubId);
              qc.setQueryData(hubKeys.hub(familyId, hubId), fresh);
              return fresh;
            }}
            onSaved={(saved) => {
              qc.setQueryData(hubKeys.hub(familyId, saved.id), saved);
              invalidateHubs(familyId);
              setParams({});
              toast.success("Hub saved");
              // a virtual hub's first save creates a row with a NEW UUID — swap the route in
              // place (favourites/bookmarks of the virtual id keep resolving server-side).
              const next = savedHubRedirect(hubId, saved.id);
              if (next) navigate(next, { replace: true });
            }}
            onLoadTheirs={(fresh) => {
              qc.setQueryData(hubKeys.hub(familyId, hubId), fresh);
              setParams({});
              toast("Showing the latest version of this hub.");
            }}
            onCancel={() => setParams({})}
            footer={canBuild && !offline ? <HubLifecycleActions familyId={familyId} hub={h} /> : null}
          />
        ) : (
          <LoadingScreen />
        )
      ) : (
        <>
          <div className="mb-4">
            <TimeRangeChips value={range} onChange={setSel} />
          </div>
          {visibility.readiness === "pending" ? <LoadingScreen /> : visibility.readiness === "error" ? (
            <LoadError title="Couldn't check whether this page is available. Try again." onRetry={() => void visibility.refetch()} />
          ) : <>
          {data.isError && (
            <LoadError
              title="Couldn't load this hub's data"
              description={denied ? "You don't have access to this." : "The layout is fine — the numbers didn't arrive. Try again in a moment."}
              onRetry={() => void data.refetch()}
            />
          )}
          {denied || (data.isError && !data.data) ? null : h.tiles.length === 0 ? (
            <EmptyHub canBuild={canBuild && !offline} onStart={startEditing} />
          ) : tiles.length === 0 ? (
            <p className="py-4 text-sm text-muted-foreground">{HubCopy.noVisibleTiles}</p>
          ) : (
            <HubGrid
              tiles={tiles}
              scopeKey={JSON.stringify([familyId, memberId, h.id, hubWindowKey(hubWindow), data.data?.window])}
              renderTile={(t, _i, report) => (
                <HubTileView tile={t} result={results.get(t.id)} loading={data.isLoading} failed={data.isError} memberId={memberId} recordId={h.record_id ?? null} subject={member} timeZone={data.data?.tz} generatedAt={data.data?.generated_at} inApp={inApp} onPresentation={report} />
              )}
            />
          )}
          </>}
        </>
      )}

    </div>
  );
}
