import { useFormatPreferences } from "@/lib/formatPreferences";
import { safeAuthorizeUrl } from "@/lib/integrations";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ShieldAlert, ShieldCheck, Trash2 } from "lucide-react";
import { useContext, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { reportRefusalOf } from "@/components/ReportRefusal";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { LoadError, Spinner } from "@/components/ui/feedback";
import { Input, Select } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { api, ApiError, NetworkError } from "@/lib/api";
import { withSharingAuth } from "@/lib/useRecentAuth";
import {
  BREAK_GLASS_END_LINK_CANCEL,
  BREAK_GLASS_END_LINK_CONFIRM,
  BREAK_GLASS_END_LINK_TITLE,
  breakGlassEndLinkBody,
  editEndsReleasedLink,
} from "@/lib/breakGlass";
import { REPORT_SECTIONS } from "@/lib/report";
import { useAvailableReportSections } from "@/lib/useReportSections";
import { useUnitRole } from "@/lib/roles";
import type { Schemas } from "@/lib/schema";
import type { Connection, Member } from "@/lib/types";
import { formatDate, formatDateTime } from "@/lib/utils";
import {
  checkStoredEmergencyApproval,
  contactSafetyCode,
  EmergencyReviewRequired,
  EmergencySettingsMismatch,
  emergencyReleaseUrl,
  ownSafetyCode,
  prepareEmergencySnapshot,
  rekeyEmergencyGrant,
  type EmergencyRekeyMode,
} from "@/lib/outwardFlows";
import {
  asOfLine,
  EMERGENCY_COPY_NOT_PREPARED,
  EMERGENCY_OPEN_FAILED,
  EMERGENCY_PREPARE_ACTION,
  EMERGENCY_REVIEW_ACTION,
  emergencyCopyLine,
  emergencyNoneContact,
  emergencyReleasedNote,
  emergencyReviewRequired,
  SAFETY_CODE_LABEL,
  SAFETY_CODE_OWN_HINT,
  safetyCodeContactHint,
} from "@/lib/outwardSharing";
import { useSealsOutward } from "@/lib/useOutwardRefresh";
import { AuthContext } from "@/providers/AuthProvider";
import { POLICY_DENIED_MESSAGE } from "@/lib/targetPolicy";

/** The server's answer on the emergency routes while `break_glass` is off. */
export const BREAK_GLASS_OFF = "Emergency access is turned off.";
export function isBreakGlassOff(err: unknown): boolean {
  // The api layer words a switched-off feature as POLICY_DENIED_MESSAGE; the raw detail stays.
  return err instanceof ApiError && err.status === 404
    && (err.detail === "feature not available" || err.message === "feature not available" || err.message === POLICY_DENIED_MESSAGE);
}
// TWIN: Android ui/BreakGlassPanel.kt ↔ iOS Screens/BreakGlassPanel.swift (same names, copy).
/** The one 404 for a caller who may no longer act on this connection: it says nothing about the link. */
export const BREAK_GLASS_NO_ACCESS =
  "This connection has ended or your role has changed. Ask an owner or admin of your family.";
const isNoAccess = (err: unknown) =>
  err instanceof ApiError && err.status === 404 && err.message === "connection not found";
export const BREAK_GLASS_NEW_LINK = "Get a new link";
export const BREAK_GLASS_NEW_LINK_UNCONFIRMED = "We couldn't confirm the new link. Press Get a new link again.";
export const BREAK_GLASS_REPLACE_TITLE = "Get a new link?";
export const BREAK_GLASS_REPLACE_BODY =
  "The current link stops working for everyone who has it. The new one opens the same report and expires at the same time.";
export const BREAK_GLASS_REPLACE_CANCEL = "Keep this link";
export const BREAK_GLASS_NOT_REPLACED =
  "A new link isn't available. The current one may still open. If it doesn't, request access again.";
export const breakGlassEarlierLink = (releasedOn: string | null) =>
  releasedOn ? `Earlier link, released ${releasedOn}.` : "Earlier link.";
/** Only the covered person may include their own private records. */
export const includePrivateSubjectOnly = (name: string) => `Only ${name} can include their private records.`;

/**
 * Break-glass emergency access, per accepted connection. Two sides:
 * - Owner: grant a connected family the standing right to request an emergency copy of a
 *   person's chosen profile sections, after a veto window, optionally including private
 *   (Tier-2) items — the explicit opt-in that is never silent.
 * - Grantee: see what you've been pre-authorised for, request it, and (after the window,
 *   if not vetoed) open the released report link.
 */
export function BreakGlassPanel({
  connection,
  familyId,
  members,
}: {
  connection: Connection;
  familyId: string;
  /** Undefined until your people have loaded: the host says so, and no grant form is offered. */
  members: Member[] | undefined;
}) {
  // ADR-0061: a device-held family sees its OWN safety code here, computed from the
  // vault key this device holds, to read to the family on the other end.
  const sealed = useSealsOutward(familyId);
  const ownCode = useQuery({
    queryKey: ["own-safety-code", familyId],
    queryFn: () => ownSafetyCode(familyId),
    enabled: sealed && connection.status === "accepted",
    staleTime: Infinity,
    retry: false,
  });
  if (connection.status !== "accepted") return null;
  return (
    <div className="mt-2 rounded-lg border border-dashed border-border bg-muted/30 p-3">
      <div className="mb-2 flex items-center gap-2 text-sm font-semibold text-ink-1">
        <ShieldAlert className="size-4 text-ochre" aria-hidden />
        Emergency access
      </div>
      {sealed && ownCode.data && (
        <SafetyCode code={ownCode.data} hint={SAFETY_CODE_OWN_HINT} testId="safety-code-own" />
      )}
      <OwnerGrants connection={connection} familyId={familyId} members={members} />
      {/* Keyed by family too: one person can open the same connection from either side, and a
          released link held for one family must never show in the other. */}
      <GranteeRequests key={`${familyId}:${connection.id}`} connection={connection} familyId={familyId} />
    </div>
  );
}

function OwnerGrants({
  connection,
  familyId,
  members,
}: {
  connection: Connection;
  familyId: string;
  members: Member[] | undefined;
}) {
  // Admins manage every grant; anyone else sees (and, as a member, removes) only the grants
  // about their own person — the server filters the list.
  const { canManage, canEdit } = useUnitRole();
  const qc = useQueryClient();
  const [confirm, setConfirm] = useState<string | null>(null);
  // ADR-0061: a device-held family's emergency copy is sealed on a device; each row says how
  // current it is, and an owner/admin can set the next key epoch and prepare it now.
  const sealed = useSealsOutward(familyId);
  const owner = useContext(AuthContext)?.user ?? null;
  const prepare = useMutation({
    mutationFn: (g: Schemas["BreakGlassGrantOut"]) =>
      prepareEmergencyCopy(familyId, g, owner, { kind: "automatic", connectionFamilyId: connection.other_family_id }),
    onSettled: () => qc.invalidateQueries({ queryKey: ["break-glass-grants", familyId] }),
  });
  const contactCode = useContactSafetyCode(familyId, connection, sealed).data?.code ?? null;
  const [reviewing, setReviewing] = useState<Schemas["BreakGlassGrantOut"] | null>(null);

  const grants = useQuery({
    queryKey: ["break-glass-grants", familyId],
    queryFn: () => api.listBreakGlassGrants(familyId),
    enabled: !!familyId,
  });
  const del = useMutation({
    mutationFn: (id: string) => api.deleteBreakGlassGrant(familyId, id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["break-glass-grants", familyId] });
      toast.success("Grant removed");
    },
    onError: () => toast.error("Could not remove grant."),
  });

  const mine = (grants.data ?? []).filter((g) => g.connection_id === connection.id);
  // A non-admin with nothing about them here has nothing to see.
  if (!canManage && mine.length === 0 && !grants.isError) return null;

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between">
        <p className="text-xs text-muted-foreground">
          {canManage
            ? `What ${connection.other_family_name ?? "this family"} may request in an emergency`
            : "Emergency access about you"}
        </p>
        {canManage && members && (
          <GrantDialog
            connection={connection}
            familyId={familyId}
            members={members}
            grants={mine}
            // A failed first read leaves no data with isPending false: Save stays off until a list lands.
            grantsLoading={grants.data === undefined}
          />
        )}
      </div>
      {/* A failed read is never "no grants": the owner may be looking for one to remove, and the
          family may still hold standing access. Copy word for word with Android and iOS
          (BreakGlassPanel.kt / .swift). */}
      {grants.isError && (
        <LoadError
          variant="inline"
          title="Couldn't check the emergency access you've granted."
          description="Anything already granted still stands — try again to see it."
          onRetry={() => void grants.refetch()}
          retrying={grants.isFetching}
        />
      )}
      {mine.length > 0 && (
        <ul className="space-y-1">
          {mine.map((g) => (
            <GrantRow
              key={g.id}
              grant={g}
              familyId={familyId}
              connection={connection}
              sealed={sealed}
              canManage={canManage}
              canEdit={canEdit}
              contactCode={contactCode}
              preparing={prepare.isPending}
              prepareError={prepare.isError && prepare.variables?.id === g.id ? prepare.error : null}
              onPrepare={() => prepare.mutate(g)}
              canReview={members !== undefined}
              onReview={() => setReviewing(g)}
              onRemove={() => setConfirm(g.id)}
            />
          ))}
        </ul>
      )}
      {canManage && members && (
        <GrantDialog
          connection={connection}
          familyId={familyId}
          members={members}
          grants={mine}
          grantsLoading={grants.data === undefined}
          editing={reviewing}
          open={reviewing !== null}
          onOpenChange={(o) => !o && setReviewing(null)}
        />
      )}
      <ConfirmDialog
        open={confirm !== null}
        onOpenChange={(o) => !o && setConfirm(null)}
        title="Remove this emergency grant?"
        description="The family will no longer be able to request emergency access to this person. Any pending request is cancelled."
        confirmLabel="Remove"
        onConfirm={() => {
          if (confirm) del.mutate(confirm);
          setConfirm(null);
        }}
      />
    </div>
  );
}

type Grant = Schemas["BreakGlassGrantOut"];

/** The contact family's safety code for this connection, only for a device-held
 *  family: the key the server names, bound to the connection's other family as this device
 *  knows it. */
function useContactSafetyCode(familyId: string, connection: Connection, sealed: boolean) {
  return useQuery({
    queryKey: ["contact-safety-code", familyId, connection.id, connection.other_family_id],
    queryFn: () => contactSafetyCode(familyId, connection.id, connection.other_family_id),
    enabled: sealed && !!familyId,
    staleTime: 5 * 60_000,
    retry: false,
  });
}

/** One safety code with the sentence that says whose it is and what to do with it. */
export function SafetyCode({ code, hint, testId }: { code: string; hint: string; testId?: string }) {
  return (
    <p className="mb-2 text-xs text-muted-foreground" data-testid={testId}>
      <span className="font-medium text-ink-1">{SAFETY_CODE_LABEL}: </span>
      <span className="break-words font-mono tabular-nums text-ink-1">{code}</span>
      <span className="mt-0.5 block">{hint}</span>
    </p>
  );
}

function GrantRow({
  grant: g,
  familyId,
  connection,
  sealed,
  canManage,
  canEdit,
  contactCode,
  preparing,
  prepareError,
  onPrepare,
  canReview,
  onReview,
  onRemove,
}: {
  grant: Grant;
  familyId: string;
  connection: Connection;
  sealed: boolean;
  canManage: boolean;
  canEdit: boolean;
  contactCode: string | null;
  preparing: boolean;
  prepareError: unknown;
  onPrepare: () => void;
  canReview: boolean;
  onReview: () => void;
  onRemove: () => void;
}) {
  // A grant waiting for keys is keyed only against the settings a person approved.
  // With no approval, or one that does not open or match, its row asks for a review instead.
  // Only the grant's creator may set its keys (`can_set_keys`): anyone else reads the line
  // without the Review or Prepare actions.
  const userId = useContext(AuthContext)?.user?.id ?? null;
  const needsKeys = sealed && g.active && g.rekey_required;
  const setsKeys = canManage && g.can_set_keys;
  const stored = g.sealed_approval ?? null;
  const check = useQuery({
    queryKey: ["emergency-approval-check", familyId, g.id, g.key_epoch, g.delay_hours, g.include_private, stored],
    queryFn: () =>
      checkStoredEmergencyApproval({
        familyId,
        grant: g,
        connectionFamilyId: connection.other_family_id,
        userId: userId ?? "",
      }),
    enabled: needsKeys && !!stored && !!userId,
    staleTime: Infinity,
    retry: false,
    refetchOnWindowFocus: false,
  });
  const review =
    needsKeys &&
    (!stored || check.data?.ok === false || prepareError instanceof EmergencyReviewRequired);
  return (
    <li className="flex items-center justify-between gap-2 rounded-md bg-card px-2.5 py-1.5 text-xs">
      <span className="min-w-0">
        <span className="font-medium text-ink-1">{g.member_name}</span> —{" "}
        {g.sections.length ? `${g.sections.length} sections` : "all sections"}, after{" "}
        {g.delay_hours}h
        {g.include_private && (
          <span className="ml-1 rounded bg-destructive/10 px-1 py-0.5 font-semibold text-destructive">
            incl. private
          </span>
        )}
        {sealed && (
          <span className="mt-0.5 block text-muted-foreground">
            {review
              ? emergencyReviewRequired(g.member_name ?? "this person")
              : g.rekey_required
                ? emergencyCopyLine(null, formatDate, Date.now())
                : emergencyCopyLine(g.snapshot_as_of ?? null, formatDate, Date.now()) ??
                  asOfLine(formatDateTime(g.snapshot_as_of!))}
          </span>
        )}
        {sealed && contactCode && (
          <span className="mt-0.5 block text-muted-foreground" data-testid="safety-code-contact">
            {SAFETY_CODE_LABEL} ({connection.other_family_name ?? "this family"}):{" "}
            <span className="font-mono tabular-nums text-ink-1">{contactCode}</span>
          </span>
        )}
        {sealed && !review && prepareError != null && (
          <span role="alert" className="mt-0.5 block text-destructive">
            {prepareError instanceof Error ? prepareError.message : EMERGENCY_OPEN_FAILED}
          </span>
        )}
      </span>
      {review && setsKeys && (
        <Button
          variant="outline"
          size="sm"
          className="h-7 shrink-0"
          aria-label={`${EMERGENCY_REVIEW_ACTION} emergency access for ${g.member_name ?? "this person"}`}
          disabled={!canReview}
          onClick={onReview}
        >
          {EMERGENCY_REVIEW_ACTION}
        </Button>
      )}
      {sealed && !review && canManage && g.active && (g.rekey_required || !g.key_epoch ? setsKeys : !g.snapshot_as_of) && (
        <Button variant="outline" size="sm" className="h-7 shrink-0" disabled={preparing} onClick={onPrepare}>
          {EMERGENCY_PREPARE_ACTION}
        </Button>
      )}
      {canEdit && (
        <Button
          variant="ghost"
          size="icon"
          className="size-6 shrink-0"
          aria-label={`Remove emergency grant for ${g.member_name}`}
          onClick={onRemove}
        >
          <Trash2 className="size-3.5" />
        </Button>
      )}
    </li>
  );
}

/**
 * Create a grant, or (with `editing`) change one. On a device-held family the save is the
 * person's approval: the device checks the returned grant matches what was entered,
 * seals the approval and makes the keys; a mismatch seals nothing and the form says so.
 */
function GrantDialog({
  connection,
  familyId,
  members,
  editing = null,
  open: controlledOpen,
  onOpenChange,
  grants,
  grantsLoading,
}: {
  connection: Connection;
  familyId: string;
  members: Member[];
  editing?: Grant | null;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  /** This connection's grants: saving over one that released a live link may end it. */
  grants: Schemas["BreakGlassGrantOut"][];
  /** Until the list lands, a save could end a released link without asking. */
  grantsLoading: boolean;
}) {
  const [confirmEnd, setConfirmEnd] = useState(false);
  const controlled = controlledOpen !== undefined;
  const [ownOpen, setOwnOpen] = useState(false);
  const open = controlled ? controlledOpen : ownOpen;
  // A create whose saved settings did not match turns into an edit of the grant it made, so
  // "Try again" never creates a second one.
  const [made, setMade] = useState<Grant | null>(null);
  const target = editing ?? made;
  const selfId = members.find((m) => m.is_self)?.id ?? "";
  const [memberId, setMemberId] = useState(selfId);
  const [sections, setSections] = useState<string[]>([]);
  // Only sections this unit's flags allow are offered.
  const available: string[] = useAvailableReportSections();
  const [delayHours, setDelayHours] = useState("24");
  const [includePrivate, setIncludePrivate] = useState(false);
  const [expiresDays, setExpiresDays] = useState("7");
  const [formError, setFormError] = useState<string | null>(null);
  const qc = useQueryClient();
  // Another adult login's private records are theirs to include, not an admin's.
  const me = useContext(AuthContext)?.user?.id;
  const picked = members.find((m) => m.id === memberId);
  const otherLogin = !!picked?.user_id && picked.user_id !== me;
  const sealed = useSealsOutward(familyId);
  const owner = useContext(AuthContext)?.user ?? null;
  // The key shown is the key used: the save is bound to this answer's SHA-256.
  // Only the grant's creator may set its keys (`can_set_keys`, always true for a new grant);
  // anyone else's save sends the settings alone and fetches no contact key.
  const makesKeys = sealed && (!target || target.can_set_keys === true);
  const contactQuery = useContactSafetyCode(familyId, connection, makesKeys && open);
  const shownContact = contactQuery.data ?? null;

  const fill = (g: Grant | null) => {
    setMemberId(g?.member_id ?? selfId);
    setSections(g?.sections ?? []);
    setDelayHours(String(g?.delay_hours ?? 24));
    setIncludePrivate(g?.include_private ?? false);
    setExpiresDays(String(g?.link_expires_days ?? 7));
    setFormError(null);
  };
  const reset = () => {
    setMade(null);
    fill(null);
  };
  useEffect(() => {
    if (editing) fill(editing);
    // Filled once per grant opened; the person's edits are kept while it stays open.
  }, [editing?.id]);

  const setOpen = (o: boolean) => {
    if (controlled) onOpenChange?.(o);
    else setOwnOpen(o);
    if (!o) reset();
  };

  const nextSections = sections.filter((key) => available.includes(key));
  const nextPrivate = includePrivate && !otherLogin;
  // Saving over a grant whose released link goes beyond the new terms ends that link.
  // An edit reads the grant being edited; a create, any grant this connection already has for
  // the person (the server's upsert saves over it).
  const existing = target
    ? (grants.find((g) => g.id === target.id) ?? target)
    : grants.find((g) => g.member_id === memberId);
  const endsLink = !!existing && editEndsReleasedLink(
    existing.live_release,
    { sections: existing.sections, include_private: existing.include_private },
    { sections: nextSections, include_private: nextPrivate },
  );

  const save = useMutation({
    // Resolves "prepared" or, when the settings were saved but the copy could not be made here,
    // "not_prepared" (the row then offers Prepare again): never a plain success for that.
    mutationFn: async (): Promise<"prepared" | "not_prepared" | undefined> => {
      // The settings are always the form's: never a person or connection the server named.
      const submitted = {
        member_id: memberId,
        connection_id: connection.id,
        delay_hours: Math.max(0, Number.parseInt(delayHours, 10) || 0),
        include_private: nextPrivate,
      };
      const body = {
        sections: nextSections,
        delay_hours: submitted.delay_hours,
        include_private: submitted.include_private,
        link_expires_days: Math.max(1, Number.parseInt(expiresDays, 10) || 7),
      };
      // A grant the server made (or returned) for another person or connection than the form
      // shows is never edited or keyed: the person picked is the one the keys may cover.
      if (
        makesKeys &&
        target &&
        (target.member_id.toLowerCase() !== memberId.toLowerCase() ||
          target.connection_id.toLowerCase() !== connection.id.toLowerCase())
      ) {
        throw new EmergencySettingsMismatch(target.connection_id.toLowerCase() !== connection.id.toLowerCase() ? "connection" : "member");
      }
      if (!makesKeys || !target) {
        // A server-custody family (or a new grant) saves its settings on their own.
        const saved = await withSharingAuth(familyId, (stepUp) =>
          target
            ? api.updateBreakGlassGrant(familyId, target.id, body, { stepUp })
            : api.createBreakGlassGrant(
                familyId,
                { ...body, member_id: submitted.member_id, connection_id: connection.id },
                { stepUp },
              ),
        );
        qc.invalidateQueries({ queryKey: ["break-glass-grants", familyId] });
        if (!makesKeys || saved.can_set_keys !== true) return;
        // A device-held family's new grant has no keys until this device makes them (they bind
        // its id): make them against what was submitted, for the contact key shown, then prepare
        // the first copy. A mismatch is shown in the form; any other failure is reported as
        // saved-but-not-prepared, and the row offers it again.
        try {
          await prepareEmergencyCopy(familyId, saved, owner, {
            kind: "save",
            submitted,
            connectionFamilyId: connection.other_family_id,
            shownContactKeySha256: shownContact?.keySha256,
          });
          return "prepared";
        } catch (err) {
          if (err instanceof EmergencySettingsMismatch) {
            setMade(saved);
            throw err;
          }
          return "not_prepared";
        } finally {
          qc.invalidateQueries({ queryKey: ["break-glass-grants", familyId] });
        }
      }
      // An edit on a device-held family sends settings, keys and the new approval together:
      // the server wants new keys with a changed delay or private flag.
      if (!owner) throw new Error(EMERGENCY_OPEN_FAILED);
      try {
        const saved = await withSharingAuth(familyId, (stepUp) =>
          rekeyEmergencyGrant({
            familyId,
            grant: target,
            owner: { id: owner.id, email: owner.email },
            mode: {
              kind: "save",
              submitted,
              connectionFamilyId: connection.other_family_id,
              shownContactKeySha256: shownContact?.keySha256,
              update: {
                body,
                send: (full) => api.updateBreakGlassGrant(familyId, target.id, full, { stepUp }),
              },
            },
          }),
        );
        return await prepareEmergencySnapshot(familyId, saved.id, saved.member_name ?? null, owner.id).then(
          () => "prepared" as const,
          () => "not_prepared" as const,
        );
      } finally {
        qc.invalidateQueries({ queryKey: ["break-glass-grants", familyId] });
      }
    },
    onSuccess: (outcome) => {
      if (outcome === "not_prepared") toast.warning(EMERGENCY_COPY_NOT_PREPARED);
      else toast.success(target ? "Emergency access saved" : "Emergency access granted");
      setOpen(false);
    },
    onError: (err) => {
      if (err instanceof EmergencySettingsMismatch) setFormError(err.message);
      else toast.error(grantError(err, picked?.display_name ?? "this person"));
    },
  });

  const toggle = (key: string) =>
    setSections((s) => (s.includes(key) ? s.filter((x) => x !== key) : [...s, key]));
  const familyName = connection.other_family_name ?? "this family";

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      {!controlled && (
        <DialogTrigger asChild>
          <Button variant="outline" size="sm">
            <ShieldCheck /> Grant
          </Button>
        </DialogTrigger>
      )}
      <DialogContent>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            setFormError(null);
            if (!memberId || (makesKeys && !shownContact)) return;
            if (endsLink) setConfirmEnd(true);
            else save.mutate();
          }}
        >
          <DialogHeader>
            <DialogTitle>{target ? "Review emergency access" : "Grant emergency access"}</DialogTitle>
            <DialogDescription>
              Let {familyName} request an emergency copy of a
              person's profile. You get a veto window before anything is released, and every
              request is recorded in your activity log.
            </DialogDescription>
          </DialogHeader>
          <div className="mt-4 space-y-4">
            {makesKeys && shownContact && (
              <div className="rounded-lg border border-border px-3 py-2.5">
                <SafetyCode code={shownContact.code} hint={safetyCodeContactHint(familyName)} testId="safety-code-form" />
              </div>
            )}
            {makesKeys && !shownContact && !contactQuery.isLoading && (
              <LoadError
                variant="inline"
                title={`Couldn't check ${familyName}'s safety code.`}
                description="Nothing is saved until it can be shown."
                onRetry={() => void contactQuery.refetch()}
                retrying={contactQuery.isFetching}
              />
            )}
            <Field label="Whose profile" htmlFor="bg-member">
              <Select
                id="bg-member"
                value={memberId}
                disabled={!!target}
                onChange={(e) => setMemberId(e.target.value)}
              >
                {members.map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.display_name}
                    {m.is_self ? " (you)" : ""}
                  </option>
                ))}
              </Select>
            </Field>
            <div>
              <p className="mb-1.5 text-sm font-medium">Sections</p>
              <div className="flex flex-wrap gap-1.5">
                {REPORT_SECTIONS.filter((s) => available.includes(s.key)).map((s) => (
                  <button
                    key={s.key}
                    type="button"
                    onClick={() => toggle(s.key)}
                    aria-pressed={sections.includes(s.key)}
                    className={`rounded-full px-3 py-1 text-xs font-semibold ${
                      sections.includes(s.key)
                        ? "bg-accent text-primary"
                        : "border border-border bg-card text-muted-foreground"
                    }`}
                  >
                    {s.label}
                  </button>
                ))}
              </div>
              <p className="mt-1 text-xs text-muted-foreground">
                None selected = all sections.
              </p>
            </div>
            <div className="grid grid-cols-2 gap-3">
              <Field label="Veto window (hours)" htmlFor="bg-delay" hint="0 = release at once.">
                <Input
                  id="bg-delay"
                  type="number"
                  min={0}
                  max={168}
                  value={delayHours}
                  onChange={(e) => setDelayHours(e.target.value)}
                />
              </Field>
              <Field label="Link valid (days)" htmlFor="bg-exp">
                <Input
                  id="bg-exp"
                  type="number"
                  min={1}
                  max={365}
                  value={expiresDays}
                  onChange={(e) => setExpiresDays(e.target.value)}
                />
              </Field>
            </div>
            {otherLogin ? (
              <p className="rounded-lg border border-border px-3 py-2.5 text-sm text-muted-foreground">
                {includePrivateSubjectOnly(picked!.display_name)}
              </p>
            ) : (
            <label className="flex items-start gap-3 rounded-lg border border-border px-3 py-2.5">
              <Switch checked={includePrivate} onCheckedChange={setIncludePrivate} />
              <span className="text-sm">
                <span className="font-medium text-ink-1">Include private items</span>
                <span className="block text-xs text-muted-foreground">
                  Off by default. When on, records and documents you marked private (Tier-2) are
                  included in the emergency report. Genetic data is never included.
                </span>
              </span>
            </label>
            )}
            {formError && (
              <p role="alert" className="text-sm text-destructive">
                {formError}
              </p>
            )}
            <Button
              type="submit"
              className="w-full"
              disabled={!memberId || grantsLoading || save.isPending || (makesKeys && !shownContact)}
            >
              {save.isPending && <Spinner className="size-4 text-primary-foreground" />}
              {target ? "Save" : "Grant access"}
            </Button>
          </div>
        </form>
        <ConfirmDialog
          open={confirmEnd}
          onOpenChange={setConfirmEnd}
          title={BREAK_GLASS_END_LINK_TITLE}
          description={breakGlassEndLinkBody(connection.other_family_name)}
          confirmLabel={BREAK_GLASS_END_LINK_CONFIRM}
          cancelLabel={BREAK_GLASS_END_LINK_CANCEL}
          destructive
          onConfirm={() => {
            setConfirmEnd(false);
            save.mutate();
          }}
        />
      </DialogContent>
    </Dialog>
  );
}

function grantError(err: unknown, name: string): string {
  if (isBreakGlassOff(err)) return BREAK_GLASS_OFF;
  if (err instanceof ApiError && (err.detail as { code?: unknown } | undefined)?.code === "include_private_subject_only") return includePrivateSubjectOnly(name);
  return err instanceof ApiError ? err.message : "Could not save.";
}

type BreakGlassRequest = Schemas["BreakGlassRequestOut"];

function GranteeRequests({ connection, familyId }: { connection: Connection; familyId: string }) {
  useFormatPreferences();
  const qc = useQueryClient();
  // Requesting and releasing are owner/admin only on the server; mirror it so a viewer isn't
  // offered a button that 403s.
  const { canManage } = useUnitRole();
  // Every one-time report URL the server has handed back (a releasing poll or a reissue), by
  // request id. The server returns a URL only in the response that minted it — a later poll
  // says `url: null` — so without this a poll could wipe a link nobody has opened yet. Memory
  // only: a capability URL is never written to storage or logged.
  const [keptUrls, setKeptUrls] = useState<Record<string, string>>({});
  const keepUrls = (list: readonly BreakGlassRequest[]) => {
    // A sealed release's link is built on this device (`openSealed`): a server-supplied URL is
    // never kept for it.
    const fresh = list.filter((r) => r.url && !r.emergency);
    if (fresh.length > 0) {
      setKeptUrls((prev) => ({
        ...prev,
        ...Object.fromEntries(fresh.map((r) => [r.id, r.url!])),
      }));
    }
  };
  // A full poll is authoritative about which releases still stand: a request the server no
  // longer lists as released (cancelled, removed) drops its kept URL.
  const reconcileUrls = (list: readonly BreakGlassRequest[]) => {
    const released = new Set(list.filter((r) => r.status === "released").map((r) => r.id));
    setKeptUrls((prev) => {
      const kept = Object.entries(prev).filter(([id]) => released.has(id));
      return kept.length === Object.keys(prev).length ? prev : Object.fromEntries(kept);
    });
  };
  // ADR-0061: a released sealed copy is opened on this device: both shares are unwrapped with
  // this family's vault key and the URL is built in memory (`keptUrls`), never stored.
  const [noCopy, setNoCopy] = useState<ReadonlySet<string>>(new Set());
  const [openFailed, setOpenFailed] = useState<ReadonlySet<string>>(new Set());
  const opening = useRef(new Set<string>());
  const openSealed = (list: readonly BreakGlassRequest[]) => {
    for (const r of list) {
      if (r.status !== "released" || !r.emergency || opening.current.has(r.id)) continue;
      opening.current.add(r.id);
      void emergencyReleaseUrl({
        contactFamilyId: familyId,
        ownerFamilyId: connection.other_family_id,
        grantId: r.grant_id,
        release: r.emergency,
      }).then(
        (url) => {
          if (url) setKeptUrls((prev) => ({ ...prev, [r.id]: url }));
          else {
            dropUrl(r.id);
            setNoCopy((prev) => new Set(prev).add(r.id));
          }
        },
        () => {
          opening.current.delete(r.id);
          // After a replacement the link kept for this release is the old, dead one.
          dropUrl(r.id);
          setOpenFailed((prev) => new Set(prev).add(r.id));
        },
      );
    }
  };
  const dropUrl = (requestId: string) =>
    setKeptUrls((prev) => {
      if (!(requestId in prev)) return prev;
      const rest = { ...prev };
      delete rest[requestId];
      return rest;
    });
  // Family-first key so the family-scoped "break-glass" realtime event refreshes it.
  const available = useQuery({
    queryKey: ["break-glass-available", familyId, connection.id],
    queryFn: () => api.listAvailableBreakGlass(familyId, connection.id),
    enabled: connection.status === "accepted",
  });
  // Never refreshed automatically (NEVER_AUTO_REFRESH in lib/realtime): an admin's GET can
  // release a request and mint its one-time URL.
  const outgoing = useQuery({
    queryKey: ["break-glass-outgoing", familyId, connection.id],
    queryFn: async () => {
      const list = await api.listBreakGlassOutgoing(familyId, connection.id);
      reconcileUrls(list);
      keepUrls(list); // in the fetch itself, so a cancelled or superseded response still counts
      openSealed(list);
      return list;
    },
    enabled: connection.status === "accepted",
    // Poll while a request is pending so the released link appears when the window elapses —
    // and keep re-checking every 30 s while the read is failing, so a failure heals by itself.
    // A switched-off feature is an answer, not a failure: no retry.
    refetchInterval: (q) =>
      isBreakGlassOff(q.state.error) ? false
        : q.state.status === "error" || (q.state.data ?? []).some((r) => r.status === "pending")
          ? 30_000
          : false,
  });

  const request = useMutation({
    mutationFn: (memberId: string) => api.requestBreakGlass(familyId, connection.id, { member_id: memberId }),
    onSuccess: () => {
      // Don't cancel a poll already in flight — it may be the one that releases a link.
      qc.invalidateQueries(
        { queryKey: ["break-glass-outgoing", familyId, connection.id] },
        { cancelRefetch: false },
      );
      toast.success("Emergency access requested — the family has been notified.");
    },
    onError: (err) => toast.error(isBreakGlassOff(err) ? BREAK_GLASS_OFF : isNoAccess(err) ? BREAK_GLASS_NO_ACCESS
      : err instanceof ApiError ? err.message : "Could not request."),
  });
  // A held link the person asked to replace, waiting for their confirmation: it may still work
  // for someone else. And the held links the server would not replace: only these offer a new
  // request, which starts a new veto window.
  const [replacing, setReplacing] = useState<string | null>(null);
  const [notReplaced, setNotReplaced] = useState<ReadonlySet<string>>(new Set());
  // Replace a lost or dead one-time link (same scope and expiry; the previous link stops working).
  // The result is merged into the cached list — refetching it would be a new releasing GET.
  const reissue = useMutation({
    mutationFn: ({ requestId }: { requestId: string; held: boolean }) =>
      withSharingAuth(familyId, (stepUp) => api.reissueBreakGlass(familyId, connection.id, requestId, { stepUp })),
    onSuccess: (fresh) => {
      setNotReplaced((prev) => new Set([...prev].filter((id) => id !== fresh.id)));
      keepUrls([fresh]);
      opening.current.delete(fresh.id);
      openSealed([fresh]);
      qc.setQueryData<BreakGlassRequest[]>(["break-glass-outgoing", familyId, connection.id], (old) =>
        old?.map((r) => (r.id === fresh.id ? fresh : r)),
      );
    },
    // Every refusal (expired, revoked, ended, erasing) is one 404 "This report is unavailable.",
    // and it does not say the held link is dead: a sealed copy still opens after its owner made
    // new keys, but gets no new link. So the row keeps its link and offers a new request.
    onError: (err, { requestId, held }) => {
      if (isBreakGlassOff(err)) {
        toast.error(BREAK_GLASS_OFF);
        return;
      }
      if (isNoAccess(err)) {
        toast.error(BREAK_GLASS_NO_ACCESS);
        return;
      }
      const refused = reportRefusalOf(err);
      if (held && refused && refused.retryAfterSeconds === null) {
        setNotReplaced((prev) => new Set(prev).add(requestId));
        return;
      }
      // No answer, or a server failure: the old link may already have stopped working. A refusal
      // that names a wait came before anything was done, and says so itself.
      const unconfirmed = err instanceof NetworkError
        || (err instanceof ApiError && err.status >= 500 && err.retryAfterSeconds == null && !err.foregroundRetry);
      toast.error(refused?.message
        ?? (unconfirmed ? BREAK_GLASS_NEW_LINK_UNCONFIRMED : err instanceof ApiError ? err.message : "Could not get a new link."));
    },
  });
  // A viewer's poll is a pure read that returns the same data, so nothing would re-render the
  // row when a window elapses while they watch — tick until every pending deadline has passed.
  const [, setTick] = useState(0);
  const waiting =
    !canManage &&
    (outgoing.data ?? []).some(
      (r) => r.status === "pending" && new Date(r.veto_deadline).getTime() > Date.now(),
    );
  useEffect(() => {
    if (!waiting) return;
    const id = setInterval(() => setTick((n) => n + 1), 30_000);
    return () => clearInterval(id);
  }, [waiting]);

  const grants = available.data ?? [];
  const reqs = outgoing.data ?? [];
  // Until the requests have loaded, a row can't say whether one exists: "Request" there could
  // start a new veto window over an already-released request.
  const requestsKnown = outgoing.data !== undefined;
  // A failed read is not "nothing granted, nothing requested": returning null on it removed the
  // released link and the "Pending until" countdown along with everything else.
  const turnedOff = isBreakGlassOff(outgoing.error);
  const failed = available.isError || (outgoing.isError && !turnedOff);
  if (!failed && grants.length === 0 && reqs.length === 0) return null;
  const otherName = connection.other_family_name ?? "this family";

  // A request is live for a member if a pending/released one exists for that member.
  const statusFor = (memberId: string) =>
    reqs.find((r) => r.member_id === memberId && (r.status === "pending" || r.status === "released"));
  // A sealed release opens only through the URL this device built with its key, never one the
  // server supplied. A server-supplied link opens only as https (the same guard as OAuth links).
  const urlFor = (req: BreakGlassRequest) => {
    if (req.emergency) return keptUrls[req.id];
    const raw = req.url ?? keptUrls[req.id];
    return raw ? safeAuthorizeUrl(raw) ?? undefined : undefined;
  };
  const openReport = (url: string, req?: BreakGlassRequest) => (
    <span className="flex flex-col items-end gap-0.5">
      <a href={url} target="_blank" rel="noreferrer" className="font-semibold text-primary hover:underline">
        Open report
      </a>
      {req?.emergency && req.released_at && (
        <span className="text-muted-foreground">{emergencyReleasedNote(formatDate(req.released_at))}</span>
      )}
    </span>
  );
  /** An older release than the row's own, so it says how old: it may not be the latest record. */
  const openEarlier = (req: BreakGlassRequest) => (
    <span className="flex flex-col items-end gap-0.5">
      {openReport(urlFor(req)!)}
      <span className="text-muted-foreground">{breakGlassEarlierLink(req.released_at ? formatDate(req.released_at) : null)}</span>
    </span>
  );
  const newLinkButton = (req: BreakGlassRequest, held: boolean) => (
    <Button
      variant="outline"
      size="sm"
      className="h-7"
      onClick={() => (held ? setReplacing(req.id) : reissue.mutate({ requestId: req.id, held }))}
      disabled={reissue.isPending}
    >
      {BREAK_GLASS_NEW_LINK}
    </Button>
  );
  const requestButton = (memberId: string, label: string) => (
    <Button
      variant="outline"
      size="sm"
      className="h-7"
      onClick={() => request.mutate(memberId)}
      // Nor while the list is re-read: the rows on screen do not have the new request in them
      // yet, and the server's pending-request check has no lock.
      disabled={request.isPending || outgoing.isFetching}
    >
      {label}
    </Button>
  );
  /** A sealed release this device could not turn into a link: no copy was ever prepared, or
   *  this device can't open it. Null when it is neither. */
  const sealedState = (req: BreakGlassRequest) =>
    noCopy.has(req.id) ? (
      <span className="text-muted-foreground">{emergencyNoneContact(otherName)}</span>
    ) : openFailed.has(req.id) ? (
      <span role="alert" className="text-destructive">{EMERGENCY_OPEN_FAILED}</span>
    ) : null;
  const pendingState = (req: BreakGlassRequest) => (
    <span className="text-muted-foreground">
      {/* A non-admin's poll no longer releases (only an owner/admin's does), so an
          elapsed window would otherwise read "Pending until <past>" forever. */}
      {!canManage && new Date(req.veto_deadline).getTime() <= Date.now()
        ? "Ready — an owner or admin can open it."
        : `Pending until ${formatDateTime(req.veto_deadline)}`}
    </span>
  );

  return (
    <div className="mt-2 space-y-1.5 border-t border-border pt-2">
      <p className="text-xs text-muted-foreground">
        Emergency access {otherName} has granted you
      </p>
      {/* A failed read is never "nothing granted": in an emergency the grantee needs to know.
          Copy word for word with Android and iOS (BreakGlassPanel.kt / .swift). */}
      {turnedOff && <p className="text-xs text-muted-foreground">{BREAK_GLASS_OFF}</p>}
      {failed && (
        <LoadError
          variant="inline"
          title="Couldn't check emergency access just now."
          description="A request already made still stands — try again to see where it is."
          // A user-initiated retry of only what failed and isn't already being re-read: the poll
          // re-reads the requests, and restarting it could cancel the GET that releases a link.
          onRetry={() => {
            if (available.isError && !available.isFetching) void available.refetch();
            if (outgoing.isError && !outgoing.isFetching) void outgoing.refetch();
          }}
          retrying={
            (!available.isError || available.isFetching) && (!outgoing.isError || outgoing.isFetching)
          }
        />
      )}
      {grants.map((g) => {
        const req = statusFor(g.member_id);
        const url = req ? urlFor(req) : undefined;
        // A newer request with nothing to open here (waiting, no copy, or a link issued elsewhere)
        // never hides an earlier link this screen still holds: it may be the only way in.
        const earlier = req && !url
          ? reqs.filter((r) => r.member_id === g.member_id && r.status === "released").find(urlFor)
          : undefined;
        // A release this screen holds: its link, or a sealed copy this device couldn't open (it may
        // open elsewhere, or here after a new sign-in).
        const held = req?.status === "released" && (!!url || (openFailed.has(req.id) && !noCopy.has(req.id)));
        const refused = held && canManage && notReplaced.has(req.id);
        return (
          <div
            key={g.id}
            className="flex flex-wrap items-center justify-between gap-2 rounded-md bg-card px-2.5 py-1.5 text-xs"
          >
            <span>
              <span className="font-medium text-ink-1">{g.member_name}</span> —{" "}
              {g.sections.length ? `${g.sections.length} sections` : "all"}, {g.delay_hours}h delay
            </span>
            {!requestsKnown ? null : held ? (
              <span className="flex flex-wrap items-center gap-1.5">
                {url ? openReport(url, req) : earlier && openEarlier(earlier)}
                {!url && sealedState(req)}
                {canManage && newLinkButton(req, true)}
                {refused && requestButton(g.member_id, "Request again")}
              </span>
            ) : req?.status === "released" && sealedState(req) ? (
              <span className="flex flex-wrap items-center justify-end gap-1.5">
                {earlier && openEarlier(earlier)}
                {sealedState(req)}
              </span>
            ) : req?.status === "released" ? (
              <span className="flex flex-wrap items-center justify-end gap-1.5">
                {earlier && openEarlier(earlier)}
                <span className="text-muted-foreground">
                  Released{req.released_at ? ` ${formatDateTime(req.released_at)}` : ""} — the
                  one-time link was already issued.
                </span>
                {canManage && (
                  <>
                    {newLinkButton(req, false)}
                    {requestButton(g.member_id, "Request again")}
                  </>
                )}
              </span>
            ) : req?.status === "pending" ? (
              <span className="flex flex-wrap items-center justify-end gap-1.5">
                {earlier && openEarlier(earlier)}
                {pendingState(req)}
              </span>
            ) : canManage ? (
              requestButton(g.member_id, "Request")
            ) : (
              <span className="text-muted-foreground">An owner or admin can request this.</span>
            )}
            {refused && (
              <p role="alert" className="w-full text-destructive">{BREAK_GLASS_NOT_REPLACED}</p>
            )}
          </div>
        );
      })}
      {/* The rows above hang off the grants list, so when only THAT read failed a request the
          requests read did return — a released report link, in an emergency — had no row to sit
          in. Show live requests by name until the grants can be read. */}
      {available.data === undefined &&
        reqs.map((r) => {
          const url = urlFor(r);
          const state =
            r.status === "released" && url
              ? openReport(url, r)
              : r.status === "released" && sealedState(r)
                ? sealedState(r)
                : r.status === "pending"
                ? pendingState(r)
                : null;
          return (
            state && (
              <div
                key={r.id}
                className="flex items-center justify-between gap-2 rounded-md bg-card px-2.5 py-1.5 text-xs"
              >
                <span className="font-medium text-ink-1">{r.member_name}</span>
                {state}
              </div>
            )
          );
        })}
      {reqs
        .filter((r) => r.status === "vetoed" || r.status === "cancelled")
        .map((r) => (
          <p key={r.id} className="text-xs text-muted-foreground">
            Request for {r.member_name} was {r.status === "vetoed" ? "declined" : "withdrawn"}.
          </p>
        ))}
      <ConfirmDialog
        open={replacing !== null}
        onOpenChange={(o) => !o && setReplacing(null)}
        title={BREAK_GLASS_REPLACE_TITLE}
        description={BREAK_GLASS_REPLACE_BODY}
        confirmLabel={BREAK_GLASS_NEW_LINK}
        cancelLabel={BREAK_GLASS_REPLACE_CANCEL}
        onConfirm={() => {
          if (replacing) reissue.mutate({ requestId: replacing, held: true });
          setReplacing(null);
        }}
      />
    </div>
  );
}

/** Set a grant's next key epoch when it needs one, then prepare its emergency copy on this
 *  device (ADR-0061). Only an owner/admin's device holds what this takes. A person's
 *  save (`mode.kind === "save"`) always makes new keys: it is the new approval. */
async function prepareEmergencyCopy(
  familyId: string,
  grant: Grant,
  owner: { id: string; email: string } | null,
  mode: EmergencyRekeyMode,
): Promise<void> {
  let current = grant;
  if (mode.kind === "save" || grant.rekey_required || !grant.key_epoch) {
    if (!owner) throw new Error(EMERGENCY_OPEN_FAILED);
    current = await rekeyEmergencyGrant({ familyId, grant, owner: { id: owner.id, email: owner.email }, mode });
  }
  await prepareEmergencySnapshot(familyId, current.id, current.member_name ?? null, owner?.id ?? null);
}
