import { useFormatPreferences } from "@/lib/formatPreferences";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FileText, Network, Share2, ShieldCheck } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { DisconnectDialog } from "@/components/DisconnectDialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Disclosure } from "@/components/ui/disclosure";
import { LoadError, Spinner } from "@/components/ui/feedback";
import { IconTile, SectionCard, type Tone } from "@/components/ui/section";
import { api } from "@/lib/api";
import { refreshRealtimeResources } from "@/lib/realtime";
import { retainedReadMessage } from "@/lib/readState";
import { REPORT_REVIEW_COPY } from "@/lib/reportReview";
import { useUnitRole } from "@/lib/roles";
import { policyDeniedMessage } from "@/lib/targetPolicy";
import type { ShareOverviewItem } from "@/lib/types";
import { formatDate } from "@/lib/utils";
import { useUnit } from "@/providers/UnitProvider";

// Schedules use the canonical row locally, while the API's share-kind set stays stable.
type SharingAccessItem = Omit<ShareOverviewItem, "kind"> & {
  kind: ShareOverviewItem["kind"] | "report_schedule";
  /** A schedule's own state. An older server omits `active`: that is UNKNOWN, never active. */
  scheduleState?: "active" | "paused" | "unknown";
};

/** The empty state means no EXTERNAL grants only — logins are their own inventory group. */
const NO_EXTERNAL_GRANTS =
  "No links, connections, shared records or scheduled reports are active right now. Logins to this family are listed separately.";

const KIND_META: Record<
  SharingAccessItem["kind"],
  { icon: typeof FileText; label: string; tone: Tone }
> = {
  document_link: { icon: FileText, label: "Document link", tone: "teal" },
  report_link: { icon: ShieldCheck, label: "Report link", tone: "steel" },
  report_schedule: { icon: ShieldCheck, label: "Scheduled report", tone: "steel" },
  connection: { icon: Network, label: "Connection", tone: "plum" },
  record_share: { icon: Share2, label: "Shared record", tone: "sage" },
};

/** One place to see and revoke everything this unit has shared outside itself —
 *  public document/report links, scheduled reports, connected units, and shared records.
 *  Mirrors the per-resource revoke controls (ShareLinkDialog / ReportShareDialog /
 *  DisconnectDialog) but aggregated, so access is auditable and killable at a glance. */
export function SharingAccessCard() {
  const { activeUnit } = useUnit();
  const familyId = activeUnit?.id ?? "";
  // One card per family: a family switch remounts it, so a confirm opened for the previous
  // family's grant (`pending`) can never be confirmed against the new family.
  return <SharingAccessCardForFamily key={familyId} familyId={familyId} />;
}

function SharingAccessCardForFamily({ familyId }: { familyId: string }) {
  useFormatPreferences();
  // Revoke permissions mirror the server: a document/report link is revoked by its creator
  // or an owner/admin (the server's per-caller `can_revoke`), while connection revoke,
  // record-share revoke, and clearing share history are admin/owner (require_family_admin).
  // The overview itself stays readable for everyone.
  const { canEdit, canManage } = useUnitRole();
  const qc = useQueryClient();
  const [pending, setPending] = useState<SharingAccessItem | null>(null);
  const [confirmClearAll, setConfirmClearAll] = useState(false);
  const overview = useQuery({
    queryKey: ["shares-overview", familyId],
    queryFn: () => api.sharesOverview(familyId),
    enabled: !!familyId,
  });

  const revoke = useMutation({
    mutationFn: async (item: SharingAccessItem) => {
      switch (item.kind) {
        case "document_link":
          await api.revokeShareLink(familyId, item.id);
          return;
        case "report_link":
          await api.revokeReportLink(familyId, item.id);
          return;
        case "report_schedule":
          await api.updateReportSchedule(familyId, item.id, { active: false });
          return;
        case "record_share":
          await api.revokeRecordShare(familyId, item.id);
          return;
      }
    },
    onSuccess: async (_, item) => {
      toast.success(item.kind === "report_schedule" ? "Scheduled reports paused" : "Access revoked");
      setPending(null);
      // Every view built from shares (this overview AND the family-history timeline), not
      // just this list.
      await refreshRealtimeResources(qc, familyId, ["shares"]);
      if (item.kind === "report_schedule") {
        await qc.invalidateQueries({ queryKey: ["report-schedules", familyId] });
      }
    },
    onError: (_, item) => toast.error(item.kind === "report_schedule" ? "Could not pause scheduled reports." : "Could not revoke."),
  });

  const allItems: SharingAccessItem[] = [
    ...(overview.data?.items ?? []),
    ...(overview.data?.report_schedules ?? []).map((schedule): SharingAccessItem => ({
      ...schedule,
      kind: "report_schedule",
      // `status` only places the row in the main list; `scheduleState` is what it SAYS.
      status: "active",
      scheduleState: schedule.active === true ? "active" : schedule.active === false ? "paused" : "unknown",
      review_required: false,
      can_revoke: true, // a schedule keeps its own rule below
      subtitle: `Scheduled report · ${schedule.cadence.charAt(0).toUpperCase()}${schedule.cadence.slice(1)} · ` +
        `To ${schedule.recipient_email} · Set up by ${schedule.created_by_name || "Deleted account"}` +
        // A paused row (e.g. for section review) says why; an older server omits
        // `active`: its rows read "Status unknown", never active. Twin: Android/iOS
        // sharingAccessItems.
        // A policy pause stores the raw `policy_denied`; show the policy-denied copy instead.
        (schedule.active === false && schedule.last_status
          ? ` · ${policyDeniedMessage(schedule.last_status) ?? schedule.last_status}` : ""),
    })),
  ].sort((a, b) => new Date(b.created_at).getTime() - new Date(a.created_at).getTime());
  // Every schedule stays in the main list — active, paused (for review or policy) or unknown —
  // so a paused one is never mistaken for history and an unknown one never claims to be active.
  const items = allItems.filter((i) => i.status === "active");
  const past = allItems.filter((i) => i.status !== "active");
  const hasData = overview.data !== undefined;
  // The overview lists connection requests beside accepted connections; the Connections list
  // (same cache as the Connections page) says which is which and who asked, so a request is only
  // cancelled or declined. A cached status can predate the other family's answer, so the list is
  // re-read whenever this card shows it (staleTime 0) and the action waits for a read that
  // succeeded: a failed one keeps the old list, and offline there is no read at all.
  const connections = useQuery({
    queryKey: ["connections", familyId],
    queryFn: () => api.listConnections(familyId),
    enabled: !!familyId && canManage && items.some((i) => i.kind === "connection"),
    staleTime: 0,
  });
  const connectionsRead =
    connections.isSuccess && connections.isFetchedAfterMount && !connections.isFetching;
  const connectionRow = (id: string) => connections.data?.find((c) => c.id === id);

  const clearOne = useMutation({
    mutationFn: (id: string) => api.clearShareHistoryItem(familyId, id),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["shares-overview", familyId] }),
    onError: () => toast.error("Could not clear."),
  });
  const clearAll = useMutation({
    mutationFn: () => api.clearShareHistory(familyId),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["shares-overview", familyId] });
      toast.success("Past shares cleared");
    },
    onError: () => toast.error("Could not clear."),
  });

  return (
    <SectionCard label="Active grants">
      <div>
        {overview.isLoading ? (
          <Spinner />
        ) : !hasData ? (
          // A failed read never says "nothing shared".
          <LoadError variant="inline" title="Couldn't load what you're sharing" retrying={overview.isFetching} onRetry={() => void overview.refetch()} />
        ) : items.length === 0 && !overview.isError ? (
          <p className="py-6 text-center text-sm text-muted-foreground">{NO_EXTERNAL_GRANTS}</p>
        ) : (
          <>
          {overview.isError && (
            // Stale rows stay on screen, but the failed re-read is said out loud.
            <p role="status" className="mb-2 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
              {retainedReadMessage("what you're sharing")}
              <Button variant="ghost" size="sm" disabled={overview.isFetching} onClick={() => void overview.refetch()}>Try again</Button>
            </p>
          )}
          {connections.isEnabled && !connectionsRead && !connections.isFetching && (
            <p role="status" className="mb-2 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
              Couldn't check your connections, so you can't end one here yet.
              <Button variant="ghost" size="sm" onClick={() => void connections.refetch()}>Try again</Button>
            </p>
          )}
          <ul className="divide-y">
            {items.map((item) => {
              const meta = KIND_META[item.kind];
              const Icon = meta.icon;
              const expired = item.expires_at && new Date(item.expires_at) < new Date();
              const canRevoke =
                // A paused schedule has nothing left to pause; resuming needs a fresh review
                // on Reports, never a tap here.
                item.scheduleState === "paused"
                  ? false
                  : item.kind === "document_link" || item.kind === "report_link"
                    // An older server omits can_revoke: it still allowed any member.
                    ? canEdit && item.can_revoke !== false
                    : item.kind === "report_schedule"
                      ? canEdit
                      : canManage;
              const row = item.kind === "connection" ? connectionRow(item.id) : undefined;
              const declines = row?.status === "pending" && row.direction === "incoming";
              return (
                <li key={`${item.kind}:${item.id}`} className="flex flex-wrap items-center gap-3 py-3">
                  <IconTile tone={meta.tone}>
                    <Icon />
                  </IconTile>
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                      <span className="truncate font-medium">{item.title}</span>
                      <Badge variant="secondary">{meta.label}</Badge>
                      {item.password_protected && <Badge variant="outline">Password</Badge>}
                      {expired && <Badge variant="outline">Expired</Badge>}
                      {item.review_required && <Badge variant="outline">{REPORT_REVIEW_COPY.LEGACY_LINK_REVIEW}</Badge>}
                      {item.scheduleState === "paused" && <Badge variant="outline">Paused</Badge>}
                      {item.scheduleState === "unknown" && <Badge variant="outline">Status unknown</Badge>}
                    </div>
                    <div
                      className={`mt-0.5 text-sm text-muted-foreground ${
                        item.kind === "report_schedule" ? "break-words" : "truncate"
                      }`}
                    >
                      {item.subtitle}
                      {item.expires_at && ` · expires ${formatDate(item.expires_at)}`}
                      {item.access_count != null && ` · viewed ${item.access_count}×`}
                      {item.last_accessed_at &&
                        ` · last ${formatDate(item.last_accessed_at)}`}
                    </div>
                  </div>
                  {canRevoke && (
                    <Button
                      variant="outline"
                      size="sm"
                      disabled={
                        revoke.isPending || (item.kind === "connection" && !connectionsRead)
                      }
                      onClick={() => setPending(item)}
                    >
                      {item.kind === "report_schedule" ? "Pause" : declines ? "Decline" : "Revoke"}
                    </Button>
                  )}
                </li>
              );
            })}
          </ul>
          </>
        )}

        {past.length > 0 && (
          <div className="mt-4 border-t pt-3">
            <Disclosure label={`Past shares (${past.length})`}>
              {canManage && (
                <div className="mt-2 flex justify-end">
                  <Button
                    variant="ghost"
                    size="sm"
                    disabled={clearAll.isPending}
                    onClick={() => setConfirmClearAll(true)}
                  >
                    Clear all
                  </Button>
                </div>
              )}
              <ul className="divide-y">
                {past.map((item) => {
                  const meta = KIND_META[item.kind];
                  const Icon = meta.icon;
                  return (
                    <li key={`${item.kind}:${item.id}`} className="flex items-center gap-3 py-2.5">
                      <Icon className="size-4 shrink-0 text-muted-foreground" />
                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center gap-x-2">
                          <span className="truncate text-sm">{item.title}</span>
                          <Badge variant="outline">
                            {item.status === "revoked" ? "Revoked" : "Expired"}
                          </Badge>
                        </div>
                        <p className="truncate text-xs text-muted-foreground">{item.subtitle}</p>
                      </div>
                      {canManage && (
                        <Button
                          variant="ghost"
                          size="sm"
                          disabled={clearOne.isPending}
                          onClick={() => clearOne.mutate(String(item.id))}
                        >
                          Clear
                        </Button>
                      )}
                    </li>
                  );
                })}
              </ul>
            </Disclosure>
          </div>
        )}
      </div>
      {/* A connection opens the one canonical disconnect dialog: the same keep/remove and
          revoke-records choices, and the same consequences, as the Connections page. The
          overview item's id is the connection id and its title the other family's name. A
          request gets the dialog's plain cancel or decline. A connection the list no longer has
          is over, which the dialog says. */}
      {pending?.kind === "connection" && (
        <DisconnectDialog
          connection={{
            id: pending.id,
            other_family_name: pending.title,
            status: connectionRow(pending.id)?.status ?? "revoked",
            direction: connectionRow(pending.id)?.direction ?? "outgoing",
          }}
          familyId={familyId}
          stale={!connectionsRead}
          onClose={() => setPending(null)}
        />
      )}
      <ConfirmDialog
        open={pending != null && pending.kind !== "connection"}
        onOpenChange={(o) => !o && setPending(null)}
        title={pending?.kind === "report_schedule" ? "Pause scheduled reports?" : "Revoke access?"}
        description={
          pending?.kind === "report_schedule"
            ? `Future report emails for "${pending.title}" will stop. Previously sent links remain active until they expire or are revoked.`
            : pending
              ? `Anyone holding the link or share for "${pending.title}" will immediately lose access. This can't be undone.`
              : ""
        }
        confirmLabel={pending?.kind === "report_schedule" ? "Pause" : "Revoke"}
        destructive
        loading={revoke.isPending}
        onConfirm={() => pending && revoke.mutate(pending)}
      />
      <ConfirmDialog
        open={confirmClearAll}
        onOpenChange={(o) => !o && !clearAll.isPending && setConfirmClearAll(false)}
        title="Clear all past shares?"
        description="This removes expired and revoked shares from your history list. Active shares aren't affected."
        confirmLabel="Clear all"
        loading={clearAll.isPending}
        onConfirm={() =>
          clearAll.mutate(undefined, {
            onSettled: () => setConfirmClearAll(false),
          })
        }
      />
    </SectionCard>
  );
}
