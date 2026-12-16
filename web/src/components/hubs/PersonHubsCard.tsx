import { Plus } from "lucide-react";
import { HubList } from "@/components/hubs/HubList";
import { NewHubDialog } from "@/components/hubs/NewHubDialog";
import { WriteGate } from "@/components/WriteGate";
import { Button } from "@/components/ui/button";
import { SectionCard } from "@/components/ui/section";
import { useHubCapability } from "@/lib/useHubs";
import { useFeatureFlags } from "@/lib/featureFlags";
import { useOffline } from "@/lib/offlineState";
import { HubCopy } from "@/lib/hubs";
import type { Member } from "@/lib/types";

/** The person page's Hubs section: their hubs + "New hub". */
export function PersonHubsCard({ familyId, member }: { familyId: string; member: Member }) {
  const { canEdit } = useHubCapability();
  const flag = useFeatureFlags();
  const offline = useOffline();
  return (
    <SectionCard
      label="Hubs"
      action={
        canEdit && flag("hub_builder") ? (
          <WriteGate>
            <NewHubDialog
              familyId={familyId}
              memberId={member.id}
              mode="blank"
              trigger={
                <Button variant="outline" size="sm" disabled={offline} title={offline ? HubCopy.offline : undefined}>
                  <Plus /> {HubCopy.newHub}
                </Button>
              }
            />
          </WriteGate>
        ) : undefined
      }
    >
      <HubList familyId={familyId} memberId={member.id} memberName={member.display_name} />
    </SectionCard>
  );
}
