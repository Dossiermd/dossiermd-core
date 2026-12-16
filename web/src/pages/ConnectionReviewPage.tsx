import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, Network } from "lucide-react";
import { useNavigate, useParams } from "react-router-dom";
import { ConnectionCard } from "@/components/ConnectionCard";
import { ConnectionScopeNotice } from "@/components/ConnectionScopeNotice";
import { Button } from "@/components/ui/button";
import { EmptyState, LoadingScreen } from "@/components/ui/feedback";
import { api } from "@/lib/api";
import { useUnit } from "@/providers/UnitProvider";

/**
 * Focused review of a single connection — where the "Family link request"
 * notification deep-links. Shows just that connection (accept/reject if still
 * pending) with its member-linking panel expanded, so the person can confirm
 * the match in one place without scanning the full Connections list.
 */
export function ConnectionReviewPage() {
  const { connectionId } = useParams();
  const { activeUnit } = useUnit();
  const navigate = useNavigate();
  const familyId = activeUnit?.id;

  const connections = useQuery({
    queryKey: ["connections", familyId],
    queryFn: () => api.listConnections(familyId!),
    enabled: !!familyId,
  });
  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId!),
    enabled: !!familyId,
  });

  if (!activeUnit) return <LoadingScreen />;
  const connection = connections.data?.find((c) => c.id === connectionId);

  return (
    <div className="mx-auto max-w-[760px]">
      <button
        type="button"
        onClick={() => navigate("/connections")}
        className="mb-4 inline-flex items-center gap-1.5 text-[12.5px] font-semibold text-muted-foreground transition-colors hover:text-foreground"
      >
        <ArrowLeft className="size-4" /> Back to connections
      </button>

      {connections.isLoading || members.isLoading ? (
        <LoadingScreen />
      ) : connection && familyId ? (
        <div className="space-y-4">
          <ConnectionCard
            connection={connection}
            familyId={familyId}
            members={members.data ?? []}
            manageLinks
          />
          {/* What connecting exposes (the roster, to owners/admins). The link-stage scope is
              shown by ConnectionLinks, where links are proposed and confirmed. */}
          <ConnectionScopeNotice stage="connect" otherFamilyName={connection.other_family_name} />
        </div>
      ) : (
        <EmptyState
          icon={<Network />}
          title="Request not found"
          description="This connection may have been removed or already handled. View all your connections instead."
          action={
            <Button variant="outline" onClick={() => navigate("/connections")}>
              All connections
            </Button>
          }
        />
      )}
    </div>
  );
}
