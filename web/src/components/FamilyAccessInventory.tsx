import { FamilyKeyChangeOffer } from "@/components/FamilyKeyChangeCard";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Mail, RotateCcw, Users, X } from "lucide-react";
import { useCallback, useContext, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import { GeneratedAvatar } from "@/components/GeneratedAvatar";
import { InviteLinkResult } from "@/components/InviteLinkResult";
import { ShareFamilyKeyDialog } from "@/components/ShareFamilyKeyDialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { EmptyState, LoadError, PageSkeleton } from "@/components/ui/feedback";
import { FormError } from "@/components/ui/form-error";
import { Select } from "@/components/ui/input";
import { DividedList, SectionCard } from "@/components/ui/section";
import { api, ApiError, sessionEpoch } from "@/lib/api";
import { DOCTOR_SHARING_COPY } from "@/lib/doctorSharing";
import { friendlyClaimError } from "@/lib/invites";
import { retainedReadMessage } from "@/lib/readState";
import { withSharingAuth } from "@/lib/useRecentAuth";
import { canManageInvitation, canManageMembership, pendingMembershipRole, PENDING_EMAIL_COPY, PENDING_EMAIL_OWNER_COPY, PENDING_EMAIL_SELF_COPY, ROLE_SENT_FOR_CONFIRMATION, roleLabel, useUnitRole } from "@/lib/roles";
import type { Invitation, Membership, Role } from "@/lib/types";
import { formatDate } from "@/lib/utils";
import { outcomeUnknown, UNCONFIRMED_WRITE_MESSAGE } from "@/lib/writeOutcome";
import { isOpaqueSession } from "@/lib/vaultCustody";
import { AuthContext } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";

/**
 * The ONE "Logins and invitations" inventory: the canonical membership and
 * invitation rows, their queries (`memberships` / manager-only `invitations` keys), mutations and
 * result dialogs, rendered by both the Users page and Sharing & access. Moved out of UsersPage,
 * never copied. TWIN: Android ui/FamilyAccessInventory.kt ↔ iOS UI/FamilyAccessInventory.swift.
 *
 * Authority comes from the caller's own role in `familyId` (never from a row being present), and
 * every mutation captures its family + owner generation in its variables: a request opened in
 * family A that settles after a switch to B invalidates only A's caches and shows nothing in B.
 */
export function FamilyAccessInventory({ familyId }: { familyId: string }) {
  useFormatPreferences();
  const { activeUnit } = useUnit();
  const unitRole = useUnitRole();
  // The role is the caller's in the ACTIVE family; any other family id carries no authority.
  const role: Role | null = activeUnit?.id === familyId ? unitRole.role : null;
  const canManage = role === "owner" || role === "admin";
  const qc = useQueryClient();
  // Login (session epoch) × family × role: the generation every scope-owned result belongs to.
  const owner = `${sessionEpoch()}:${familyId}:${role ?? ""}`;
  const live = useRef(owner);
  live.current = owner;
  const isCurrent = useCallback((captured: string) => live.current === captured, []);

  // Losing manager rights (or opening as a non-manager) discards any invitation rows, including
  // a read still in flight: the request is cancelled and its cache entry removed.
  useEffect(() => {
    if (canManage || !familyId) return;
    void qc.cancelQueries({ queryKey: ["invitations", familyId] });
    qc.removeQueries({ queryKey: ["invitations", familyId] });
  }, [qc, familyId, canManage]);

  if (!familyId) return null;
  // Keyed by the generation, so dialogs, results and row state never survive a switch.
  return <InventoryBody key={owner} familyId={familyId} role={role} owner={owner} isCurrent={isCurrent} />;
}

/** Under a login that has joined but cannot open the family's records yet. */
export const WAITING_FOR_ACCESS = "Waiting for access to this family's records";

function roleVariant(role: Role): "default" | "secondary" | "outline" {
  if (role === "owner") return "default";
  if (role === "admin") return "secondary";
  return "outline";
}

type OwnerGuard = (captured: string) => boolean;

function InventoryBody({ familyId, role, owner, isCurrent }: {
  familyId: string;
  role: Role | null;
  owner: string;
  isCurrent: OwnerGuard;
}) {
  const qc = useQueryClient();
  const canManage = role === "owner" || role === "admin";
  const isOwner = role === "owner";
  // The invitation a Resend just returned. Once the new email is sent the old link stops
  // working, so the fresh one must be shown — on a server that sends no email it is the only way to deliver it,
  // and it is the route to a link for an invite whose own was lost or replayed (only its hash is
  // stored). A replayed resend carries no token and shows none. Twin of Android UsersScreen's
  // resend token. It belongs to this generation: the body remounts on any switch.
  const [resent, setResent] = useState<Invitation | null>(null);
  const [resendError, setResendError] = useState<string | null>(null);
  const [cancelling, setCancelling] = useState<Invitation | null>(null);

  const memberships = useQuery({
    queryKey: ["memberships", familyId],
    queryFn: () => api.listMemberships(familyId),
  });
  // Manager-only at the request boundary; the render below guards on `canManage` again.
  const invitations = useQuery({
    queryKey: ["invitations", familyId],
    queryFn: () => api.listInvitations(familyId),
    enabled: canManage,
  });

  // Which logins still wait for this family's key. Asked only by a manager whose own session
  // holds password-wrapped keys: nobody else could share the key, and other accounts have none.
  const userId = useContext(AuthContext)?.user?.id;
  const memberKeys = useQuery({
    queryKey: ["member-keys", familyId],
    queryFn: () => api.memberPublicKeys(familyId),
    enabled: canManage && isOpaqueSession(userId),
    retry: false,
  });
  const awaitingKey = new Map((memberKeys.data ?? []).filter((k) => !!k.pub_user_kem && !k.has_family_key).map((k) => [k.user_id, k.reset_on]));

  const cancelInvite = useMutation({
    mutationFn: (v: { familyId: string; owner: string; id: string }) => api.cancelInvitation(v.familyId, v.id),
    onSuccess: (_, v) => {
      qc.invalidateQueries({ queryKey: ["invitations", v.familyId] });
      if (!isCurrent(v.owner)) return;
      setCancelling(null);
      toast.success("Invite cancelled");
    },
    onError: (err, v) => {
      if (isCurrent(v.owner)) toast.error(err instanceof ApiError ? err.message : "Could not cancel.");
    },
  });

  const resendInvite = useMutation({
    mutationFn: (v: { familyId: string; owner: string; id: string }) =>
      withSharingAuth(v.familyId, (stepUp) => api.resendInvitation(v.familyId, v.id, { stepUp })),
    onSuccess: (inv, v) => {
      qc.invalidateQueries({ queryKey: ["invitations", v.familyId] });
      // A token returned for another generation is never shown in this one.
      if (isCurrent(v.owner)) setResent(inv);
    },
    onError: (err, v) => {
      // A refused handover says what to change first, so it stays on the page.
      if (isCurrent(v.owner)) setResendError(err instanceof ApiError ? friendlyClaimError(err.message) : "Could not resend.");
    },
  });

  const memberRows = memberships.data;
  const pending = canManage ? (invitations.data ?? []).filter((i) => i.status === "pending") : [];
  // "No users yet" only from reads that answered: the logins AND (for a manager) the invitations.
  const allClear = memberRows !== undefined && memberRows.length === 0 && pending.length === 0 &&
    (!canManage || invitations.data !== undefined);

  return (
    <SectionCard className="mb-4">
      <h2 className="mb-3 text-[11px] font-semibold uppercase tracking-[0.12em] text-ink-3">
        {DOCTOR_SHARING_COPY.INVENTORY_HEADING}
      </h2>
      <FamilyKeyChangeOffer />
      {/* Group 1 — logins (everyone in the family may read them). */}
      {memberships.isLoading ? (
        <PageSkeleton kind="list" rows={4} />
      ) : memberRows === undefined ? (
        <LoadError
          variant="inline"
          title="Couldn't load the logins for this family."
          retrying={memberships.isFetching}
          onRetry={() => void memberships.refetch()}
        />
      ) : allClear ? (
        <EmptyState icon={<Users />} title="No users yet" description="Invite someone to give them a login." />
      ) : (
        <>
          {memberships.isError && (
            <RefreshFailed subject="the login list" retrying={memberships.isFetching} onRetry={() => void memberships.refetch()} />
          )}
          <DividedList>
            {memberRows.map((m) => (
              <MembershipRow
                key={m.user_id}
                familyId={familyId}
                owner={owner}
                isCurrent={isCurrent}
                m={m}
                canManage={canManageMembership(role, m.role)}
                canGrantOwner={isOwner}
                canShareKey={canManage && !m.is_self && awaitingKey.has(m.user_id)}
                resetOn={awaitingKey.get(m.user_id)}
              />
            ))}
          </DividedList>
        </>
      )}

      {/* Group 2 — invitations, managers only (guarded here AND at the request). Its own read
          fails on its own: the logins above stay usable. */}
      {canManage && (
        invitations.isError && invitations.data === undefined ? (
          <LoadError
            variant="inline"
            className="mt-3"
            title="Couldn't load invitations."
            retrying={invitations.isFetching}
            onRetry={() => void invitations.refetch()}
          />
        ) : (
          <>
            {invitations.isError && (
              <RefreshFailed subject="invitations" retrying={invitations.isFetching} onRetry={() => void invitations.refetch()} />
            )}
            {resendError && <div className="mb-3"><FormError message={resendError} /></div>}
            {pending.length > 0 && (
              <DividedList className="border-t">
                {pending.map((inv) => (
                  <InvitationRow
                    key={inv.id}
                    inv={inv}
                    canAct={canManageInvitation(role, inv.role)}
                    busy={resendInvite.isPending || cancelInvite.isPending}
                    onResend={() => { setResendError(null); resendInvite.mutate({ familyId, owner, id: inv.id }); }}
                    onCancel={() => setCancelling(inv)}
                  />
                ))}
              </DividedList>
            )}
          </>
        )
      )}

      <ConfirmDialog
        open={canManage && cancelling !== null}
        onOpenChange={(o) => !o && setCancelling(null)}
        destructive
        title="Cancel this invitation?"
        description="The invitation link will stop working."
        confirmLabel="Cancel invitation"
        cancelLabel="Keep invitation"
        loading={cancelInvite.isPending}
        onConfirm={() => cancelling && cancelInvite.mutate({ familyId, owner, id: cancelling.id })}
      />

      <Dialog open={canManage && resent !== null} onOpenChange={(o) => !o && setResent(null)}>
        <DialogContent>
          {resent && (
            <InviteLinkResult
              title="New invite link"
              token={resent.token}
              linkKey={resent.link_key}
              email={resent.email}
              delivery={resent.email_delivery}
              onDone={() => setResent(null)}
            >
              <p className="text-sm text-muted-foreground">
                {resent.kind === "graduation" || resent.email_delivery === "sent" || resent.email_delivery === "not_configured"
                  ? "The previous link no longer works."
                  : "An earlier link may still work until it expires. To stop every link, cancel this invitation."}
              </p>
            </InviteLinkResult>
          )}
        </DialogContent>
      </Dialog>
    </SectionCard>
  );
}

/** Stale data stays on screen, but a failed re-read says so. */
function RefreshFailed({ subject, retrying, onRetry }: { subject: string; retrying: boolean; onRetry: () => void }) {
  return (
    <p role="status" className="mb-2 mt-2 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
      {retainedReadMessage(subject)}
      <Button variant="ghost" size="sm" disabled={retrying} onClick={onRetry}>Try again</Button>
    </p>
  );
}

function InvitationRow({ inv, canAct, busy, onResend, onCancel }: {
  inv: Invitation;
  canAct: boolean;
  busy: boolean;
  onResend: () => void;
  onCancel: () => void;
}) {
  const expired = new Date(inv.expires_at).getTime() < Date.now();
  return (
    <div className="flex flex-wrap items-center gap-3 py-3">
      <span className="grid size-10 shrink-0 place-items-center rounded-full bg-muted text-muted-foreground [&_svg]:size-5">
        <Mail />
      </span>
      <div className="min-w-0 flex-1">
        <p className="truncate text-sm font-semibold">{inv.email}</p>
        <p className="truncate text-[12px] font-medium text-muted-foreground">
          {/* A graduation invite grants no membership here, so its role is dead
              data — say what the invite actually offers instead. */}
          {inv.kind === "graduation"
            ? "Invited to set up their own account"
            : `Invited as ${roleLabel(inv.role)}`}{" "}
          ·{" "}
          {expired
            ? `link expired ${formatDate(inv.expires_at)}`
            : `awaiting acceptance · created ${formatDate(inv.created_at)}`}
        </p>
      </div>
      {inv.kind === "graduation" && (
        <span className="shrink-0 rounded-full bg-sage-tint px-3 py-1 text-[11px] font-semibold text-sage">
          Own account
        </span>
      )}
      {expired ? (
        <span className="shrink-0 rounded-full bg-clay-tint px-3 py-1 text-[11px] font-semibold text-clay">
          Expired
        </span>
      ) : (
        <span className="shrink-0 rounded-full bg-ochre-tint px-3 py-1 text-[11px] font-semibold text-ochre">
          Pending
        </span>
      )}
      {canAct && (
        <>
          <Button variant={expired ? "default" : "ghost"} size="sm" onClick={onResend} disabled={busy}>
            <RotateCcw className="mr-1.5 size-3.5" />
            Resend
          </Button>
          <Button variant="ghost" size="sm" onClick={onCancel} disabled={busy}>
            Cancel
          </Button>
        </>
      )}
    </div>
  );
}

function MembershipRow({
  familyId,
  owner,
  isCurrent,
  m,
  canManage,
  canGrantOwner,
  canShareKey,
  resetOn,
}: {
  familyId: string;
  owner: string;
  isCurrent: OwnerGuard;
  m: Membership;
  canManage: boolean;
  canGrantOwner: boolean;
  /** This login waits for the family's key and the caller may share it. */
  canShareKey: boolean;
  resetOn?: string | null;
}) {
  const qc = useQueryClient();
  const [confirmRemove, setConfirmRemove] = useState(false);
  const [sharingKey, setSharingKey] = useState(false);
  const pendingRole = pendingMembershipRole(m.pending_role);
  // Always the CAPTURED family's list — never whichever family is active when the answer lands.
  const refresh = (fid: string) => qc.invalidateQueries({ queryKey: ["memberships", fid] });

  const setRole = useMutation({
    mutationFn: (v: { familyId: string; owner: string; role: string }) => api.updateMembership(v.familyId, m.user_id, v.role),
    onSuccess: (res, v) => {
      void refresh(v.familyId);
      if (isCurrent(v.owner)) toast.success(pendingMembershipRole(res.pending_role) ? ROLE_SENT_FOR_CONFIRMATION : "Role updated");
    },
    onError: (err, v) => {
      if (!isCurrent(v.owner)) return;
      toast.error(err instanceof ApiError
        ? (err.status === 409 && (err.detail as { code?: string } | undefined)?.code === "email_unverified" ? PENDING_EMAIL_OWNER_COPY : err.message)
        : "Could not update role.");
    },
  });
  const resolveRole = useMutation({
    mutationFn: (v: { familyId: string; owner: string; confirm: boolean }) => v.confirm
      ? api.confirmMembershipRole(v.familyId, m.user_id)
      : api.declineMembershipRole(v.familyId, m.user_id),
    onSuccess: (_, v) => void refresh(v.familyId),
    onError: (err, v) => {
      if (outcomeUnknown(err)) {
        void refresh(v.familyId);
        if (isCurrent(v.owner)) toast.error(UNCONFIRMED_WRITE_MESSAGE);
      } else if (err instanceof ApiError && err.status === 409) {
        void refresh(v.familyId);
        if (isCurrent(v.owner)) toast.error((err.detail as { code?: string } | undefined)?.code === "email_unverified"
          ? PENDING_EMAIL_OWNER_COPY
          // ↔ Android ui/UsersScreen.kt ↔ iOS Screens/UsersScreen.swift
          : "This role has already been confirmed or declined. The user list has been refreshed.");
      } else if (isCurrent(v.owner)) {
        toast.error(err instanceof ApiError ? err.message : "Could not update role.");
      }
    },
  });
  const remove = useMutation({
    mutationFn: (v: { familyId: string; owner: string }) => api.removeMembership(v.familyId, m.user_id),
    onSuccess: (_, v) => {
      void refresh(v.familyId);
      qc.invalidateQueries({ queryKey: ["members", v.familyId] });
      qc.invalidateQueries({ queryKey: ["family-key-change", v.familyId] });
      if (!isCurrent(v.owner)) return;
      setConfirmRemove(false);
      toast.success("Access removed");
    },
    onError: (err, v) => {
      if (isCurrent(v.owner)) toast.error(err instanceof ApiError ? err.message : "Could not remove.");
    },
  });

  // Self and (the controls for) editing are hidden when you can't manage.
  const editable = canManage && !m.is_self;

  // The avatar + name link to that person's profile page when they have one.
  const identity = (
    <>
      <GeneratedAvatar name={m.display_name} className="size-10 text-sm" decorative />
      <div className="min-w-0 flex-1">
        <p className="flex items-center gap-1.5 truncate text-sm font-semibold">
          {m.display_name}
          {m.is_self && <span className="text-[11px] font-medium text-muted-foreground">(you)</span>}
        </p>
        <p className="truncate text-[12px] font-medium text-muted-foreground">{m.email}</p>
        {pendingRole && (
          <p className="text-xs text-muted-foreground">
            Invited as {roleLabel(pendingRole)} — waiting for an owner to confirm
          </p>
        )}
        {pendingRole && m.email_status === "unverified" && !m.is_self && (
          <p className="text-xs text-muted-foreground">
            {canGrantOwner ? PENDING_EMAIL_OWNER_COPY : PENDING_EMAIL_COPY}
          </p>
        )}
        {canShareKey && <p className="text-xs text-muted-foreground">{WAITING_FOR_ACCESS}</p>}
      </div>
    </>
  );

  return (
    <div className="flex flex-wrap items-center gap-3 py-3">
      <div className="min-w-0 flex-1">
      {m.member_id ? (
        <Link
          to={`/people/${m.member_id}`}
          className="flex min-w-0 flex-1 items-center gap-3 rounded-md hover:opacity-80"
          aria-label={`Open ${m.display_name}'s profile`}
        >
          {identity}
        </Link>
      ) : (
        <div className="flex min-w-0 flex-1 items-center gap-3">{identity}</div>
      )}
      {pendingRole && m.email_status === "unverified" && m.is_self && (
        <p className="mt-1 text-xs text-muted-foreground">
          <Link to="/security" className="text-primary underline">{PENDING_EMAIL_SELF_COPY}</Link>
        </p>
      )}
      </div>
      {canShareKey && (
        <>
          <Button variant="outline" size="sm" onClick={() => setSharingKey(true)} aria-label={`Share access with ${m.display_name}`}>
            Share access
          </Button>
          <ShareFamilyKeyDialog
            familyId={familyId}
            member={m}
            resetOn={resetOn}
            open={sharingKey}
            onOpenChange={setSharingKey}
            onShared={() => void qc.invalidateQueries({ queryKey: ["member-keys", familyId] })}
          />
        </>
      )}
      {editable && !pendingRole ? (
        <Select
          className="w-auto"
          value={m.role}
          onChange={(e) => setRole.mutate({ familyId, owner, role: e.target.value })}
          disabled={setRole.isPending}
          aria-label={`Role for ${m.display_name}`}
        >
          <option value="viewer">View only</option>
          <option value="member">Can edit</option>
          <option value="admin">Admin</option>
          {(canGrantOwner || m.role === "owner") && <option value="owner">Owner</option>}
        </Select>
      ) : (
        <Badge variant={roleVariant(m.role)} className="shrink-0 px-3 py-1 text-[11px]">
          {roleLabel(m.role)}
        </Badge>
      )}
      {pendingRole && canGrantOwner && (
        <div className="flex gap-2">
          <Button size="sm" disabled={resolveRole.isPending || m.email_status === "unverified"}
            aria-label={`Confirm role for ${m.display_name}`} onClick={() => resolveRole.mutate({ familyId, owner, confirm: true })}>
            Confirm
          </Button>
          <Button size="sm" variant="outline" disabled={resolveRole.isPending}
            aria-label={`Decline role for ${m.display_name}`} onClick={() => resolveRole.mutate({ familyId, owner, confirm: false })}>
            Decline
          </Button>
        </div>
      )}
      {editable && (
        <>
          <Button
            variant="ghost"
            size="icon"
            aria-label={`Remove ${m.display_name}`}
            onClick={() => setConfirmRemove(true)}
          >
            <X />
          </Button>
          <ConfirmDialog
            open={confirmRemove}
            onOpenChange={setConfirmRemove}
            destructive
            title={`Remove ${m.display_name}'s access?`}
            description="They lose their login to this family. Anything recorded for them stays — their person becomes managed again and can be re-invited later. Their private journal stays private — nobody here can open it unless they rejoin with the same account."
            confirmLabel="Remove access"
            loading={remove.isPending}
            onConfirm={() => remove.mutate({ familyId, owner })}
          />
        </>
      )}
    </div>
  );
}
