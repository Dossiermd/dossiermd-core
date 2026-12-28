/**
 * React Query I/O for hubs (app-only — the pure renderers never import this). Query keys are
 * prefixed so realtime reaches them: `hubs` events → ["hubs", familyId, …]; every data source
 * in `HUB_DATA_SOURCES` → ["hub-data", familyId, …] and ["hub-series", familyId, …]
 * (lib/realtime.ts).
 */
import { CancelledError, skipToken, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback } from "react";
import { useFeatureFlagResolution, useFeatureFlags } from "@/lib/featureFlags";
import { hubCanBuild } from "@/lib/hubs";
import { useUnitRole } from "@/lib/roles";
import { api, ApiError } from "@/lib/api";
import { hubWindowKey } from "@/lib/hubEditor";
import type { HubDataRequest, HubTile, HubWindow } from "@/lib/hubTypes";
import { effectiveTimeZone } from "@/lib/utils";

export const hubKeys = {
  all: (familyId: string) => ["hubs", familyId] as const,
  list: (familyId: string, memberId: string) => ["hubs", familyId, "list", memberId] as const,
  hub: (familyId: string, hubId: string) => ["hubs", familyId, "hub", hubId] as const,
  templates: (familyId: string) => ["hubs", familyId, "templates"] as const,
  sharePreview: (familyId: string, hubId: string) => ["hubs", familyId, "share-preview", hubId] as const,
  series: (familyId: string, memberId: string) => ["hub-series", familyId, memberId] as const,
  data: (familyId: string, memberId: string, source: string, windowKey: string) =>
    ["hub-data", familyId, memberId, source, windowKey] as const,
};

/** A saved hub (resolved by id) or a draft tile list (the editor's live preview). */
export type HubDataSource = { hubId: string } | { tiles: HubTile[] };

export function hubDataSourceKey(source: HubDataSource, egress = false): string {
  const base = "hubId" in source ? `hub:${source.hubId}` : `draft:${JSON.stringify(source.tiles)}`;
  return egress ? `egress:${base}` : base;
}

export function useMemberHubs(familyId: string, memberId: string) {
  return useQuery({
    queryKey: hubKeys.list(familyId, memberId),
    queryFn: () => api.listMemberHubs(familyId, memberId),
    enabled: !!familyId && !!memberId,
  });
}

export function useHub(familyId: string, hubId: string) {
  return useQuery({
    queryKey: hubKeys.hub(familyId, hubId),
    queryFn: () => api.getHub(familyId, hubId),
    enabled: !!familyId && !!hubId,
    retry: false,
  });
}

/** The hub is private and this device has no private key (one that holds it has already sent it). */
function needsPrivateKey(error: unknown): boolean {
  return error instanceof ApiError && error.status === 428 &&
    (error.detail as { code?: unknown } | null | undefined)?.code === "vault_private_key_required";
}

/** Twin: Android/iOS HubShortcuts HUB_STAR_NEEDS_KEY. */
export const HUB_STAR_NEEDS_KEY =
  "This shortcut can't be changed here, because this device doesn't have the key for private entries.";

/** the server resolves legacy records and shadowed virtual IDs to the current hub UUID.
 * Resolve every saved alias before a whole-list write; a refused read must not lose pins.
 * A star that needs the private key stays saved as it is and holds back (`needsKey`) only a hub of
 * its own condition, which may be the one it stands for, or a hub that can't be read either.
 * Twin: Android/iOS HubShortcuts resolveHubFavorites. Family-scoped query keys discard redirects
 * when the active unit changes, and realtime invalidation refreshes them after Revert. */
export function useHubFavoriteAliases(familyId: string, favs: readonly string[], hubId: string) {
  const distinct = [...new Set([...favs, hubId])];
  const reads = useQueries({
    queries: distinct.map((id) => ({
      queryKey: hubKeys.hub(familyId, id),
      queryFn: () => api.getHub(familyId, id),
      enabled: !!familyId,
      retry: false,
      staleTime: 5 * 60_000,
    })),
  });
  const aliases = new Map<string, string>();
  reads.forEach((read, i) => { if (read.data) aliases.set(distinct[i], read.data.id); });
  const hub = reads[distinct.indexOf(hubId)].data;
  const maySame = (id: string) => !hub || (!!hub.record_id && (id === hub.record_id || id.startsWith(`r:${hub.record_id}:`)));
  return {
    aliases,
    loading: !familyId || reads.some((read) => read.isPending),
    failed: reads.some((read) => read.isError && !needsPrivateKey(read.error) &&
      !(read.error instanceof ApiError && read.error.status === 404)),
    needsKey: reads.some((read, i) => read.isError && needsPrivateKey(read.error) && maySame(distinct[i])),
    retry: () => reads.forEach((read) => { if (read.isError) void read.refetch(); }),
  };
}

export function useHubTemplates(familyId: string, enabled = true) {
  return useQuery({
    queryKey: hubKeys.templates(familyId),
    queryFn: () => api.listHubTemplates(familyId),
    enabled: enabled && !!familyId,
    staleTime: 60 * 60_000,
  });
}

export function useHubSeries(familyId: string, memberId: string, enabled = true) {
  return useQuery({
    queryKey: hubKeys.series(familyId, memberId),
    queryFn: () => api.listHubSeries(familyId, memberId),
    enabled: enabled && !!familyId && !!memberId,
  });
}

/** Resolve a hub (or a draft) over one window. Keeps the previous answer on screen while a
 *  new window loads, so switching 30D → 90D doesn't flash every tile empty. `egress` asks for
 *  exactly what a share link would carry (A6 — the print route). */
export function useHubData(
  familyId: string,
  memberId: string,
  source: HubDataSource | null,
  window: HubWindow,
  egress = false,
) {
  const qc = useQueryClient();
  const sourceKey = source ? hubDataSourceKey(source, egress) : "none";
  const queryKey = hubKeys.data(familyId, memberId, sourceKey, hubWindowKey(window));
  const scopeKey = ["hub-data", familyId, memberId] as const;
  const accessKey = ["hub-data-access", familyId, memberId] as const;
  // Denial belongs to this person's scope, across windows, drafts and live/egress reads.
  // Keep it through unmounts/retries; only an authorized network response clears it.
  const access = useQuery<ApiError | null>({
    queryKey: accessKey, queryFn: skipToken, initialData: null, gcTime: Infinity,
  });
  const read = useQuery({
    queryKey,
    queryFn: async ({ signal }) => {
      const tz = effectiveTimeZone() ?? null;
      const body: HubDataRequest =
        source && "hubId" in source
          ? { hub_id: source.hubId, window, tz, egress }
          : { tiles: source ? source.tiles : [], window, tz, egress };
      try {
        const data = await api.getHubData(familyId, memberId, body);
        // A sibling denial cancels older reads, even when the transport ignores cancellation.
        if (signal.aborted) throw new CancelledError();
        qc.setQueryData(accessKey, null);
        return data;
      } catch (error) {
        if (signal.aborted) throw error;
        if (error instanceof ApiError && (error.status === 401 || error.status === 403)) {
          qc.setQueryData(accessKey, error);
          // Clear every window AND retry-cancellation snapshot. setQueryData(undefined) is a
          // no-op. Clearing the Query also empties observers' last-success placeholder source.
          for (const query of qc.getQueryCache().findAll({ queryKey: scopeKey })) {
            query.setData(undefined, { manual: true, updatedAt: 0 });
          }
          void qc.cancelQueries({
            queryKey: scopeKey,
            predicate: (query) => query.queryKey[3] !== sourceKey || query.queryKey[4] !== queryKey[4],
          }, { revert: false });
        }
        throw qc.getQueryData<ApiError | null>(accessKey) ?? error;
      }
    },
    enabled: !!familyId && !!memberId && !!source,
    placeholderData: (previous, query) => {
      if (qc.getQueryData(accessKey)) return undefined;
      const key = query?.queryKey;
      return key?.[1] === familyId && key[2] === memberId && key[3] === sourceKey ? previous : undefined;
    },
  });
  // TWIN: Android/iOS OfflineFallbackApi.hubData quarantines vaulted windows, and
  // HubScreen.dataDenial keeps refusal visible during retry. All observers fail closed.
  return access.data ? {
    ...read, data: undefined, error: access.data, status: "error" as const,
    isError: true as const, isSuccess: false as const, isPending: false as const,
    isLoading: false as const, isLoadingError: true as const, isRefetchError: false as const,
    isPlaceholderData: false, denied: true,
  } : { ...read, denied: false };
}

export function useHubSharePreview(familyId: string, hubId: string, enabled: boolean) {
  return useQuery({
    queryKey: hubKeys.sharePreview(familyId, hubId),
    queryFn: () => api.getHubSharePreview(familyId, hubId),
    enabled: enabled && !!familyId && !!hubId,
    retry: false,
  });
}

/** After a local hub write: refresh every hub list/layout and the data resolved from them. */
export function useInvalidateHubs(): (familyId: string) => void {
  const qc = useQueryClient();
  return useCallback(
    (familyId: string) => {
      void qc.invalidateQueries({ queryKey: hubKeys.all(familyId) });
      void qc.invalidateQueries({ queryKey: ["hub-data", familyId] });
    },
    [qc],
  );
}

/** One capability for hub promises and controls; flag errors fail closed even with cached data. */
export function useHubCapability() {
  const { canEdit } = useUnitRole();
  const flag = useFeatureFlags();
  const { readiness } = useFeatureFlagResolution();
  return { canEdit, canBuild: hubCanBuild(canEdit, flag("hub_builder"), readiness), readiness };
}
