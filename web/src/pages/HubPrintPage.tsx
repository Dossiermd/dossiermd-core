import { useFormatPreferences } from "@/lib/formatPreferences";
import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { HubShareBlock, LeftOutNote } from "@/components/hubs/HubShareBlock";
import { LoadingScreen } from "@/components/ui/feedback";
import { api } from "@/lib/api";
import { tileHeading } from "@/lib/hubChart";
import { DEFAULT_HUB_WINDOW, hubPath, parseHubWindowKey } from "@/lib/hubEditor";
import { HubCopy } from "@/lib/hubs";
import type { HubShare } from "@/lib/hubTypes";
import { formatDateTime } from "@/lib/utils";
import { useHub, useHubData, useHubSharePreview } from "@/lib/useHubs";
import { useUnit } from "@/providers/UnitProvider";

/**
 * `/hubs/:hubId/print?window=…` — chrome-free, like `/reports/print`. What you
 * print is what you'd share: the tiles are the share-preview's planned configs, resolved with
 * `egress: true` (A6 — the share link's own planner), so the paper never carries a journal tile
 * or a private item. A hub linked to a private condition is refused, exactly as sharing is. The
 * owner is shown what was left out ON SCREEN only (`print:hidden`, A10).
 */
export function HubPrintPage() {
  useFormatPreferences();
  const { hubId = "" } = useParams<{ hubId: string }>();
  const [params] = useSearchParams();
  const { activeUnit } = useUnit();
  const familyId = activeUnit?.id ?? "";
  const hub = useHub(familyId, hubId);
  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId),
    enabled: !!familyId,
  });
  const hubWindow = parseHubWindowKey(params.get("window")) ?? hub.data?.default_window ?? DEFAULT_HUB_WINDOW;
  const preview = useHubSharePreview(familyId, hubId, !!hub.data);
  const blocked = preview.data?.blocked === true;
  const data = useHubData(
    familyId,
    hub.data?.member_id ?? "",
    hub.data && preview.isSuccess && !blocked ? { hubId } : null,
    hubWindow,
    true,
  );

  const member = members.data?.find((m) => m.id === hub.data?.member_id) ?? null;
  const assembled = !!member && hub.isSuccess && preview.isSuccess && !blocked && data.isSuccess;
  const printed = useRef(false);
  useEffect(() => {
    if (assembled && !printed.current) {
      const t = setTimeout(() => {
        printed.current = true;
        window.print();
      }, 400);
      return () => clearTimeout(t);
    }
  }, [assembled, data.data, member]);

  const back = (
    <Link to={hubPath(hubId)} className="text-sm text-muted-foreground underline">
      ← Back to the hub
    </Link>
  );
  if (!familyId || hub.isLoading || members.isLoading || preview.isLoading || (!blocked && data.isLoading)) return <LoadingScreen />;
  if (hub.isError || members.isError || preview.isError || !hub.data) {
    return (
      <main className="mx-auto max-w-3xl px-4 py-8 text-sm text-destructive">
        Couldn't assemble this hub for printing. {back}
      </main>
    );
  }
  if (blocked) {
    return (
      <main className="mx-auto max-w-3xl space-y-2 px-4 py-8 text-sm">
        <p role="alert">{HubCopy.blockedShare}</p>
        {back}
      </main>
    );
  }
  if (data.isError || !data.data || !member) {
    return (
      <main className="mx-auto max-w-3xl px-4 py-8 text-sm text-destructive">
        Couldn't assemble this hub for printing. {back}
      </main>
    );
  }
  const h = hub.data;
  const shared = { title: h.title, tiles: preview.data?.tiles ?? [], data: data.data, unavailable: false } as HubShare;
  const labelFor = (id: string) => {
    const tile = h.tiles.find((t) => t.id === id);
    return tile ? tileHeading(tile) : null;
  };
  return (
    <div className="min-h-screen bg-background">
      <main className="mx-auto max-w-4xl px-4 py-8 sm:px-6">
        <div className="mb-5 space-y-3 print:hidden">
          <div className="flex items-center gap-2.5">
            {back}
            <span className="ml-auto text-[11px] font-medium text-ink-3">Print view</span>
          </div>
          <LeftOutNote dropped={preview.data?.dropped ?? []} labelFor={labelFor} />
        </div>
        <header className="mb-4 border-b pb-3">
          <h1 className="font-serif text-2xl font-semibold">{member?.display_name ?? h.title}</h1>
          <p className="text-xs text-muted-foreground">Generated {formatDateTime(data.data.generated_at)} · DossierMD</p>
        </header>
        <HubShareBlock hub={shared} subject={member} recordId={h.record_id ?? null} />
      </main>
    </div>
  );
}
