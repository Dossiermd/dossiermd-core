import { useQuery } from "@tanstack/react-query";
import { AlertTriangle } from "lucide-react";
import { Link } from "react-router-dom";
import { api } from "@/lib/api";
import { formatBytes } from "@/lib/documents";
import { cn } from "@/lib/utils";
import { useUnit } from "@/providers/UnitProvider";
import { eeWeb } from "#extension/web";

/**
 * Warns when a unit's uploaded storage is near its quota (>=85%), linking to Documents to free
 * space. Renders nothing when storage is unlimited (quota null) or comfortably under the cap.
 * One shared banner reused on the Documents page + the Settings plan area — never duplicated.
 */
export function StorageQuotaBanner({ className, showUpgrade = true }: { className?: string; showUpgrade?: boolean }) {
  const { activeUnit } = useUnit();
  const { StorageUpgradeLink } = eeWeb;
  const usage = useQuery({
    queryKey: ["usage", activeUnit?.id],
    queryFn: () => api.unitUsage(activeUnit!.id),
    enabled: !!activeUnit,
    staleTime: 5 * 60_000,
  });
  const u = usage.data;
  if (!u || u.storage_quota_bytes == null) return null; // unlimited (blank limit)
  const pct = u.storage_quota_bytes > 0 ? u.storage_used_bytes / u.storage_quota_bytes : 0;
  if (pct < 0.85) return null;
  const full = pct >= 1;
  return (
    <div
      role="status"
      className={cn(
        "flex items-start gap-3 rounded-xl border p-3 text-sm",
        full ? "border-destructive/40 bg-destructive/5" : "border-amber-500/40 bg-amber-500/10",
        className,
      )}
    >
      <AlertTriangle
        className={cn(
          "mt-0.5 size-5 shrink-0",
          full ? "text-destructive" : "text-amber-600 dark:text-amber-400",
        )}
        aria-hidden
      />
      <div className="min-w-0">
        <p className="font-semibold text-foreground">
          {full ? "Storage is full" : "Storage almost full"}
        </p>
        <p className="text-muted-foreground">
          {formatBytes(u.storage_used_bytes)} of {formatBytes(u.storage_quota_bytes)} used (
          {Math.round(pct * 100)}%).{" "}
          {full
            ? "New uploads will be rejected until you free space. "
            : "You're close to the limit. "}
          <Link to="/documents" className="font-medium text-primary hover:underline">
            Review documents
          </Link>{" "}
          to free space.
          {showUpgrade && StorageUpgradeLink && <StorageUpgradeLink usage={u} />}
        </p>
      </div>
    </div>
  );
}
