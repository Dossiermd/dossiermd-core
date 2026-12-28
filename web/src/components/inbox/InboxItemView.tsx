import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { MemberSelect } from "@/components/MemberSelect";
import { InboxPartList } from "@/components/inbox/InboxPartList";
import { ProposalCard } from "@/components/inbox/ProposalCard";
import { RecordDrafts } from "@/components/inbox/RecordDrafts";
import { RegimenDuplicateReview, useAskedReview } from "@/components/RegimenDuplicateReview";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { LoadError, PageSkeleton, Spinner } from "@/components/ui/feedback";
import { SectionCard } from "@/components/ui/section";
import { WriteGate } from "@/components/WriteGate";
import { Switch } from "@/components/ui/switch";
import { api, ApiError } from "@/lib/api";
import {
  PRIVATE_PROPOSALS_NOTE,
  buildFileRequest,
  deletesInDays,
  deletesInLabel,
  draftChangesNothing,
  draftFits,
  inboxItemTitle,
  inboxSection,
  EMAIL_IN_PROCESSING_PAUSED_NOTE,
  includedPartIds,
  initialPartChoices,
  proposalChoices,
  nothingToFile,
  reviewedMedication,
  sendFiling,
  trustNote,
  type InboxItemDetail,
  type ProposalChoice,
  type RecordDraft,
} from "@/lib/inbox";
import type { DuplicateReview } from "@/lib/regimenCreation";
import { useKeepPrivateDefault } from "@/lib/useKeepPrivateDefault";
import { outcomeUnknown, UNCONFIRMED_WRITE_MESSAGE } from "@/lib/writeOutcome";
import type { Member } from "@/lib/types";
import { cn, formatDateTime } from "@/lib/utils";
import { useAuth } from "@/providers/AuthProvider";

// TWIN: Android ui/InboxScreen.kt ↔ iOS Screens/InboxScreen.swift. Scans precede filing mutations.
const showError = (e: unknown) => {
  const scanRefused = e instanceof ApiError && typeof e.detail === "string" && (
    (e.status === 503 && e.detail === "malware_scanner_unavailable") ||
    (e.status === 422 && e.detail.startsWith("malware_detected"))
  );
  toast.error(scanRefused ? e.message :
    outcomeUnknown(e) ? UNCONFIRMED_WRITE_MESSAGE : e instanceof ApiError ? e.message : "Could not save.");
};
const reading = (status: string) => status === "received" || status === "processing";

function ToggleRow({
  id,
  label,
  hint,
  checked,
  onChange,
  disabled = false,
}: {
  id: string;
  label: string;
  hint?: string;
  checked: boolean;
  onChange: (v: boolean) => void;
  disabled?: boolean;
}) {
  return (
    <div className="flex items-start justify-between gap-4">
      <div>
        <label htmlFor={id} className="text-sm font-medium">
          {label}
        </label>
        {hint && <p className="text-xs text-muted-foreground">{hint}</p>}
      </div>
      <Switch id={id} checked={checked} onCheckedChange={onChange} disabled={disabled} />
    </div>
  );
}

type Filing = {
  request: ReturnType<typeof buildFileRequest>;
  member: Pick<Member, "id" | "display_name">;
  /** The duplicate reviews answered so far, by the medication's position. */
  reviews: Record<number, DuplicateReview>;
};

function FilingForm({
  familyId,
  item,
  members,
  ownerUserId,
  onFiled,
  onDiscard,
  readOnly,
}: {
  familyId: string;
  item: InboxItemDetail;
  members: Member[];
  ownerUserId: string | undefined;
  onFiled: () => void;
  onDiscard: () => void;
  /** The read-only demo visitor: nothing may be sent, whatever key is pressed. */
  readOnly: boolean;
}) {
  const qc = useQueryClient();
  // The server's suggestion, else the owner's own person (by user_id — never `is_self`). With
  // neither, nothing is preselected and File stays disabled until a person is picked.
  const owner = members.find((m) => !!ownerUserId && m.user_id === ownerUserId);
  const fallback = members.find((m) => m.id === item.suggested_member_id)?.id ?? owner?.id ?? "";
  const [memberId, setMemberId] = useState(fallback);
  // Members may arrive after the item: adopt the default once they do.
  useEffect(() => {
    if (!memberId && fallback) setMemberId(fallback);
  }, [memberId, fallback]);

  const familyDefault = useKeepPrivateDefault(familyId, true);
  const [keepEmail, setKeepEmail] = useState(true);
  const [priv, setPriv] = useState<boolean | null>(null); // null = follow the defaults
  const effectivePrivate = item.is_private || (priv ?? familyDefault.defaultPrivate);
  const [passwordError, setPasswordError] = useState<string | null>(null);
  const [parts, setParts] = useState(() => initialPartChoices(
    // Private calendar files use the shared attachment choices, counts and request builder.
    item.parts.map((part) => item.is_private && part.kind === "ics"
      ? { ...part, kind: "attachment" as const }
      : part),
  ));
  const [chosenProposals, setChosenProposals] = useState<Record<string, ProposalChoice>>({});
  const proposals = proposalChoices(item.proposals, chosenProposals);
  const [records, setRecords] = useState<RecordDraft[]>([]);

  const partOrder = item.parts.map((p) => p.part_id);
  const includedIds = includedPartIds(parts, partOrder);
  const request = buildFileRequest({
    memberId,
    keepEmail,
    private: effectivePrivate,
    parts,
    proposals,
    records,
    partOrder,
  });
  const empty = nothingToFile(request);
  // An update draft the server would refuse fails the whole filing: its record isn't the "File
  // to" person's, or it changes nothing and links no file ("Nothing to change"). The
  // card says which and File waits. A private filing sends no record, so it never waits.
  const wouldRefuse =
    !effectivePrivate &&
    records.some((d) => !draftFits(d, memberId) || draftChangesNothing(d, keepEmail, includedIds));
  const memberName = members.find((m) => m.id === memberId)?.display_name ?? "";

  // The medication a refused filing asks about, with the filing as it was sent.
  const [asked, setAsked] = useAskedReview<{ position: number; review: DuplicateReview; filing: Filing }>();
  const file = useMutation({
    mutationFn: ({ request: submittedRequest, reviews }: Filing) =>
      sendFiling(submittedRequest, reviews, (body) => api.fileInboxItem(familyId, item.id, body)),
    onSuccess: (_result, submitted) => {
      toast.success(`Filed to ${submitted.member.display_name}`);
      for (const key of [
        "documents",
        "collections",
        "events",
        "notifications",
        "insurance-claims",
        "medical-expenses",
        "supplements",
      ]) {
        void qc.invalidateQueries({ queryKey: [key, familyId] });
      }
      onFiled();
    },
    onError: (e, filing) => {
      const refused = reviewedMedication(e, filing.member.id);
      if (refused) {
        setAsked({ ...refused, filing });
        return;
      }
      // The setting may have been turned on meanwhile: show it, so the next try can go through.
      void qc.prefetchQuery({ queryKey: ["usage", familyId], queryFn: () => api.unitUsage(familyId), staleTime: 0 });
      if (e instanceof ApiError && e.status === 422 && e.message === "password_incorrect") {
        setPasswordError("Incorrect password — please try again.");
      } else {
        showError(e);
      }
    },
  });
  const fileButton = useRef<HTMLButtonElement>(null);
  const privacyReady = item.is_private || familyDefault.privacyReady;

  return (
    <form
      className="mt-4 space-y-5"
      onSubmit={(e) => {
        // The record editors are portalled: their form submits still bubble through React's tree.
        if (e.target !== e.currentTarget) return;
        e.preventDefault();
        if (readOnly) return;
        if (!empty && memberId && privacyReady && !wouldRefuse && !file.isPending) {
          setPasswordError(null);
          file.mutate({
            // An "off" nobody chose is left out: the server applies the setting as it is when filed.
            request: { ...request, private: effectivePrivate || (priv ?? undefined) },
            member: { id: memberId, display_name: memberName },
            reviews: {},
          });
        }
      }}
    >
      <fieldset disabled={file.isPending} className="min-w-0 space-y-5">
        <div>
          <MemberSelect
            members={members}
            value={memberId}
            onChange={setMemberId}
            id="inbox-member"
            label="File to"
            placeholder="Choose a person"
          />
          {item.suggestion_reason && memberId === item.suggested_member_id && (
            <p className="mt-1 text-xs text-muted-foreground">{item.suggestion_reason}</p>
          )}
        </div>
        {item.body_text && (
          <pre className="max-h-64 overflow-auto whitespace-pre-wrap rounded-xl bg-muted p-3 text-sm">
            {item.body_text}
          </pre>
        )}
        <ToggleRow
          id="inbox-keep-email"
          label="Keep the email itself"
          checked={keepEmail}
          onChange={setKeepEmail}
        />
        <InboxPartList
          familyId={familyId}
          itemId={item.id}
          parts={item.parts}
          includeCalendarParts={item.is_private}
          choices={parts}
          onChange={(id, c) => setParts((prev) => ({ ...prev, [id]: c }))}
          previewable
        />
        {item.proposals.length > 0 && (
          <section aria-labelledby={`${item.id}-appointments`}>
            <h3 id={`${item.id}-appointments`} className="mb-2 text-sm font-semibold">
              Appointments
            </h3>
            {effectivePrivate && <p className="mb-2 text-xs text-muted-foreground">{PRIVATE_PROPOSALS_NOTE}</p>}
            <div className="space-y-2">
              {item.proposals.map((p) => (
                <ProposalCard
                  key={p.proposal_id}
                  familyId={familyId}
                  members={members}
                  memberId={memberId}
                  proposal={p}
                  choice={effectivePrivate ? { ...proposals[p.proposal_id], action: "skip" } : proposals[p.proposal_id]}
                  disabled={effectivePrivate}
                  onChange={(c) => setChosenProposals((prev) => ({ ...prev, [p.proposal_id]: c }))}
                />
              ))}
            </div>
          </section>
        )}
        <RecordDrafts
          familyId={familyId}
          item={item}
          members={members}
          memberId={memberId}
          keepEmail={keepEmail}
          includedParts={item.parts.filter((p) => includedIds.includes(p.part_id))}
          private={effectivePrivate}
          drafts={records}
          onChange={setRecords}
        />
        <ToggleRow
          id="inbox-private"
          label="Keep private"
          hint="Never analysed or auto-shared."
          checked={effectivePrivate}
          onChange={setPriv}
          disabled={item.is_private || !privacyReady}
        />
        {passwordError && <p role="alert" className="text-sm text-destructive">{passwordError}</p>}
        <div className="flex flex-wrap gap-2">
          <WriteGate>
            <Button ref={fileButton} type="submit" disabled={readOnly || empty || !memberId || !privacyReady || wouldRefuse || file.isPending}>
              {file.isPending && <Spinner className="size-4 text-primary-foreground" />}
              File
            </Button>
            <Button type="button" variant="ghost" disabled={readOnly} onClick={onDiscard}>
              Discard
            </Button>
          </WriteGate>
        </div>
      </fieldset>
      {/* No link to the existing entry: following it would lose what was typed here. */}
      <RegimenDuplicateReview
        familyId={familyId}
        review={asked?.review ?? null}
        restart={!!asked?.filing.request.medications?.[asked.position]?.supplement_id}
        returnFocus={fileButton}
        onConfirm={(review) => {
          const { filing, position } = asked!;
          setAsked(null);
          file.mutate({ ...filing, reviews: { ...filing.reviews, [position]: review } });
        }}
        onBack={() => setAsked(null)}
      />
    </form>
  );
}

/** One forwarded email: file it (ready), release it (held), retry it (failed) or discard it. */
export function InboxItemView({
  familyId,
  itemId,
  onClose,
}: {
  familyId: string;
  itemId: string;
  onClose: () => void;
}) {
  useFormatPreferences();
  const qc = useQueryClient();
  const { user } = useAuth();
  // The demo visitor reads a fixed, settled Inbox: no polling, no request-sending control.
  const isDemo = !!user?.is_demo;
  const [confirmDiscard, setConfirmDiscard] = useState(false);
  const detail = useFeatureQuery([], {
    queryKey: ["inbox", familyId, itemId],
    queryFn: ({ signal }) => api.getInboxItem(familyId, itemId, signal),
    refetchInterval: (q) => (!isDemo && q.state.data && reading(q.state.data.status) ? 5000 : false),
  });
  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId),
  });
  const refresh = () => qc.invalidateQueries({ queryKey: ["inbox", familyId] });
  const accept = useMutation({
    mutationFn: (always: boolean) => api.acceptInboxItem(familyId, itemId, always),
    onSuccess: refresh,
    onError: showError,
  });
  const retry = useMutation({
    mutationFn: () => api.retryInboxItem(familyId, itemId),
    onSuccess: refresh,
    onError: showError,
  });
  const discard = useMutation({
    mutationFn: () => api.discardInboxItem(familyId, itemId),
    onSuccess: () => {
      setConfirmDiscard(false);
      void refresh();
      onClose();
    },
    onError: showError,
  });

  const gone = detail.error instanceof ApiError && detail.error.status === 404;
  useEffect(() => {
    if (!gone) return;
    // A confirmed removal retires the plaintext while retaining the 404 query outcome.
    // Otherwise a later unreachable refetch could expose the stale cached body again.
    qc.getQueryCache().find({ queryKey: ["inbox", familyId, itemId], exact: true })
      ?.setState({ data: undefined });
    setConfirmDiscard(false);
  }, [gone, qc, familyId, itemId]);

  const item = detail.data;
  if (gone) {
    // This also unmounts the filing form and any portalled attachment/event preview.
    return (
      <SectionCard className="min-w-0">
        <div className="flex flex-col items-center gap-3 py-8 text-center">
          <p className="text-sm text-muted-foreground">This email is no longer in your Inbox.</p>
          <Button variant="outline" size="sm" onClick={onClose}>
            Inbox
          </Button>
        </div>
      </SectionCard>
    );
  }
  if (detail.isError && !item) {
    return (
      <SectionCard>
        <LoadError
          title="Couldn't load your Inbox."
          onRetry={() => void detail.refetch()}
          retrying={detail.isFetching}
        />
      </SectionCard>
    );
  }
  if (!item) {
    return (
      <SectionCard className="min-w-0">
        <PageSkeleton kind="list" rows={4} />
      </SectionCard>
    );
  }

  const section = inboxSection(item.status);
  const note =
    section === "held"
      ? trustNote(item.sender_trust, item.from_address)
      : section === "failed"
        ? "We couldn't read this email."
        : section === "paused"
          ? EMAIL_IN_PROCESSING_PAUSED_NOTE
        : section === "processing"
          ? "Reading this email…"
          : null;
  const meta = [
    item.original_from ?? item.from_address,
    formatDateTime(item.sent_at ?? item.received_at),
    deletesInLabel(deletesInDays(Date.parse(item.expires_at), Date.now())),
  ]
    .filter(Boolean)
    .join(" · ");
  const discardButton = (
    <Button type="button" variant="ghost" disabled={isDemo} onClick={() => setConfirmDiscard(true)}>
      Discard
    </Button>
  );

  return (
    <SectionCard className="min-w-0">
      <div className="flex items-start gap-2">
        <Button
          variant="ghost"
          size="icon"
          className="-ml-2 shrink-0 lg:hidden"
          onClick={onClose}
          aria-label="Inbox"
        >
          <ArrowLeft />
        </Button>
        <div className="min-w-0 flex-1">
          <h2 className="text-[15.5px] font-semibold leading-tight">
            {inboxItemTitle(item.subject, item.from_address)}
          </h2>
          <p className="mt-0.5 text-[12px] text-muted-foreground">{meta}</p>
        </div>
      </div>

      {note && (
        <p
          role="status"
          className={cn(
            "mt-4 rounded-xl px-3 py-2 text-sm",
            item.sender_trust === "unverified" && section === "held"
              ? "bg-destructive/10 text-destructive"
              : "bg-muted text-muted-foreground",
          )}
        >
          {note}
        </p>
      )}

      {section === "ready" && !members.data && members.isError && (
        <LoadError
          title="Couldn't load your Inbox."
          onRetry={() => void members.refetch()}
          retrying={members.isFetching}
        />
      )}
      {section === "ready" && members.data && (
        <FilingForm
          familyId={familyId}
          item={item}
          members={members.data ?? []}
          ownerUserId={user?.id}
          onFiled={() => {
            void refresh();
            onClose();
          }}
          onDiscard={() => setConfirmDiscard(true)}
          readOnly={isDemo}
        />
      )}

      {section === "held" && (
        <div className="mt-4 space-y-4">
          <InboxPartList
            familyId={familyId}
            itemId={item.id}
            parts={item.parts}
            includeCalendarParts={item.is_private}
            previewable={false}
          />
          <div className="flex flex-wrap gap-2">
            <WriteGate>
              <Button type="button" disabled={isDemo || accept.isPending} onClick={() => accept.mutate(false)}>
                Accept
              </Button>
              <Button
                type="button"
                variant="outline"
                disabled={isDemo || accept.isPending}
                onClick={() => accept.mutate(true)}
              >
                Always accept from this sender
              </Button>
              {discardButton}
            </WriteGate>
          </div>
        </div>
      )}

      {section === "failed" && (
        <div className="mt-4 flex flex-wrap gap-2">
          <WriteGate>
            <Button type="button" disabled={isDemo || retry.isPending} onClick={() => retry.mutate()}>
              Try again
            </Button>
            {discardButton}
          </WriteGate>
        </div>
      )}

      {(section === "processing" || section === "paused") && (
        <div className="mt-4">
          <WriteGate>{discardButton}</WriteGate>
        </div>
      )}

      <ConfirmDialog
        open={confirmDiscard}
        onOpenChange={setConfirmDiscard}
        title="Discard this email?"
        description="It will be deleted from DossierMD. The original stays in your mailbox."
        confirmLabel="Discard"
        destructive
        loading={discard.isPending}
        onConfirm={() => discard.mutate()}
      />
    </SectionCard>
  );
}
