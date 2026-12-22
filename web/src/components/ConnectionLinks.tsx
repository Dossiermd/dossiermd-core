import { useMutation, useQuery, useQueryClient, type UseQueryResult } from "@tanstack/react-query";
import { ArrowRight, BellDot, Check, Hourglass, Link2, Plus, X } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Disclosure } from "@/components/ui/disclosure";
import { Select } from "@/components/ui/input";
import { LoadError, Spinner } from "@/components/ui/feedback";
import { AddMemberDialog } from "@/components/AddMemberDialog";
import { ConnectionScopeNotice } from "@/components/ConnectionScopeNotice";
import { api, ApiError } from "@/lib/api";
import { refreshRealtimeResources } from "@/lib/realtime";
import { useUnitRole } from "@/lib/roles";
import type { Connection, LinkCandidate, Member, MemberLink } from "@/lib/types";

// ↔ Android ConnectionsScreen.kt / iOS Screens/ConnectionsScreen.swift.
export function bridgeLinkStatus(status: string, bFamilyId: string, familyId: string): string {
  if (status === "confirmed") return "Linked";
  return bFamilyId === familyId ? "Needs your confirmation" : "Waiting to confirm";
}

/** A failed links read is never "no linked people" — say so, with a retry. */
function LinksLoadError({
  onRetry,
  retrying,
  className,
}: {
  onRetry: () => void;
  retrying: boolean;
  className?: string;
}) {
  return (
    <LoadError
      variant="inline"
      className={className}
      title="Couldn't load linked people"
      description="We couldn't fetch who's linked across your families just now."
      onRetry={onRetry}
      retrying={retrying}
    />
  );
}

/**
 * A read has failed — and stays failed while its Try again runs. With nothing cached,
 * TanStack puts a refetching query back to `pending` with no error (and, offline, PAUSES it with
 * isFetching false), which would otherwise drop the alert mid-retry and let the card say nobody
 * is linked. "No data yet but a read has failed" covers running and paused retries alike; once a
 * read has succeeded, only a current error counts, so a later background refresh of healthy rows
 * never flashes a failure (errorUpdateCount never resets).
 */
export function readFailed(read: UseQueryResult<unknown>): boolean {
  return read.isError || (!read.data && read.errorUpdateCount > 0);
}

/**
 * Compact, always-visible "Linked people" summary shown on the connection card (the
 * redesign): each linked person reads as "Mine ↔ Theirs · Linked" (confirmed),
 * "Name · Waiting to confirm" (you proposed), or "Name · Needs your confirmation"
 * (they proposed). Read-only — the propose/confirm/manage form lives on the focused
 * review page (`/connections/:id`), reached via "Manage →". Shares the `["links", …]`
 * query with the full panel so they stay in sync.
 */
export function ConnectionLinksSummary({
  connection,
  familyId,
}: {
  connection: Connection;
  familyId: string;
}) {
  const links = useQuery({
    queryKey: ["links", familyId, connection.id],
    queryFn: () => api.listLinks(connection.id),
  });
  const active = (links.data ?? []).filter((l) => l.status !== "removed");
  const failed = readFailed(links);

  return (
    <div>
      <div className="mb-2 flex items-center justify-between gap-2">
        <p className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
          Linked people
        </p>
        <Link
          to={`/connections/${connection.id}`}
          className="inline-flex items-center gap-1 text-[12px] font-semibold text-primary hover:underline"
        >
          Manage <ArrowRight className="size-3.5" />
        </Link>
      </div>
      {/* A failed refresh keys on what's on screen, not on whether data is cached: a cached
          empty list must not keep saying nobody is linked, and cached rows keep showing. */}
      {failed && active.length > 0 && (
        <LinksLoadError
          className="mb-2"
          onRetry={() => void links.refetch()}
          retrying={links.isFetching}
        />
      )}
      {failed && active.length === 0 ? (
        <LinksLoadError onRetry={() => void links.refetch()} retrying={links.isFetching} />
      ) : links.isPending ? (
        // Not loaded yet is not "nobody linked" either.
        <Spinner />
      ) : active.length === 0 ? (
        <p className="text-xs text-muted-foreground">
          No linked people yet.{" "}
          <Link to={`/connections/${connection.id}`} className="font-medium text-primary hover:underline">
            Link a relative →
          </Link>
        </p>
      ) : (
        <div className="flex flex-wrap gap-x-6 gap-y-3">
          {active.map((l) => {
            const iAmProposer = l.a_family_id === familyId;
            const mineName = iAmProposer ? l.a_member_name : l.b_member_name;
            const theirsName = iAmProposer ? l.b_member_name : l.a_member_name;
            let Icon = Hourglass;
            let tone = "text-ochre";
            let label: string;
            let status: string;
            if (l.status === "confirmed") {
              Icon = Link2;
              tone = "text-sage";
              label = `${mineName} ↔ ${theirsName}`;
              status = bridgeLinkStatus(l.status, l.b_family_id, familyId);
            } else if (iAmProposer) {
              label = l.a_member_name;
              status = bridgeLinkStatus(l.status, l.b_family_id, familyId);
            } else {
              Icon = BellDot;
              tone = "text-primary";
              label = l.a_member_name;
              status = bridgeLinkStatus(l.status, l.b_family_id, familyId);
            }
            return (
              <div key={l.id} className="flex items-center gap-2.5">
                <Icon className={`size-[18px] shrink-0 ${tone}`} />
                <div className="min-w-0">
                  <p className="truncate text-[12.5px] font-semibold">{label}</p>
                  <p className="truncate text-[10.5px] font-medium text-muted-foreground">{status}</p>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

const norm = (s: string) => s.trim().toLowerCase().replace(/\s+/g, " ");
/** Best-guess match of a name against the other unit's members: exact, else first name. */
function bestMatchId(name: string, candidates: LinkCandidate[]): string {
  const n = norm(name);
  if (!n) return "";
  const exact = candidates.find((c) => norm(c.display_name) === n);
  if (exact) return exact.id;
  const first = n.split(" ")[0];
  const byFirst = candidates.find((c) => norm(c.display_name).split(" ")[0] === first);
  return byFirst ? byFirst.id : "";
}

/**
 * Per-connection "linked people" UI: assert which person in the other family is
 * the same person you track here. You propose one of your people *and* the likely
 * match on their side (auto-suggested); the other unit reviews and confirms (with
 * your suggestion pre-filled). Confirmed links merge the two trees and gate
 * hereditary auto-sharing.
 */
export function ConnectionLinks({
  connection,
  familyId,
  members: loadedMembers,
  defaultOpen = false,
}: {
  connection: Connection;
  familyId: string;
  /** Undefined until your people have loaded: the host says so, and no picker is offered. */
  members: Member[] | undefined;
  /** Expand the panel by default — used on the focused link-review page. */
  defaultOpen?: boolean;
}) {
  const qc = useQueryClient();
  const members = loadedMembers ?? [];
  // Linking people across families is a family-level action (admin/owner only,
  // server-enforced) — the list stays readable, the propose/confirm/remove
  // controls hide for everyone else.
  const { canManage } = useUnitRole();
  const [proposeId, setProposeId] = useState("");
  const [proposeSuggestId, setProposeSuggestId] = useState("");
  const [confirmSel, setConfirmSel] = useState<Record<string, string>>({});
  // A confirmed link pending unlink — gated by a confirmation dialog (broad impact:
  // un-merges the trees, stops hereditary sharing). Pending links unlink instantly.
  const [pendingUnlinkId, setPendingUnlinkId] = useState<string | null>(null);

  // Keyed by familyId first so the realtime bridge (which invalidates
  // [resource, family_id]) can refresh it when the other side proposes/confirms.
  const links = useQuery({
    queryKey: ["links", familyId, connection.id],
    queryFn: () => api.listLinks(connection.id),
  });
  // The other unit's roster (Tier-0), so you can pick/suggest who to link to. Owner/admin
  // only on the server, and only the manager's propose form reads it — nobody else asks.
  const candidates = useQuery({
    queryKey: ["link-candidates", familyId, connection.id],
    queryFn: () => api.listCandidateMembers(connection.id),
    enabled: canManage,
  });

  // The same keys the realtime "links" event refreshes (links, connected tree, family history).
  const invalidate = () => void refreshRealtimeResources(qc, familyId, ["links"]);
  const onErr = (err: unknown) =>
    toast.error(err instanceof ApiError ? err.message : "Could not update link.");

  const propose = useMutation({
    mutationFn: ({ memberId, suggestedId }: { memberId: string; suggestedId: string }) =>
      api.proposeLink(connection.id, memberId, suggestedId || null),
    onSuccess: () => {
      invalidate();
      setProposeId("");
      setProposeSuggestId("");
      toast.success("Proposed — waiting for them to confirm");
    },
    onError: onErr,
  });
  const confirm = useMutation({
    mutationFn: ({ linkId, memberId }: { linkId: string; memberId: string }) =>
      api.confirmLink(linkId, memberId),
    onSuccess: () => {
      invalidate();
      toast.success("People linked");
    },
    onError: onErr,
  });
  const remove = useMutation({
    mutationFn: (linkId: string) => api.removeLink(linkId),
    onSuccess: () => {
      invalidate();
      toast.success("Link removed");
    },
    onError: onErr,
  });

  const active = (links.data ?? []).filter((l) => l.status !== "removed");
  const usedMine = new Set(
    active
      .map((l) => (l.a_family_id === familyId ? l.a_member_id : l.b_family_id === familyId ? l.b_member_id : null))
      .filter((x): x is string => !!x),
  );
  const availableMine = members.filter((m) => !usedMine.has(m.id));
  // The other unit's already-linked members (the side whose family isn't ours).
  const usedTheirs = new Set(
    active
      .map((l) => (l.a_family_id !== familyId ? l.a_member_id : l.b_member_id))
      .filter((x): x is string => !!x),
  );
  const availableTheirs = (candidates.data ?? []).filter((c) => !usedTheirs.has(c.id));
  const confirmedCount = active.filter((l) => l.status === "confirmed").length;

  // Picking your person auto-suggests the most likely match on their side.
  const onSelectMine = (id: string) => {
    setProposeId(id);
    const mine = members.find((m) => m.id === id);
    setProposeSuggestId(mine ? bestMatchId(mine.display_name, availableTheirs) : "");
  };
  // The confirmer's choice defaults to the proposer's suggestion until overridden.
  const confirmValue = (l: MemberLink) => confirmSel[l.id] ?? l.suggested_member_id ?? "";

  return (
    <Disclosure label={`Linked people${confirmedCount ? ` (${confirmedCount})` : ""}`} defaultOpen={defaultOpen}>
      {/* Before anything that proposes or confirms a link — and shown to every role. */}
      <ConnectionScopeNotice stage="link" otherFamilyName={connection.other_family_name} />

      {/* Also on a failed refresh over cached links, which stay listed (and actionable) below. */}
      {readFailed(links) && (
        <LinksLoadError onRetry={() => void links.refetch()} retrying={links.isFetching} />
      )}

      {active.length > 0 && (
        <ul className="space-y-1.5">
          {active.map((l) => {
            const iAmProposer = l.a_family_id === familyId;
            const mineName = iAmProposer ? l.a_member_name : l.b_member_name;
            const theirsName = iAmProposer ? l.b_member_name : l.a_member_name;
            // Kinship of the person on *my* side, relative to me — the design's
            // per-row relation descriptor under each linked pair.
            const mineId = iAmProposer ? l.a_member_id : l.b_member_id;
            const mineRelation = members.find((m) => m.id === mineId)?.relationship_label ?? null;

            if (l.status === "confirmed") {
              return (
                <li
                  key={l.id}
                  className="flex items-center justify-between gap-2 rounded-md border bg-muted px-3 py-2 text-sm"
                >
                  <div className="flex min-w-0 items-center gap-2.5">
                    <Link2 className="size-4 shrink-0 text-sage" />
                    <div className="min-w-0">
                      <p className="truncate font-medium">
                        {mineName} ↔ {theirsName}
                      </p>
                      <p className="truncate text-[11px] font-medium text-muted-foreground">
                        {mineRelation ? `${mineRelation} · Linked` : "Linked"}
                      </p>
                    </div>
                  </div>
                  {canManage && (
                    <Button
                      variant="ghost"
                      size="icon"
                      className="size-7 shrink-0"
                      aria-label="Unlink"
                      onClick={() => setPendingUnlinkId(l.id)}
                    >
                      <X />
                    </Button>
                  )}
                </li>
              );
            }
            // Pending I proposed — awaiting their confirmation.
            if (iAmProposer) {
              return (
                <li
                  key={l.id}
                  className="flex items-center justify-between gap-2 rounded-md border border-dashed px-3 py-2 text-sm"
                >
                  <div className="flex min-w-0 items-center gap-2.5">
                    <Hourglass className="size-4 shrink-0 text-ochre" />
                    <div className="min-w-0">
                      <p className="truncate font-medium">{l.a_member_name}</p>
                      <p className="truncate text-[11px] font-medium text-muted-foreground">
                        Waiting to confirm
                      </p>
                    </div>
                  </div>
                  {canManage && (
                    <Button variant="ghost" size="icon" className="size-7 shrink-0" aria-label="Cancel" onClick={() => remove.mutate(l.id)}>
                      <X />
                    </Button>
                  )}
                </li>
              );
            }
            // Incoming pending — they proposed; I confirm with one of my people.
            return (
              <li key={l.id} className="space-y-2 rounded-md border border-primary/30 bg-primary/5 px-3 py-2 text-sm">
                <p>
                  They want to link their <span className="font-medium">{l.a_member_name}</span> to one
                  of your people.
                </p>
                {l.suggested_member_name && (
                  <p className="text-xs text-muted-foreground">
                    They think this is{" "}
                    <span className="font-medium text-foreground">{l.suggested_member_name}</span> —
                    pre-selected below; change it if that’s not right.
                  </p>
                )}
                {canManage && !loadedMembers ? (
                  <div className="flex items-center justify-between gap-2">
                    <p className="text-xs text-muted-foreground">
                      You can confirm this once your people have loaded.
                    </p>
                    <Button className="shrink-0" variant="ghost" onClick={() => remove.mutate(l.id)}>
                      Dismiss
                    </Button>
                  </div>
                ) : canManage ? (
                  <>
                    <div className="flex items-end gap-2">
                      <Select
                        className="min-w-0 flex-1"
                        value={confirmValue(l)}
                        onChange={(e) => setConfirmSel((s) => ({ ...s, [l.id]: e.target.value }))}
                        aria-label="Your matching person"
                      >
                        <option value="">Select your person…</option>
                        {availableMine.map((m) => (
                          <option key={m.id} value={m.id}>
                            {m.display_name}
                          </option>
                        ))}
                      </Select>
                      <Button
                        className="shrink-0"
                        disabled={!confirmValue(l) || confirm.isPending}
                        onClick={() => confirm.mutate({ linkId: l.id, memberId: confirmValue(l) })}
                      >
                        <Check /> Confirm
                      </Button>
                      <Button className="shrink-0" variant="ghost" onClick={() => remove.mutate(l.id)}>
                        Dismiss
                      </Button>
                    </div>
                    <AddMemberDialog
                      familyId={familyId}
                      members={members}
                      onCreated={(m) => setConfirmSel((s) => ({ ...s, [l.id]: m.id }))}
                      trigger={
                        <button type="button" className="text-xs font-medium text-primary hover:underline">
                          Not in your tree yet? Add {l.a_member_name} as a relative
                        </button>
                      }
                    />
                  </>
                ) : (
                  <p className="text-xs text-muted-foreground">
                    Only a family admin can confirm this link.
                  </p>
                )}
              </li>
            );
          })}
        </ul>
      )}

      {canManage && loadedMembers && (
      <div className="space-y-2 border-t pt-3">
        <p className="text-xs font-medium">Link a new person</p>
        {readFailed(candidates) && (
          <LoadError
            variant="inline"
            title={`Couldn't load the people in ${connection.other_family_name}`}
            onRetry={() => void candidates.refetch()}
            retrying={candidates.isFetching}
          />
        )}
        <div className="grid gap-2 sm:grid-cols-[1fr_auto_1fr]">
          <Select
            value={proposeId}
            onChange={(e) => onSelectMine(e.target.value)}
            aria-label="Your person"
          >
            <option value="">
              {availableMine.length ? "Your person…" : "No one to link yet"}
            </option>
            {availableMine.map((m) => (
              <option key={m.id} value={m.id}>
                {m.display_name}
              </option>
            ))}
          </Select>
          <span className="hidden self-center text-muted-foreground sm:inline">↔</span>
          <Select
            value={proposeSuggestId}
            onChange={(e) => setProposeSuggestId(e.target.value)}
            aria-label={`Matching person in ${connection.other_family_name}`}
            disabled={!availableTheirs.length}
          >
            <option value="">
              {availableTheirs.length
                ? `Who this is in ${connection.other_family_name}…`
                : candidates.data ? "No one to link there yet" : "Their people haven't loaded"}
            </option>
            {availableTheirs.map((c) => (
              <option key={c.id} value={c.id}>
                {c.display_name}
                {c.is_self ? " (them)" : ""}
              </option>
            ))}
          </Select>
        </div>
        <p className="text-xs text-muted-foreground">
          Pick who this is in {connection.other_family_name} — we suggest the likely match. They
          review and confirm.
        </p>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <AddMemberDialog
            familyId={familyId}
            members={members}
            onCreated={(m) => onSelectMine(m.id)}
            trigger={
              <button type="button" className="text-xs font-medium text-primary hover:underline">
                The person isn’t in your tree yet? Add them first
              </button>
            }
          />
          <Button
            className="shrink-0"
            disabled={!proposeId || propose.isPending}
            onClick={() => propose.mutate({ memberId: proposeId, suggestedId: proposeSuggestId })}
          >
            {propose.isPending ? <Spinner className="size-4 text-primary-foreground" /> : <Plus />}
            Propose
          </Button>
        </div>
      </div>
      )}

      <ConfirmDialog
        open={pendingUnlinkId !== null}
        onOpenChange={(o) => !o && setPendingUnlinkId(null)}
        destructive
        title="Unlink these people?"
        description="They'll no longer be treated as the same person across your family and theirs. Your shared family tree un-merges and any hereditary-condition sharing that relied on this link stops. You can re-link them later."
        confirmLabel="Unlink"
        cancelLabel="Keep linked"
        loading={remove.isPending}
        onConfirm={() =>
          pendingUnlinkId &&
          remove.mutate(pendingUnlinkId, { onSettled: () => setPendingUnlinkId(null) })
        }
      />
    </Disclosure>
  );
}
