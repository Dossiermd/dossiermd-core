import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { toast } from "sonner";
import { Disclosure } from "@/components/ui/disclosure";
import { Select } from "@/components/ui/input";
import { SectionCard } from "@/components/ui/section";
import { Switch } from "@/components/ui/switch";
import { api, ApiError } from "@/lib/api";
import { useUnitRole } from "@/lib/roles";
import { withSharingAuth } from "@/lib/useRecentAuth";
import type { UnitUsage } from "@/lib/types";
import { useUnit } from "@/providers/UnitProvider";

function Row({
  title,
  description,
  children,
}: {
  title: string;
  description: string;
  children: ReactNode;
}) {
  return (
    <div className="flex items-center justify-between gap-4 py-3">
      <div>
        <p className="text-sm font-medium">{title}</p>
        <p className="text-sm text-muted-foreground">{description}</p>
      </div>
      {children}
    </div>
  );
}

/** Privacy defaults + automatic hereditary-condition sharing for this unit. Lives on
 *  the Sharing tab (was Settings). */
export function AutoSharingCard() {
  const { activeUnit } = useUnit();
  // Unit-level policy — the server allows owner/admin only, so the controls follow.
  const { canManage } = useUnitRole();
  const qc = useQueryClient();
  const usageKey = ["usage", activeUnit?.id];
  const policy = useQuery({
    queryKey: ["policy", activeUnit?.id],
    queryFn: () => api.getPolicy(activeUnit!.id),
    enabled: !!activeUnit,
  });
  const usage = useQuery({
    queryKey: usageKey,
    queryFn: () => api.unitUsage(activeUnit!.id),
    enabled: !!activeUnit,
  });
  const update = useMutation({
    mutationFn: (patch: {
      enabled?: boolean;
      max_degree?: number;
      only_hereditary?: boolean;
      receive_history_alerts?: boolean;
    }) => withSharingAuth(activeUnit!.id, (stepUp) => api.updatePolicy(activeUnit!.id, patch, { stepUp })),
    onSuccess: (data) => {
      qc.setQueryData(["policy", activeUnit?.id], data);
      toast.success("Sharing preferences updated");
    },
    onError: (err) =>
      toast.error(err instanceof ApiError ? err.message : "Could not update (owner/admin only)."),
  });
  const setDefaultPrivate = useMutation({
    mutationFn: (default_private: boolean) =>
      api.updateUnit(activeUnit!.id, { default_private }),
    onMutate: async (default_private) => {
      await qc.cancelQueries({ queryKey: usageKey });
      const prev = qc.getQueryData<UnitUsage>(usageKey);
      qc.setQueryData<UnitUsage>(usageKey, (old) => (old ? { ...old, default_private } : old));
      return { prev };
    },
    onError: (_e, _v, ctx) => {
      if (ctx?.prev) qc.setQueryData(usageKey, ctx.prev);
      toast.error("Could not update.");
    },
    onSettled: () => qc.invalidateQueries({ queryKey: usageKey }),
  });

  const p = policy.data;
  return (
    <SectionCard label="Automatic family sharing">
      <p className="-mt-1 mb-2 text-[12px] font-medium leading-relaxed text-muted-foreground">
        Set how new entries default for privacy, and whether hereditary conditions are shared with
        connected relatives so they and their doctors are informed.
      </p>
      <div className="divide-y">
        <Row
          title="Private by default"
          description="New records & documents start as “Keep private” — never processed by tools or auto-shared."
        >
          <Switch
            aria-label="Private by default"
            checked={!!usage.data?.default_private}
            disabled={!usage.data || setDefaultPrivate.isPending || !canManage}
            onCheckedChange={(v) => setDefaultPrivate.mutate(v)}
          />
        </Row>
        <Row
          title="Auto-share hereditary conditions"
          description="Only with relatives in connected, linked families."
        >
          <Switch
            aria-label="Auto-share hereditary conditions"
            checked={!!p?.enabled}
            disabled={!p || update.isPending || !canManage}
            onCheckedChange={(v) => update.mutate({ enabled: v })}
          />
        </Row>
        <Row
          title="Family-history alerts"
          description="Get a gentle nudge to consult your doctor when a first-degree relative records a hereditary condition."
        >
          <Switch
            aria-label="Family-history alerts"
            checked={p?.receive_history_alerts ?? true}
            disabled={!p || update.isPending || !canManage}
            onCheckedChange={(v) => update.mutate({ receive_history_alerts: v })}
          />
        </Row>
      </div>
      <div className="mt-3">
        <Disclosure label="Advanced sharing settings">
          <div className="divide-y">
            <Row title="Share up to" description="How distant a relative can be.">
              <Select
                aria-label="Share up to"
                className="w-44"
                value={String(p?.max_degree ?? 1)}
                disabled={!p || !canManage}
                onChange={(e) => update.mutate({ max_degree: Number(e.target.value) })}
              >
                <option value="1">1st-degree relatives</option>
                <option value="2">Up to 2nd-degree</option>
                <option value="3">Up to 3rd-degree</option>
              </Select>
            </Row>
            <Row title="Hereditary only" description="Never auto-share non-hereditary records.">
              <Switch
                aria-label="Hereditary only"
                checked={p?.only_hereditary ?? true}
                disabled={!p || !canManage}
                onCheckedChange={(v) => update.mutate({ only_hereditary: v })}
              />
            </Row>
          </div>
        </Disclosure>
      </div>
    </SectionCard>
  );
}
