import { AutoSharingCard } from "@/components/AutoSharingCard";
import { FamilyAccessInventory } from "@/components/FamilyAccessInventory";
import { PageHeader } from "@/components/PageHeader";
import { ReportShareDialog } from "@/components/ReportShareDialog";
import { SharingAccessCard } from "@/components/SharingAccessCard";
import { WriteGate } from "@/components/WriteGate";
import { ACCESS_KINDS } from "@/lib/doctorSharing";
import { useFeatureFlags } from "@/lib/featureFlags";
import { useUnit } from "@/providers/UnitProvider";

/** Dedicated Sharing & access tab — the one access inventory: the primary "Share with
 *  a doctor" flow (starting with an explicit person choice), every active external grant and
 *  schedule, the logins and invitations of this family, then the privacy defaults and automatic
 *  hereditary-condition sharing. The four kinds of access introduce the page. */
export function SharingPage() {
  const { activeUnit } = useUnit();
  const flag = useFeatureFlags();
  return (
    <div className="mx-auto max-w-[900px]">
      <PageHeader
        title="Sharing & access"
        actions={
          activeUnit && flag("reports") ? (
            <WriteGate>
              <ReportShareDialog familyId={activeUnit.id} />
            </WriteGate>
          ) : undefined
        }
      />
      <dl aria-label="Kinds of access" className="mb-5 grid gap-3 sm:grid-cols-2">
        {ACCESS_KINDS.map((kind) => (
          <div key={kind.key} className="min-w-0 rounded-lg border bg-card p-3">
            <dt className="text-sm font-medium">{kind.label}</dt>
            <dd className="mt-0.5 text-xs text-muted-foreground">{kind.copy}</dd>
          </div>
        ))}
      </dl>
      <div className="space-y-4">
        <SharingAccessCard />
        {activeUnit && <FamilyAccessInventory familyId={activeUnit.id} />}
        <AutoSharingCard />
      </div>
    </div>
  );
}
