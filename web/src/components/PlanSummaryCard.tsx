import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { eeWeb } from "#extension/web";
import { api } from "@/lib/api";
import type { UnitUsage } from "@/lib/types";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useUnit } from "@/providers/UnitProvider";
import { Badge } from "@/components/ui/badge";
import { LoadError } from "@/components/ui/feedback";
import { SectionCard } from "@/components/ui/section";
import { StorageQuotaBanner } from "@/components/StorageQuotaBanner";

// The Plan & limits card: plan name, usage and feature highlights. The hosted build adds its billing
// (status, offers, checkout, the portal) through the `#extension/web` usePlanBilling slot.
// Twins: Android ui/PlanSummaryCard.kt ↔ iOS UI/PlanSummaryCard.swift.
export function knownPlanSummary(u: UnitUsage | undefined) {
  const summary = u?.plan_summary;
  return summary && ["early_access", "self_hosted", "billing"].includes(summary.mode) ? summary : null;
}

function fmtBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  const u = ["KB", "MB", "GB", "TB"];
  let v = n / 1024;
  let i = 0;
  while (v >= 1024 && i < u.length - 1) {
    v /= 1024;
    i++;
  }
  return `${v.toFixed(v < 10 ? 1 : 0)} ${u[i]}`;
}

/** A serif stat number + muted caption — the design's "Plan & usage" tile. */
export function PlanStat({ value, label }: { value: React.ReactNode; label: string }) {
  return (
    <div>
      <p className="font-serif text-[22px] font-semibold leading-none tabular-nums">{value}</p>
      <p className="mt-1.5 text-[11px] font-medium text-muted-foreground">{label}</p>
    </div>
  );
}

export function PlanSummaryCard({ variant = "summary" }: { variant?: "summary" | "full" }) {
  useFormatPreferences();
  const { activeUnit } = useUnit();
  const usage = useQuery({
    queryKey: ["usage", activeUnit?.id],
    queryFn: () => api.unitUsage(activeUnit!.id),
    enabled: !!activeUnit, retry: false,
  });
  const billing = eeWeb.usePlanBilling();
  const u = usage.data;
  const summary = knownPlanSummary(u);

  return <SectionCard label={variant === "full" ? "Your plan" : "Plan & limits"}>
    {usage.isError && <LoadError title="Couldn't refresh plan and limits." description={u ? "Showing the last known usage." : "Your plan and usage are unavailable."} onRetry={() => void usage.refetch()} retrying={usage.isFetching} />}
    {!u && !usage.isError && <p role="status">Loading plan and limits…</p>}
    {u && <>
      <Badge variant="outline">{billing.badgeUnavailable ? "Plan details unavailable" : summary?.display_name ?? "Plan details unavailable"}</Badge>
      {billing.details}

      <div className="my-4 grid grid-cols-2 gap-x-3 gap-y-4 sm:grid-cols-3">
        <PlanStat value={u.members_used} label={`People · ${u.member_seats == null ? "unlimited" : `of ${u.member_seats}`}`} />
        <PlanStat value={u.users_used} label={`Users · ${u.user_seats == null ? "unlimited" : `of ${u.user_seats}`}`} />
        <PlanStat value={fmtBytes(u.storage_used_bytes)} label={`Storage · ${u.storage_quota_bytes == null ? "unlimited" : fmtBytes(u.storage_quota_bytes)}`} />
      </div>
      <StorageQuotaBanner className="mt-4" showUpgrade={billing.upgradeOffered} />
      {summary && (summary.included_features.length > 0 || summary.excluded_features.length > 0) && <div className="mt-4 space-y-2 text-sm">
        <h2 className="font-semibold">Feature highlights</h2>
        {summary.included_features.length > 0 && <>
          <h3 className="font-medium">Included</h3>
          <ul className="list-inside list-disc">{summary.included_features.map(feature => <li key={feature.key}>{feature.label}</li>)}</ul>
        </>}
        {summary.excluded_features.length > 0 && <>
          <h3 className="font-medium">Not included or unavailable</h3>
          <ul className="list-inside list-disc">{summary.excluded_features.map(feature => <li key={feature.key}>{feature.label}</li>)}</ul>
        </>}
      </div>}
    </>}
    <p className="mt-4 text-sm text-muted-foreground">Backup and export are available on every plan.</p>
    {variant === "summary" && <Link to="/plan" className="mt-3 inline-block text-sm font-medium text-primary underline">Plan &amp; limits</Link>}
  </SectionCard>;
}
