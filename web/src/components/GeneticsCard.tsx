import { useEffect, useRef } from "react";
import { Dna } from "lucide-react";
import { Link } from "react-router-dom";
import { SectionCard } from "@/components/ui/section";
import { api, ApiError } from "@/lib/api";
import { historyWindow } from "@/lib/historyPage";
import { useFeatureFlagState } from "@/lib/featureFlags";
import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { LoadError } from "@/components/ui/feedback";
import { classificationTone } from "@/lib/genetics";
import type { Member } from "@/lib/types";

/**
 * Compact genetics summary on the person page — variants with their classification chips,
 * deep-linking to the full Genetics page. Read-only; the editor lives on the page.
 * TWIN: Android PersonScreen genetics section.
 */
export function GeneticsCard({ familyId, member }: { familyId: string; member: Member }) {
  const flags = useFeatureFlagState();
  const refreshedError = useRef<Error | null>(null);
  const variants = useFeatureQuery(["genetics"], {
    queryKey: ["genetics", familyId, member.id],
    // The same cache entry as the Genetics page (a collected history); the card lists the first five.
    queryFn: ({ signal }) => historyWindow((page) => api.listGeneticVariants(familyId, { member_id: member.id }, page), signal),
    enabled: !!familyId,
  });

  useEffect(() => {
    if (variants.error instanceof ApiError && variants.error.status === 404 && refreshedError.current !== variants.error) {
      refreshedError.current = variants.error;
      void flags.retry();
    }
  }, [variants.error, flags]);

  if (!flags.flag("genetics")) return null;
  if (variants.isError) return <LoadError variant="inline" title="Couldn't load genetics information"
    onRetry={() => void variants.refetch().catch(() => {})} />;

  const all = variants.data?.items ?? [];
  if (all.length === 0) return null;

  return (
    <SectionCard
      label="Genetics"
      action={
        <Link to={`/genetics/${member.id}`} className="text-xs text-muted-foreground hover:underline">
          View all
        </Link>
      }
    >
      <ul className="divide-y divide-border">
        {all.slice(0, 5).map((v) => (
          <li key={v.id} className="flex items-center gap-2 py-2 text-sm">
            <Dna className="size-3.5 shrink-0 text-muted-foreground" aria-hidden />
            <span className="font-mono font-semibold text-ink-1">{v.gene}</span>
            {v.classification && (
              <span
                className={`rounded-full px-2 py-0.5 text-[11px] font-semibold ${classificationTone(v.classification)}`}
              >
                {v.classification}
              </span>
            )}
            {v.condition && (
              <span className="truncate text-xs text-muted-foreground">{v.condition}</span>
            )}
          </li>
        ))}
      </ul>
    </SectionCard>
  );
}
