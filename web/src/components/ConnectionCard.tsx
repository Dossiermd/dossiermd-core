import { useFormatPreferences } from "@/lib/formatPreferences";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Check, Unlink } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { ConnectionLinks, ConnectionLinksSummary } from "@/components/ConnectionLinks";
import { connectionScopeText } from "@/components/ConnectionScopeNotice";
import { DisconnectDialog } from "@/components/DisconnectDialog";
import { GeneratedAvatar } from "@/components/GeneratedAvatar";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dot } from "@/components/ui/section";
import { api, ApiError } from "@/lib/api";
import { withSharingAuth } from "@/lib/useRecentAuth";
import { useUnitRole } from "@/lib/roles";
import type { Connection, Member } from "@/lib/types";
import { cn, formatDate } from "@/lib/utils";

const TONE_TEXT = {
  sage: "text-sage",
  ochre: "text-ochre",
  muted: "text-muted-foreground",
} as const;

/** Status dot tone + relationship/state descriptor (with the requested date for
 *  pending requests) — the design's "Sibling · Accepted" / "Wants to connect · <date>" line. */
function statusMeta(c: Connection): { tone: keyof typeof TONE_TEXT; label: string } {
  if (c.status === "accepted") {
    return {
      tone: "sage",
      label: c.relationship_label ? `${c.relationship_label} · Accepted` : "Accepted",
    };
  }
  if (c.status === "pending") {
    const when = formatDate(c.created_at);
    return {
      tone: "ochre",
      label: c.direction === "incoming" ? `Wants to connect · ${when}` : `You requested · ${when}`,
    };
  }
  return { tone: "muted", label: c.status === "rejected" ? "Declined" : "Disconnected" };
}

/**
 * One connection row: family avatar, status + relationship descriptor,
 * accept/decline for an incoming pending request, and the per-connection
 * member-linking panel once accepted. Shared by the Connections list and the
 * focused link-review page so both render and behave identically. Accept/decline
 * optimistically flips the shared `["connections", familyId]` cache; the other
 * party updates live via SSE.
 */
export function ConnectionCard({
  connection: c,
  familyId,
  members,
  manageLinks = false,
}: {
  connection: Connection;
  familyId: string;
  /** Undefined until your people have loaded (see ConnectionLinks). */
  members: Member[] | undefined;
  /** Render the full propose/confirm management panel (the focused review page). When
   *  false (the Connections list), the card shows the compact read-only links summary
   *  with a "Manage →" link to the review page instead. */
  manageLinks?: boolean;
}) {
  useFormatPreferences();
  const qc = useQueryClient();
  // Connection decisions are family-level actions (admin/owner only, server-enforced).
  const { canManage } = useUnitRole();
  const [disconnecting, setDisconnecting] = useState(false);
  // Accepting lets the other family's owners/admins see this family's list of people, so it
  // is never one click: the scope is disclosed first and only "Accept & connect" sends it.
  // Declining exposes nothing, so it stays inline.
  const [confirmingAccept, setConfirmingAccept] = useState(false);
  // Cancel an outgoing request (nothing to preserve on a pending link).
  const cancelRequest = useMutation({
    mutationFn: () => api.revokeConnection(familyId, c.id, "pending"),
    onSuccess: () => toast.success("Request cancelled"),
    onError: (err) => toast.error(err instanceof ApiError ? err.message : "Could not cancel."),
    // Also after a refusal: the other family may have answered first.
    onSettled: () => qc.invalidateQueries({ queryKey: ["connections", familyId] }),
  });
  const respond = useMutation({
    mutationFn: ({ accept }: { accept: boolean }) =>
      accept ? withSharingAuth(familyId, (stepUp) => api.acceptConnection(c.id, { stepUp })) : api.rejectConnection(c.id),
    onMutate: async ({ accept }) => {
      await qc.cancelQueries({ queryKey: ["connections", familyId] });
      const prev = qc.getQueryData<Connection[]>(["connections", familyId]);
      qc.setQueryData<Connection[]>(["connections", familyId], (old) =>
        old?.map((x) => (x.id === c.id ? { ...x, status: accept ? "accepted" : "rejected" } : x)),
      );
      return { prev };
    },
    onError: (err, _vars, ctx) => {
      if (ctx?.prev) qc.setQueryData(["connections", familyId], ctx.prev);
      toast.error(err instanceof ApiError ? err.message : "Could not update.");
    },
    onSuccess: () => toast.success("Updated"),
    onSettled: () => qc.invalidateQueries({ queryKey: ["connections", familyId] }),
  });

  const meta = statusMeta(c);

  return (
    <Card>
      <CardContent className="flex flex-wrap items-center justify-between gap-3 p-4">
        <div className="flex min-w-0 items-center gap-3">
          <GeneratedAvatar name={c.other_family_name} className="size-10" decorative />
          <div className="min-w-0">
            <p className="truncate text-sm font-semibold">{c.other_family_name}</p>
            <div className="mt-0.5 inline-flex items-center gap-1.5">
              <Dot tone={meta.tone} />
              <span className={cn("text-[12px] font-semibold", TONE_TEXT[meta.tone])}>
                {meta.label}
              </span>
            </div>
          </div>
        </div>
        <div className="flex shrink-0 items-center gap-2">
          {canManage && c.direction === "incoming" && c.status === "pending" && (
            <>
              <Button
                size="sm"
                disabled={respond.isPending}
                onClick={() => setConfirmingAccept(true)}
              >
                <Check /> Accept
              </Button>
              <Button
                size="sm"
                variant="outline"
                disabled={respond.isPending}
                onClick={() => respond.mutate({ accept: false })}
              >
                Decline
              </Button>
            </>
          )}
          {canManage && c.direction === "outgoing" && c.status === "pending" && (
            <Button
              size="sm"
              variant="ghost"
              disabled={cancelRequest.isPending}
              onClick={() => cancelRequest.mutate()}
            >
              Cancel
            </Button>
          )}
          {canManage && c.status === "accepted" && (
            <Button
              size="sm"
              variant="ghost"
              aria-label={`Disconnect from ${c.other_family_name}`}
              onClick={() => setDisconnecting(true)}
            >
              <Unlink /> Disconnect
            </Button>
          )}
        </div>
      </CardContent>
      <ConfirmDialog
        open={confirmingAccept}
        onOpenChange={setConfirmingAccept}
        title={`Connect with ${c.other_family_name}?`}
        description={connectionScopeText("connect", c.other_family_name)}
        confirmLabel="Accept & connect"
        loading={respond.isPending}
        onConfirm={() =>
          respond.mutate({ accept: true }, { onSettled: () => setConfirmingAccept(false) })
        }
      />
      {/* Not tied to the live status: if the other family disconnects first, it says so. */}
      {disconnecting && (
        <DisconnectDialog
          connection={c}
          familyId={familyId}
          onClose={() => setDisconnecting(false)}
        />
      )}
      {c.status === "accepted" && (
        <div className="border-t px-4 py-3">
          {manageLinks ? (
            <ConnectionLinks connection={c} familyId={familyId} members={members} defaultOpen />
          ) : (
            <ConnectionLinksSummary connection={c} familyId={familyId} />
          )}
        </div>
      )}
    </Card>
  );
}
