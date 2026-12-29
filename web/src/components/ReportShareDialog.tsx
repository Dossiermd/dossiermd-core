import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { useFormatPreferences } from "@/lib/formatPreferences";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { KeyRound, Link2, Lock, Printer, Stethoscope, Trash2 } from "lucide-react";
import { type ReactNode, type RefObject, useContext, useEffect, useId, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import {
  ReportRefusal,
  reportRefusalOf,
  type ReportRefusalState,
  useRetryReady,
} from "@/components/ReportRefusal";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { CopyRow, copyQuiet } from "@/components/ui/copy-row";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { LoadError, Spinner } from "@/components/ui/feedback";
import { Select } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { SearchableSelect } from "@/components/ui/searchable-select";
import { Switch } from "@/components/ui/switch";
import { useAuthRetry } from "@/lib/useAuthRetry";
import { personRecordsQuery, recordRows } from "@/lib/allRecords";
import { api, ApiError, LOCAL_PHI_CLEARED_EVENT, sessionIdentity } from "@/lib/api";
import { ReportReview, reviewRefusalOfError, useReportReview } from "@/components/ReportReview";
import { REPORT_REVIEW_COPY, type ReportReviewState, type ReviewScope } from "@/lib/reportReview";
import { DOCTOR_SHARING_COPY } from "@/lib/doctorSharing";
import { reportPrintUrl } from "@/lib/reportPrint";
import { Input } from "@/components/ui/input";
import { AuthContext } from "@/providers/AuthProvider";
import { sectionReadError } from "@/lib/readState";
import { withSharingAuth } from "@/lib/useRecentAuth";
import { useAvailableReportSections } from "@/lib/useReportSections";
import {
  initialReportSections,
  REPORT_SECTIONS,
  SENSITIVE_REPORT_SECTIONS,
  sendableReportSections,
} from "@/lib/report";
import type { Member, ReportPreview, ReportSection } from "@/lib/types";
import { formatDate } from "@/lib/utils";
import { outcomeUnknown } from "@/lib/writeOutcome";
import { sealReportLink, type SealedLinkResult, outwardFailureMessage } from "@/lib/outwardFlows";
import { PREPARING } from "@/lib/outwardSharing";
import { ShareSheetButton } from "@/components/ShareSheetButton";

const EXPIRY_OPTIONS = [
  { value: 1, label: "1 day" },
  { value: 7, label: "7 days" },
  { value: 14, label: "14 days" },
  { value: 30, label: "30 days" },
  { value: 90, label: "90 days" },
];

export type DoctorDelivery = "link" | "print";
const DELIVERY_OPTIONS: { value: DoctorDelivery; label: string }[] = [
  { value: "link", label: DOCTOR_SHARING_COPY.DELIVERY_LINK },
  { value: "print", label: DOCTOR_SHARING_COPY.DELIVERY_PRINT },
];
const STEPS = [
  DOCTOR_SHARING_COPY.STEP_PERSON,
  DOCTOR_SHARING_COPY.STEP_SECTIONS,
  DOCTOR_SHARING_COPY.STEP_REVIEW,
  DOCTOR_SHARING_COPY.STEP_SHARE,
];

/**
 * The ONE "Share with a doctor" flow on web: Person → Sections → Review → Share.
 * Reports, Sharing and the person page open it (Sharing with no person chosen), and the
 * documents card opens it pre-scoped (`presetSections`/`presetConditionIds`).
 * No caller supplies a receipt or decides a review is complete: the report review state
 * (`useReportReview`) owns the in-memory receipt, and every final action — a protected link
 * or the print route — comes only after a current, complete review of exactly this
 * scope. A family/person/session change clears the review, acknowledgments and shown-once link
 * and password. Twin: Android ui/DoctorSharingFlow.kt ↔ iOS UI/DoctorSharingFlow.swift (copy in
 * lib/doctorSharing.ts, pinned by tests/fixtures/doctor_sharing_v1.json).
 */
export function ReportShareDialog({
  familyId,
  member,
  trigger,
  open: controlledOpen,
  onOpenChange,
  presetSections,
  presetConditionIds,
  presetWindowDays,
  onReviewStateChange,
}: {
  familyId: string;
  /** The person to start with (Reports, the person page, documents). Absent: Sharing's
   *  entry, which begins with an explicit, initially empty person choice. */
  member?: Member;
  trigger?: ReactNode;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  // Open the dialog pre-scoped (e.g. the Documents tab's "Share these" → documents
  // section + the currently-filtered conditions). Snapshotted each time it opens.
  presetSections?: ReportSection[];
  presetConditionIds?: string[];
  /** The Reports builder's data window (null = default windows). */
  presetWindowDays?: number | null;
  /** Test seam: observe the in-memory review state (never persisted anywhere). */
  onReviewStateChange?: (state: ReportReviewState<ReportPreview>) => void;
}) {
  const format = JSON.stringify(useFormatPreferences());
  // The review owner: session generation + user (tolerates a host without AuthProvider).
  const user = useContext(AuthContext)?.user;
  const qc = useQueryClient();
  const ids = useId();
  const [uncontrolledOpen, setUncontrolledOpen] = useState(false);
  const open = controlledOpen ?? uncontrolledOpen;
  const setOpen = (next: boolean) => {
    if (controlledOpen !== undefined) onOpenChange?.(next);
    else setUncontrolledOpen(next);
  };
  const [step, setStep] = useState<"person" | "sections">("person");
  const [personId, setPersonId] = useState(member?.id ?? "");
  const [personError, setPersonError] = useState(false);
  const [delivery, setDelivery] = useState<DoctorDelivery>("link");
  const [days, setDays] = useState(14);
  // Initial section/condition selection — re-applied on every open so the dialog reflects the
  // latest filter the caller passed. The safe defaults, or the preset's safe keys; an
  // off-default section a preset names stays unticked until the person ticks it, and the ticks
  // always say what is sent. Only sections this unit's flags allow are
  // offered (the server 404s an explicit unavailable one).
  const available = useAvailableReportSections();
  const initialSections = () =>
    new Set<ReportSection>(initialReportSections(available, presetSections));
  const initialConditions = () => new Set<string>(presetConditionIds ?? []);
  const [selected, setSelected] = useState<Set<ReportSection>>(initialSections);
  const [passwordProtect, setPasswordProtect] = useState(true);
  const [label, setLabel] = useState("");
  const [cycleAck, setCycleAck] = useState(false);
  const [shareError, setShareError] = useState<string | null>(null);
  const [created, setCreated] = useState<SealedLinkResult | null>(null);
  // A mint whose answer was lost (network, deadline, 5xx) may have created a live
  // link. There is no replay (it could not return the shown-once URL and password), so the final
  // action stays OFF until the person deliberately refreshes the link list or restarts the
  // review; a second tap must never create a second link.
  const [mintUnconfirmed, setMintUnconfirmed] = useState(false);
  const [refreshingLinks, setRefreshingLinks] = useState(false);
  // A report refusal (withdrawn 404/410, recovery 503, busy 503) retires the shown link and
  // password at once; the generation stops an older in-flight success from showing them again.
  const [refusal, setRefusal] = useState<(ReportRefusalState & { source: "mint" | "list" }) | null>(null);
  const generation = useRef(0);
  const publishRefusal = (next: ReportRefusalState, source: "mint" | "list") => {
    generation.current += 1;
    setCreated(null);
    setShareError(null);
    setRefusal({ ...next, source });
  };
  const retryReady = useRetryReady(refusal);
  // Optional condition scoping — empty = whole profile (per the chosen sections).
  const [conditionIds, setConditionIds] = useState<Set<string>>(initialConditions);

  // The authorized roster this flow may report on: this family's people, never a person shared
  // in from a connected account. A caller's own person stands until the roster says otherwise.
  const roster = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId),
    enabled: open && !!familyId,
  });
  const eligible = (roster.data ?? []).filter((m) => !m.linked_unit_name);
  const person: Member | undefined = roster.isSuccess
    ? eligible.find((m) => m.id === personId)
    : member && member.id === personId && !member.linked_unit_name
      ? member
      : undefined;
  const personName = person?.display_name ?? "";

  // Every final action needs a current review of exactly this scope. The receipt
  // lives only in the review hook's memory; any scope/owner/format change drops it.
  const scope: ReviewScope | null = open && person
    ? {
        owner: `${sessionIdentity()}:${user?.id ?? ""}`,
        familyId,
        memberId: person.id,
        sections: sendableReportSections(selected, available),
        windowDays: presetWindowDays ?? null,
        conditionIds: [...conditionIds],
        hubRef: null,
        expiresInDays: days,
        format,
      }
    : null;
  const review = useReportReview(scope, onReviewStateChange);
  // Leaving delivery for any reason restarts the review, which releases the latch.
  // TWIN: Android DoctorSharingFlow LaunchedEffect(review.state.phase) ↔ iOS .onChange(of: review.state.phase).
  const reviewPhase = review.state.phase;
  useEffect(() => {
    if (reviewPhase !== "delivery") setMintUnconfirmed(false);
  }, [reviewPhase]);
  const sectionsHeading = useRef<HTMLHeadingElement>(null);
  const reviewButton = useRef<HTMLButtonElement>(null);
  const personField = useRef<HTMLDivElement>(null);
  const continueButton = useRef<HTMLButtonElement>(null);
  const [focusTarget, setFocusTarget] = useState<{ n: number; to: "sections" | "person" }>({ n: 0, to: "sections" });
  useEffect(() => {
    if (focusTarget.n === 0) return;
    if (focusTarget.to === "person") personField.current?.querySelector<HTMLElement>("input,button")?.focus();
    else (sectionsHeading.current ?? reviewButton.current)?.focus();
  }, [focusTarget]);
  const focusStep = (to: "sections" | "person") => setFocusTarget((f) => ({ n: f.n + 1, to }));
  const editSections = () => {
    setMintUnconfirmed(false);
    review.edit();
    setStep("sections");
    focusStep("sections");
  };
  // Changing the proposed expiry at delivery invalidates the receipt (the scope changed) and
  // visibly returns to review with that expiry; nothing is submitted.
  const [restartReview, setRestartReview] = useState(false);
  useEffect(() => {
    if (!restartReview) return;
    setRestartReview(false);
    setMintUnconfirmed(false);
    void review.start();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [restartReview]);

  const clearSecrets = () => {
    generation.current += 1;
    setMintUnconfirmed(false);
    setCreated(null);
    setShareError(null);
    setRefusal(null);
  };
  const reset = () => {
    setStep("person");
    setPersonId(member?.id ?? "");
    setPersonError(false);
    setDelivery("link");
    setDays(14);
    setPasswordProtect(true);
    setLabel("");
    setCycleAck(false);
    review.reset();
    setCreated(null);
    setShareError(null);
    setRefusal(null);
    setSelected(initialSections());
    setConditionIds(initialConditions());
  };

  // A family switch or a local PHI clear (sign-out, account switch) retires everything this flow
  // holds — the review, the shown-once link and password, and the person chosen.
  const familyRef = useRef(familyId);
  useEffect(() => {
    if (familyRef.current === familyId) return;
    familyRef.current = familyId;
    clearSecrets();
    reset();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [familyId]);
  const clearAll = useRef(() => {});
  clearAll.current = () => {
    clearSecrets();
    reset();
  };
  useEffect(() => {
    const clear = () => clearAll.current();
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
  }, []);

  const choosePerson = (id: string) => {
    if (id === personId) return;
    clearSecrets();
    review.reset();
    setPersonId(id);
    setPersonError(false);
    // Condition filters belong to the person they were picked for.
    setConditionIds(new Set(id === member?.id ? presetConditionIds ?? [] : []));
  };

  const sendable = sendableReportSections(selected, available);
  const noneSendable = sendable.length === 0;
  // Turning an opt-in section ON is the moment to ask, exactly as the hereditary section does
  // for a third party's data — here it is the sharer's own, and the one category where a
  // mis-share is not recoverable by revoking the link.
  const cycleIncluded = selected.has("cycle");

  const links = useQuery({
    queryKey: ["report-links", familyId, person?.id ?? ""],
    queryFn: () => api.listReportLinks(familyId, person!.id),
    enabled: open && !!person,
  });
  const records = useFeatureQuery([], {
    ...personRecordsQuery(familyId, person?.id ?? ""), select: recordRows,
    // Read as soon as the person is known (not only on the Sections step): the condition chips are
    // ready when that step opens, and the record read keeps its core authority on open.
    enabled: open && !!person,
  });

  const conditions = (records.data ?? []).filter((r) => r.record_type === "condition");
  // Picks the records that were read don't hold: they limit the report and have no chip.
  const missingPicks = records.data
    ? [...conditionIds].filter((id) => !conditions.some((c) => c.id === id))
    : [];
  const toggleCondition = (id: string) =>
    setConditionIds((prev) => {
      const next = new Set(prev);
      next.has(id) ? next.delete(id) : next.add(id);
      return next;
    });

  const toggle = (key: ReportSection) =>
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });

  // A busy security-check lane (kdf_busy) is a per-action wait keyed to this
  // family/person; only an explicit tap after it retries. The restore gate keeps its own path.
  const admission = useAuthRetry(`report-link|${familyId}|${person?.id ?? ""}`);

  type Mint = { generation: number };
  const create = useMutation({
    // `generation` is the refusal generation this mint started in (never sent).
    mutationFn: (_started: Mint) => {
      // Only a current, finished review may mint; nothing is sent without its receipt.
      const token = review.canFinish ? review.token : null;
      const reviewed = review.state.scope;
      if (!token || !reviewed) return Promise.reject(new Error("review_required"));
      // prepare → seal → upload → activate (ADR-0061). The link's key rides only in the URL the
      // person copies. An unknown answer at any step latches the final action off below: the
      // activate may have made the link live.
      return withSharingAuth(familyId, (stepUp) => sealReportLink({
        familyId,
        memberId: reviewed.memberId,
        subjectName: personName || null,
        password: passwordProtect,
        stepUp,
        body: {
          // ALWAYS explicit, including all-selected: the ticks are the scope.
          sections: [...reviewed.sections] as ReportSection[],
          expires_in_days: reviewed.expiresInDays,
          condition_ids: [...reviewed.conditionIds],
          ...(reviewed.windowDays != null ? { window_days: reviewed.windowDays } : {}),
          review_token: token,
          label: label.trim() || null,
        },
      }));
    },
    onSuccess: (link, started) => {
      // A refusal (or a person/family/session change) arrived while this mint was in flight:
      // never show its link or password.
      if (started.generation !== generation.current) return;
      admission.clear("create");
      review.reset();
      qc.invalidateQueries({ queryKey: ["report-links", familyId] });
      setCreated(link);
      void copyQuiet(link.url);
      toast.success("Report link created");
    },
    onError: (err, started) => {
      if (started.generation !== generation.current) return;
      setCreated(null);
      // An ambiguous answer has no recoverable password: refresh what is listed, explain, and
      // never mint another link by itself.
      void qc.invalidateQueries({ queryKey: ["report-links", familyId] });
      const refused = reportRefusalOf(err);
      if (refused) {
        publishRefusal(refused, "mint");
        return;
      }
      setRefusal(null);
      // A 409 review refusal drops the receipt and asks for a fresh review; never an auto-retry.
      const reviewRefused = reviewRefusalOfError(err);
      if (reviewRefused) {
        setShareError(null);
        review.refuse(reviewRefused);
        return;
      }
      if (admission.record("create", err)) {
        setShareError(null);
        return;
      }
      if (outcomeUnknown(err)) {
        // The link may exist: latch the final action off.
        setShareError(null);
        setMintUnconfirmed(true);
        return;
      }
      setShareError(outwardFailureMessage(err) ?? (err instanceof ApiError ? err.message : "Could not create link."));
    },
  });
  const mint = () => {
    if (!mintUnconfirmed) create.mutate({ generation: generation.current });
  };

  const revoke = useMutation({
    mutationFn: (id: string) => api.revokeReportLink(familyId, id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["report-links", familyId] });
      toast.success("Link revoked");
    },
    onError: () => toast.error("Could not revoke link."),
  });

  const fmt = (iso: string) => formatDate(iso);
  const active = (links.data ?? []).filter((l) => !l.revoked_at);
  const sectionLabel = (key: ReportSection) =>
    REPORT_SECTIONS.find((s) => s.key === key)?.label ?? key;

  useEffect(() => {
    if (controlledOpen) reset();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [controlledOpen]);

  // The link list refusing while a result is mounted withdraws that result too.
  useEffect(() => {
    const listed = reportRefusalOf(links.error);
    if (listed) publishRefusal(listed, "list");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [links.error]);
  const retryRefused = () => {
    const source = refusal?.source;
    setRefusal(null);
    if (source === "list") void links.refetch();
    else if (create.variables) create.mutate({ generation: generation.current });
  };

  // The deliberate refresh that releases the unconfirmed-mint latch: only a list that actually
  // landed releases it, so the person has seen whether the link was created.
  const refreshLinksAfterUnconfirmed = async () => {
    setRefreshingLinks(true);
    try {
      const result = await links.refetch();
      if (result.isSuccess) setMintUnconfirmed(false);
    } finally {
      setRefreshingLinks(false);
    }
  };

  const continueFromPerson = () => {
    if (!person) {
      setPersonError(true);
      focusStep("person");
      return;
    }
    setStep("sections");
    focusStep("sections");
  };
  const changeExpiry = (next: number) => {
    setDays(next);
    if (review.state.phase !== "selection") setRestartReview(true);
  };

  const stepIndex = review.active ? (review.state.phase === "delivery" ? 3 : 2) : step === "person" ? 0 : 1;
  const expiryLabel = EXPIRY_OPTIONS.find((o) => o.value === days)?.label ?? `${days} days`;
  const finalDisabled =
    create.isPending ||
    mintUnconfirmed ||
    !retryReady ||
    !admission.canRetry("create") ||
    !review.canFinish;

  const deliveryStep = (
    <div className="space-y-4 border-t pt-4">
      <fieldset className="space-y-2">
        <legend className="mb-1 text-sm font-medium">{DOCTOR_SHARING_COPY.DELIVERY_HEADING}</legend>
        {DELIVERY_OPTIONS.map((o) => (
          <label key={o.value} className="flex min-w-0 items-center gap-2 rounded-md border bg-card px-3 py-2 text-sm">
            <input
              type="radio"
              name={`${ids}-delivery`}
              value={o.value}
              checked={delivery === o.value}
              onChange={() => {
                setDelivery(o.value);
                setShareError(null);
              }}
            />
            {o.label}
          </label>
        ))}
      </fieldset>
      <Field label="Link expires after" htmlFor={`${ids}-delivery-days`}>
        <Select id={`${ids}-delivery-days`} value={String(days)} onChange={(e) => changeExpiry(Number(e.target.value))}>
          {EXPIRY_OPTIONS.map((o) => (
            <option key={o.value} value={o.value}>
              {o.label}
            </option>
          ))}
        </Select>
      </Field>
      {delivery !== "print" && (
        <>
          <Field label={REPORT_REVIEW_COPY.LABEL_FIELD} htmlFor="rl-label" hint={REPORT_REVIEW_COPY.LABEL_HINT}>
            <Input id="rl-label" value={label} maxLength={80} onChange={(e) => setLabel(e.target.value)} />
          </Field>
          <label className="flex items-start gap-3 rounded-md border p-3">
            <Switch checked={passwordProtect} onCheckedChange={setPasswordProtect} className="mt-0.5" aria-label="Password protect (recommended)" />
            <span className="min-w-0 flex-1">
              <span className="flex items-center gap-1.5 text-sm font-medium">
                <Lock className="size-3.5" /> Password protect (recommended)
              </span>
              <span className="mt-0.5 block text-xs text-muted-foreground">
                Generates a one-time password the recipient must enter to open the link — a
                second layer beyond the unguessable URL.
              </span>
            </span>
          </label>
          <p className="text-xs text-muted-foreground">{REPORT_REVIEW_COPY.LIVE_LINK_WARNING}</p>
        </>
      )}
      <section aria-labelledby={`${ids}-summary`} className="space-y-2 rounded-md border bg-muted/40 p-3">
        <h4 id={`${ids}-summary`} className="text-sm font-medium">{DOCTOR_SHARING_COPY.SUMMARY_HEADING}</h4>
        <dl className="grid min-w-0 grid-cols-[auto,minmax(0,1fr)] gap-x-3 gap-y-1 text-sm">
          <dt className="text-muted-foreground">{DOCTOR_SHARING_COPY.SUMMARY_PERSON}</dt>
          <dd className="break-words">{personName}</dd>
          {delivery !== "print" && (
            <>
              <dt className="text-muted-foreground">{DOCTOR_SHARING_COPY.SUMMARY_EXPIRES}</dt>
              <dd>{expiryLabel}</dd>
              <dt className="text-muted-foreground">{DOCTOR_SHARING_COPY.SUMMARY_PROTECTION}</dt>
              <dd>{passwordProtect ? DOCTOR_SHARING_COPY.PROTECTION_PASSWORD : DOCTOR_SHARING_COPY.PROTECTION_NONE}</dd>
            </>
          )}
        </dl>
      </section>
      {mintUnconfirmed && delivery !== "print" && (
        <div role="alert" className="space-y-2 rounded-md border border-ochre/40 bg-ochre-tint p-3 text-sm text-foreground">
          <p>{DOCTOR_SHARING_COPY.MINT_UNCONFIRMED}</p>
          <Button variant="outline" size="sm" onClick={() => void refreshLinksAfterUnconfirmed()} disabled={refreshingLinks}>
            {refreshingLinks && <Spinner className="size-4" />}
            {DOCTOR_SHARING_COPY.REFRESH_LINKS}
          </Button>
        </div>
      )}
      {delivery === "print" ? (
        review.state.scope && (
          <PrintHandoff
            disabled={!review.canFinish}
            url={reportPrintUrl({
              familyId: review.state.scope.familyId,
              memberId: review.state.scope.memberId,
              selection: {
                sections: [...review.state.scope.sections],
                condition_ids: [...review.state.scope.conditionIds],
                hub_ref: review.state.scope.hubRef,
                window_days: review.state.scope.windowDays,
                expires_in_days: review.state.scope.expiresInDays,
              },
            })}
            onLeave={() => setOpen(false)}
          />
        )
      ) : (
        <Button className="w-full" onClick={mint} disabled={finalDisabled}>
          {create.isPending ? <Spinner className="size-4 text-primary-foreground" /> : <Link2 />}
          {admission.label("create", DOCTOR_SHARING_COPY.CREATE_LINK)}
        </Button>
      )}
    </div>
  );

  return (
    <Dialog
      open={open}
      onOpenChange={(o) => {
        setOpen(o);
        // Snapshot the presets each open (the filter may have changed); clear the
        // once-shown link on close.
        if (o) {
          reset();
        } else {
          clearSecrets();
          reset();
        }
      }}
    >
      {controlledOpen === undefined && (
        <DialogTrigger asChild>
          {trigger ?? (
            <Button data-testid="doctor.entry">
              <Stethoscope /> {DOCTOR_SHARING_COPY.ENTRY}
            </Button>
          )}
        </DialogTrigger>
      )}
      <DialogContent
        className="max-w-2xl"
        data-testid="doctor.flow"
        // A caller's person is already chosen: start on Continue, so the person picker (whose
        // suggestions open on focus) never covers the step's primary action — found by the
        // Sharing's empty choice keeps the picker's default focus.
        onOpenAutoFocus={(event) => {
          if (!member || !continueButton.current) return;
          event.preventDefault();
          continueButton.current.focus();
        }}
      >
        <DialogHeader>
          <DialogTitle>{DOCTOR_SHARING_COPY.ENTRY}</DialogTitle>
          <DialogDescription>
            Choose the person and what to include, review exactly what your doctor will see, then share it as a protected link or a printed copy.
          </DialogDescription>
        </DialogHeader>

        <ol aria-label="Steps" className="mt-3 flex flex-wrap gap-x-3 gap-y-1 text-xs text-muted-foreground">
          {STEPS.map((name, i) => (
            <li key={name} aria-current={i === stepIndex ? "step" : undefined} className={i === stepIndex ? "font-semibold text-foreground" : undefined}>
              {i + 1}. {name}
            </li>
          ))}
        </ol>

        <div className="mt-4 min-w-0 space-y-4">
          {stepIndex > 0 && person && (
            <p className="min-w-0 break-words text-sm">
              <span className="text-muted-foreground">{DOCTOR_SHARING_COPY.PERSON_LABEL}: </span>
              <span className="font-medium">{personName}</span>
            </p>
          )}
          {created ? (
            <div data-testid="doctor-created" className="min-w-0 space-y-3 rounded-md border bg-card p-3">
              <p className="text-sm font-medium" role="status">Link created.</p>
              <CopyRow label="Link" value={created.url} wrap />
              <ShareSheetButton url={created.url} />
              {created.password && <CopyRow label="Password" value={created.password} mono />}
              <p className="text-xs text-muted-foreground">
                {created.password
                  ? "Copy the link and password now — the password is shown only once. Share them with the recipient."
                  : "Copy the link now — it isn't shown again."}
              </p>
              {/* Wraps instead of overflowing at 320–390 px with 200% text (the measured offender:
                  the Button's nowrap label). */}
              <Button variant="outline" onClick={() => { clearSecrets(); reset(); }} className="h-auto w-full whitespace-normal">
                Create another
              </Button>
            </div>
          ) : (
            <>
              {shareError && <p role="alert">{shareError}</p>}
              {create.isPending && <p role="status" className="text-sm text-muted-foreground">{PREPARING}</p>}
              {admission.message("create") && <p role="status">{admission.message("create")}</p>}
              {refusal && <ReportRefusal refusal={refusal} onRetry={retryRefused} />}
              {review.active ? (
                <div data-testid="doctor.review">
                  <ReportReview
                    review={review}
                    memberName={personName}
                    testIdPrefix="doctor"
                    available={available}
                    onEdit={editSections}
                    continueLabel={DOCTOR_SHARING_COPY.CONTINUE_TO_DELIVERY}
                  >
                    {deliveryStep}
                  </ReportReview>
                </div>
              ) : step === "person" ? (
                <PersonStep
                  fieldRef={personField}
                  continueRef={continueButton}
                  member={member}
                  person={person}
                  personId={personId}
                  eligible={eligible}
                  roster={roster}
                  error={personError}
                  onChoose={choosePerson}
                  onContinue={continueFromPerson}
                />
              ) : (
              <>
              <div>
                <h3 ref={sectionsHeading} tabIndex={-1} className="mb-2 text-sm font-medium outline-none">
                  {REPORT_REVIEW_COPY.SECTIONS_HEADING}
                </h3>
                <div className="grid grid-cols-1 gap-1.5 sm:grid-cols-2">
                  {REPORT_SECTIONS.filter((s) => available.includes(s.key) && !SENSITIVE_REPORT_SECTIONS.includes(s.key)).map((s) => (
                    <SectionCheckbox key={s.key} label={s.label} checked={selected.has(s.key)} onChange={() => toggle(s.key)} />
                  ))}
                </div>
                {REPORT_SECTIONS.some((s) => available.includes(s.key) && SENSITIVE_REPORT_SECTIONS.includes(s.key)) && (
                  <fieldset className="mt-3">
                    <legend className="mb-1.5 text-xs text-muted-foreground">{REPORT_REVIEW_COPY.SENSITIVE_GROUP}</legend>
                    <div className="grid grid-cols-1 gap-1.5 sm:grid-cols-2">
                      {REPORT_SECTIONS.filter((s) => available.includes(s.key) && SENSITIVE_REPORT_SECTIONS.includes(s.key)).map((s) => (
                        <SectionCheckbox key={s.key} label={s.label} checked={selected.has(s.key)} onChange={() => toggle(s.key)} />
                      ))}
                    </div>
                  </fieldset>
                )}
                <p className="mt-2 text-xs text-muted-foreground">{REPORT_REVIEW_COPY.UNSUPPORTED_DOMAINS}</p>
              </div>

              {cycleIncluded && (
                <div className="rounded-md border border-ochre/40 bg-ochre-tint p-3 text-xs text-foreground">
                  <p className="font-medium">This report includes menstrual-cycle data</p>
                  <p className="mt-1">
                    Period dates, cycle averages and symptom frequencies. Anyone with the link
                    can read them until it expires, and revoking it later does not un-read what
                    was already opened.
                  </p>
                  <label className="mt-2 flex items-start gap-2 font-medium">
                    <input
                      type="checkbox"
                      checked={cycleAck}
                      onChange={(e) => setCycleAck(e.target.checked)}
                      className="mt-0.5"
                    />
                    <span>I mean to share menstrual-cycle data in this report.</span>
                  </label>
                </div>
              )}

              {/* Without the list there is no way to share less, so its absence is said. */}
              {records.isError && (
                <LoadError variant="inline" title={sectionReadError("this person's conditions")} onRetry={() => void records.refetch()} />
              )}
              {conditions.length > 0 && (
                <div>
                  <p className="mb-1 text-sm font-medium">Limit to conditions (optional)</p>
                  <p className="mb-2 text-xs text-muted-foreground">
                    Pick one or more to share only those conditions and their linked
                    documents — a more private, focused report. Leave all off for the
                    whole profile.
                  </p>
                  <div className="flex flex-wrap gap-1.5">
                    {conditions.map((c) => {
                      const on = conditionIds.has(c.id);
                      return (
                        <button
                          key={c.id}
                          type="button"
                          onClick={() => toggleCondition(c.id)}
                          aria-pressed={on}
                          className={
                            "max-w-full break-words rounded-full border px-2.5 py-1 text-left text-xs transition-colors " +
                            (on
                              ? "border-primary bg-primary/10 text-primary"
                              : "text-muted-foreground hover:bg-muted")
                          }
                        >
                          {c.title}
                        </button>
                      );
                    })}
                  </div>
                </div>
              )}

              {missingPicks.length > 0 && (
                <div className="space-y-2">
                  <p className="text-xs text-muted-foreground">{DOCTOR_SHARING_COPY.MISSING_PICK}</p>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    onClick={() => setConditionIds(new Set([...conditionIds].filter((id) => !missingPicks.includes(id))))}
                  >
                    {DOCTOR_SHARING_COPY.CLEAR_MISSING_PICK}
                  </Button>
                </div>
              )}

              <Field label="Link expires after" htmlFor="rl-days">
                <Select id="rl-days" value={String(days)} onChange={(e) => setDays(Number(e.target.value))}>
                  {EXPIRY_OPTIONS.map((o) => (
                    <option key={o.value} value={o.value}>
                      {o.label}
                    </option>
                  ))}
                </Select>
              </Field>

              <div className="flex flex-col-reverse gap-2 sm:flex-row">
                <Button
                  variant="outline"
                  onClick={() => {
                    setStep("person");
                    focusStep("person");
                  }}
                >
                  {DOCTOR_SHARING_COPY.BACK}
                </Button>
                <Button
                  ref={reviewButton}
                  className="w-full sm:flex-1"
                  onClick={() => void review.start()}
                  disabled={!person || noneSendable || (cycleIncluded && !cycleAck)}
                >
                  {REPORT_REVIEW_COPY.REVIEW_ACTION}
                </Button>
              </div>
              {noneSendable && (
                <p className="-mt-2 text-xs text-ochre">
                  Pick at least one section to include.
                </p>
              )}
              {!noneSendable && cycleIncluded && !cycleAck && (
                <p className="mt-2 text-xs text-muted-foreground">
                  Confirm the menstrual-cycle acknowledgment above to share that section.
                </p>
              )}
              </>
              )}
            </>
          )}

          {person && (
          <div className="space-y-2">
            {links.isLoading ? (
              <p role="status" className="flex items-center justify-center gap-2 py-2 text-xs text-muted-foreground">
                <Spinner className="size-4" /> Loading active links…
              </p>
            ) : links.isError && links.data === undefined ? (
              // A failed read is never "No active links.": that would tell the person nothing is
              // shared when the list simply did not load.
              <LoadError
                variant="inline"
                title="Couldn't load the active links"
                retrying={links.isFetching}
                onRetry={() => void links.refetch()}
              />
            ) : active.length > 0 ? (
              <>
                <p className="px-1 text-xs text-muted-foreground">
                  For security, a link's URL &amp; password are only shown once when you create it —
                  revoke and create a new one if you've lost them.
                </p>
                {active.map((l) => (
                  <div key={l.id} className="rounded-md border bg-card p-2.5">
                    {/* Wraps at 320–390 px with 200% text (measured): the details keep
                        a readable line of their own and the badge/Revoke move below, instead of
                        the details collapsing to zero width and the row overflowing the dialog. */}
                    <div className="flex flex-wrap items-start justify-between gap-2">
                      <div className="min-w-0 flex-1 basis-40 space-y-0.5 [overflow-wrap:anywhere]">
                        <p className="text-xs text-muted-foreground">
                          {(l.sections.length === 0
                            ? REPORT_SECTIONS.map((s) => s.label)
                            : l.sections.map((s) => sectionLabel(s))
                          ).join(", ")}
                        </p>
                        {l.label && <p className="break-words text-sm font-medium">{l.label}</p>}
                        {l.review_required && (
                          <p className="text-xs font-medium text-ochre">{REPORT_REVIEW_COPY.LEGACY_LINK_REVIEW}</p>
                        )}
                        <p className="text-xs text-muted-foreground">
                          Expires {fmt(l.expires_at)} · viewed {l.access_count}×
                          {l.last_accessed_at ? ` · last ${fmt(l.last_accessed_at)}` : ""}
                        </p>
                      </div>
                      {l.password_protected && (
                        <Badge variant="outline" className="min-w-0 max-w-full gap-1 font-normal [overflow-wrap:anywhere]">
                          <KeyRound className="size-3" /> Password
                        </Badge>
                      )}
                      {/* Only the link's creator or an owner/admin may revoke it. */}
                      {l.can_revoke !== false && (
                        <Button
                          variant="ghost"
                          size="icon"
                          className="size-8 shrink-0"
                          aria-label="Revoke link"
                          onClick={() => revoke.mutate(l.id)}
                        >
                          <Trash2 />
                        </Button>
                      )}
                    </div>
                  </div>
                ))}
              </>
            ) : (
              <p className="py-2 text-center text-xs text-muted-foreground">No active links.</p>
            )}
          </div>
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}

/** Step 1: one authorized person, chosen explicitly (never MemberChip's first-person fallback). */
function PersonStep({
  fieldRef,
  continueRef,
  member,
  person,
  personId,
  eligible,
  roster,
  error,
  onChoose,
  onContinue,
}: {
  fieldRef: RefObject<HTMLDivElement | null>;
  continueRef: RefObject<HTMLButtonElement | null>;
  member?: Member;
  person?: Member;
  personId: string;
  eligible: Member[];
  roster: { isSuccess: boolean; isError: boolean; isFetching: boolean; refetch: () => unknown };
  error: boolean;
  onChoose: (id: string) => void;
  onContinue: () => void;
}) {
  // Without a caller's person the roster read decides what can be offered: a failed read is a
  // named read failure, never "nobody to share".
  if (!member && roster.isError) {
    return (
      <LoadError
        variant="inline"
        title="Couldn't load the people in this family"
        onRetry={() => void roster.refetch()}
        retrying={roster.isFetching}
      />
    );
  }
  if (!member && !roster.isSuccess) return <Spinner className="size-4" />;
  if (roster.isSuccess && eligible.length === 0) {
    return <p role="status" className="text-sm text-muted-foreground">{DOCTOR_SHARING_COPY.NO_PERSON}</p>;
  }
  const options = (roster.isSuccess ? eligible : member ? [member] : []).map((m) => ({ value: m.id, label: m.display_name }));
  return (
    <div className="space-y-4">
      <div ref={fieldRef} data-testid="doctor.person">
        <Field
          label={DOCTOR_SHARING_COPY.PERSON_LABEL}
          htmlFor="doctor-person"
          error={error || (personId !== "" && !person) ? DOCTOR_SHARING_COPY.PERSON_REQUIRED : undefined}
        >
          <SearchableSelect
            id="doctor-person"
            value={person ? personId : ""}
            onChange={onChoose}
            options={options}
            placeholder={DOCTOR_SHARING_COPY.PERSON_PLACEHOLDER}
          />
        </Field>
      </div>
      <Button ref={continueRef} className="w-full" onClick={onContinue}>{DOCTOR_SHARING_COPY.CONTINUE}</Button>
    </div>
  );
}

/** Print / PDF delivery: hand the reviewed selection to the chrome-free print route, which
 *  re-reviews it and prints only on its own deliberate click (never automatically). */
function PrintHandoff({ url, disabled, onLeave }: { url: string; disabled: boolean; onLeave: () => void }) {
  const navigate = useNavigate();
  return (
    <Button
      className="w-full"
      disabled={disabled}
      onClick={() => {
        onLeave();
        navigate(url);
      }}
    >
      <Printer /> {DOCTOR_SHARING_COPY.PRINT_ACTION}
    </Button>
  );
}

function SectionCheckbox({ label, checked, onChange }: { label: string; checked: boolean; onChange: () => void }) {
  return (
    <label className="flex items-center gap-2 rounded-md border bg-card px-3 py-2 text-sm">
      <input type="checkbox" checked={checked} onChange={onChange} />
      {label}
    </label>
  );
}
