import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import { FavoriteHubButton } from "@/components/FavoriteHubButton";
import { WriteGate } from "@/components/WriteGate";
import { Button } from "@/components/ui/button";
import { LoadError, Spinner } from "@/components/ui/feedback";
import { DividedList, ListRow } from "@/components/ui/section";
import { api } from "@/lib/api";
import { hubPath } from "@/lib/hubEditor";
import { HubCopy, hubEmptyListMessage } from "@/lib/hubs";
import type { HubSummary } from "@/lib/hubTypes";
import { useHubCapability, useInvalidateHubs, useMemberHubs } from "@/lib/useHubs";

function HubCard({ hub }: { hub: HubSummary }) {
  return (
    <Link
      to={hubPath(hub.id)}
      className="flex items-start justify-between gap-2 rounded-xl border bg-card p-4 transition-colors hover:bg-accent/60"
    >
      <span className="min-w-0">
        <span className="block truncate font-semibold">{hub.title}</span>
        <span className="text-xs text-muted-foreground">
          {hub.tile_count} {hub.tile_count === 1 ? "tile" : "tiles"}
          {hub.customized ? " · customised" : ""}
        </span>
      </span>
      <FavoriteHubButton hubId={hub.id} className="size-7 shrink-0" />
    </Link>
  );
}

/** One person's hubs (rows + their condition templates), in saved order; hidden ones behind
 *  "Show hidden hubs". The ONE hub list — the Hubs page and the person page both render it. */
export function HubList({ familyId, memberId, memberName }: { familyId: string; memberId: string; memberName: string }) {
  const { canEdit, canBuild } = useHubCapability();
  const hubs = useMemberHubs(familyId, memberId);
  const invalidate = useInvalidateHubs();
  const [showHidden, setShowHidden] = useState(false);
  const unhide = useMutation({
    mutationFn: (id: string) => api.setHubHidden(familyId, id, false),
    onSuccess: () => invalidate(familyId),
    onError: () => toast.error("Couldn't show that hub again."),
  });
  if (hubs.isLoading) return <Spinner className="size-5" />;
  if (hubs.isError) {
    return <LoadError variant="inline" title="Couldn't load hubs" onRetry={() => void hubs.refetch()} />;
  }
  const all = [...(hubs.data ?? [])].sort((a, b) => a.position - b.position);
  const visible = all.filter((h) => !h.hidden);
  const hidden = all.filter((h) => h.hidden);
  return (
    <div className="space-y-3">
      {visible.length === 0 ? (
        <p className="rounded-lg border bg-muted/30 p-4 text-sm text-muted-foreground">
          {all.length > 0 ? HubCopy.allHidden.replace("{person}", memberName) : hubEmptyListMessage(memberName, canEdit, canBuild)}
        </p>
      ) : (
        <div className="grid gap-3 [grid-template-columns:repeat(auto-fit,minmax(min(100%,240px),1fr))]">
          {visible.map((h) => (
            <HubCard key={h.id} hub={h} />
          ))}
        </div>
      )}
      {hidden.length > 0 && (
        <div>
          <Button variant="ghost" size="sm" aria-expanded={showHidden} onClick={() => setShowHidden((v) => !v)}>
            {HubCopy.showHidden} ({hidden.length})
          </Button>
          {showHidden && (
            <DividedList>
              {hidden.map((h) => (
                <ListRow
                  key={h.id}
                  title={h.title}
                  trailing={
                    <WriteGate>
                      <Button size="sm" variant="outline" disabled={unhide.isPending} onClick={() => unhide.mutate(h.id)}>
                        {HubCopy.showThisHub}
                      </Button>
                    </WriteGate>
                  }
                />
              ))}
            </DividedList>
          )}
        </div>
      )}
    </div>
  );
}
